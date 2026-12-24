<#
.SYNOPSIS
    Публикует MangaFlow на GitHub: подставляет OWNER/REPO в бейджи README,
    настраивает remote и делает первый push.

.DESCRIPTION
    Одна команда вместо ручной возни. Скрипт:
      1. проверяет, что репозиторий уже инициализирован и нет мусора в индексе;
      2. подставляет фактический OWNER/REPO во ВСЕ ссылки README (бейджи, Releases);
      3. настраивает remote и пушит (main + теги).

    Ветка по умолчанию — main.

.PARAMETER Repo
    Репозиторий в виде "owner/name", например "zerge/mangaflow".

.PARAMETER Private
    Создать приватный репозиторий (нужен -Token). По умолчанию публичный.

.PARAMETER Token
    GitHub Personal Access Token (fine-grained, права Contents: Read and write
    и Administration: Read and write, если нужно создать репозиторий).
    НЕ передавайте его в командной строке на общей машине — лучше через
    переменную окружения GH_TOKEN.

.PARAMETER NoCreate
    Не пытаться создать репозиторий через API (он уже создан вручную).

.EXAMPLE
    # репозиторий уже создан на github.com
    pwsh -File scripts/init_github.ps1 -Repo zerge/mangaflow

.EXAMPLE
    # создать репозиторий и запушить, токен из окружения
    $env:GH_TOKEN = 'github_pat_...'
    pwsh -File scripts/init_github.ps1 -Repo zerge/mangaflow -Private
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')]
    [string]$Repo,

    [switch]$Private,
    [string]$Token = $env:GH_TOKEN,
    [switch]$NoCreate
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Step { param([string]$m) Write-Host "==> $m" -ForegroundColor Cyan }
function Ok   { param([string]$m) Write-Host "    $m" -ForegroundColor Green }
function Warn { param([string]$m) Write-Host "    $m" -ForegroundColor Yellow }
function Bad  { param([string]$m) Write-Host "    $m" -ForegroundColor Red }

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

if (-not (Test-Path (Join-Path $repoRoot '.git'))) {
    Bad "Нет .git — сначала выполните: git init"
    exit 1
}

# ── 1. Проверка индекса на мусор ─────────────────────────────────────────────
Step "Проверка индекса"
$staged = & git diff --cached --name-only
$files = if ($staged) { $staged } else { & git ls-files }
$junk = $files | Where-Object { $_ -match '(^|/)(pytest-of-|dbg[0-9-]|probe-)|\.(jks|keystore|apk|aab|dmg|AppImage)$|(^|/)key\.properties$|(^|/)\.env$' }
if ($junk) {
    Bad "В индексе есть то, чего там быть не должно:"
    $junk | Select-Object -First 10 | ForEach-Object { Write-Host "      $_" -ForegroundColor Red }
    Warn "Уберите их (git rm --cached) и проверьте .gitignore перед публикацией."
    exit 1
}
Ok ("файлов: " + $files.Count + " — секретов и мусора нет")

# ── 2. Подстановка OWNER/REPO в README ───────────────────────────────────────
Step "Подстановка $Repo в README.md"
$readme = Join-Path $repoRoot 'README.md'
$text = [System.IO.File]::ReadAllText($readme, [System.Text.Encoding]::UTF8)
$before = ([regex]::Matches($text, 'OWNER/REPO')).Count
if ($before -gt 0) {
    # .Replace, а не -replace: в -replace символы $ в подстановке имеют спецсмысл.
    $text = $text.Replace('OWNER/REPO', $Repo)
    [System.IO.File]::WriteAllText($readme, $text, (New-Object System.Text.UTF8Encoding($false)))
    Ok "заменено вхождений: $before"
    & git add README.md
} else {
    Ok "плейсхолдеров OWNER/REPO нет — уже подставлено"
}

# ── 3. Создание репозитория через API (опционально) ──────────────────────────
if (-not $NoCreate -and $Token) {
    Step "Проверка/создание репозитория $Repo на GitHub"
    $headers = @{
        Authorization          = "Bearer $Token"
        Accept                 = 'application/vnd.github+json'
        'X-GitHub-Api-Version' = '2022-11-28'
        'User-Agent'           = 'mangaflow-init'
    }
    try {
        $null = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo" -Headers $headers -Method Get -TimeoutSec 20
        Ok "репозиторий уже существует"
    } catch {
        $body = @{
            name        = ($Repo -split '/')[1]
            private     = [bool]$Private
            description = 'MangaFlow — self-hosted manga/manhwa/manhua reader with automatic translation'
            has_issues  = $true
            has_wiki    = $false
        } | ConvertTo-Json
        try {
            $null = Invoke-RestMethod -Uri 'https://api.github.com/user/repos' -Headers $headers -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 30
            Ok "репозиторий создан ($(if ($Private) {'приватный'} else {'публичный'}))"
            Warn "публичный репозиторий = unlimited Actions minutes; приватный = 2000/мес"
        } catch {
            Bad "не удалось создать: $($_.Exception.Message)"
            Warn "создайте репозиторий вручную на github.com и повторите с -NoCreate"
            exit 1
        }
    }
} else {
    Warn "Токен не задан или -NoCreate: считаю, что репозиторий уже создан вручную"
}

# ── 4. Remote и push ─────────────────────────────────────────────────────────
Step "Настройка remote origin"
$existing = (& git remote) -contains 'origin'
if ($existing) {
    & git remote set-url origin "https://github.com/$Repo.git"
    Ok "origin обновлён"
} else {
    & git remote add origin "https://github.com/$Repo.git"
    Ok "origin добавлен"
}

$branch = (& git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne 'main') {
    & git branch -M main
    $branch = 'main'
    Ok "ветка переименована в main"
}

Step "Push"
& git push -u origin main
if ($LASTEXITCODE -ne 0) {
    Bad "push не удался. Если это приватный репозиторий — проверьте права токена (Contents: write)."
    exit 1
}
Ok "ветка main отправлена"

$tags = & git tag
if ($tags) {
    & git push --tags
    Ok ("теги отправлены: " + ($tags -join ', '))
}

Write-Host ""
Write-Host "Готово: https://github.com/$Repo" -ForegroundColor Green
Write-Host ""
Write-Host "Дальше:" -ForegroundColor Cyan
Write-Host "  1. Settings → Secrets and variables → Actions: прописать секреты"
Write-Host "     (список: docs/CLOUD_DEPLOY.md §5). Без них всё соберётся с debug-подписью."
Write-Host "  2. Развернуть бэкенд: docs/CLOUD_DEPLOY.md §3 (Render) или §4 (Oracle)."
Write-Host "  3. После деплоя задать переменную MANGAFLOW_API_BASE_URL = https://<адрес>."
Write-Host "  4. Выпустить релиз:  git tag v1.0.0; git push origin v1.0.0"
Write-Host ""
