<#
.SYNOPSIS
    Готовит каталог client/ к сборке: генерирует платформенные папки Flutter
    и накладывает поверх них проверенные файлы из client/platform_overrides/.

.DESCRIPTION
    В репозитории client/ содержит только lib/, test/, pubspec.yaml и
    platform_overrides/. Папки android/, windows/, linux/, macos/ генерируются
    `flutter create` и затем перекрываются нашими файлами.

    `flutter create` запускается во ВРЕМЕННОМ каталоге, а не в client/, чтобы
    гарантированно не перезаписать pubspec.yaml, lib/ и тесты.

.PARAMETER SkipPubGet
    Не запускать `flutter pub get` и `flutter gen-l10n` в конце.

.PARAMETER Clean
    Удалить существующие android/windows/linux/macos перед генерацией.

.EXAMPLE
    pwsh -File scripts/bootstrap_client.ps1
    pwsh -File scripts/bootstrap_client.ps1 -Clean
#>
[CmdletBinding()]
param(
    [switch]$SkipPubGet,
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Write-Step  { param([string]$m) Write-Host "==> $m" -ForegroundColor Cyan }
function Write-Ok    { param([string]$m) Write-Host "    $m" -ForegroundColor Green }
function Write-Warn2 { param([string]$m) Write-Host "    $m" -ForegroundColor Yellow }
function Write-Err   { param([string]$m) Write-Host "    $m" -ForegroundColor Red }

$repoRoot   = Split-Path -Parent $PSScriptRoot
$clientDir  = Join-Path $repoRoot 'client'
$overrides  = Join-Path $clientDir 'platform_overrides'
$platforms  = @('android', 'windows', 'linux', 'macos')

Write-Step "MangaFlow: подготовка клиента"
Write-Host "    repo:   $repoRoot"
Write-Host "    client: $clientDir"

# ── 1. Проверки ──────────────────────────────────────────────────────────────
if (-not (Test-Path $clientDir))  { throw "Не найден каталог client/: $clientDir" }
if (-not (Test-Path $overrides))  { throw "Не найден platform_overrides/: $overrides" }

$flutter = Get-Command flutter -ErrorAction SilentlyContinue
if (-not $flutter) {
    Write-Err "Flutter SDK не найден в PATH."
    Write-Host @"
    Установите Flutter 3.24+ (stable):
      https://docs.flutter.dev/get-started/install
    Затем:  flutter doctor -v
"@ -ForegroundColor Yellow
    exit 1
}

Write-Host "    flutter: $($flutter.Source)"
$flutterVersion = (& flutter --version --machine 2>$null | ConvertFrom-Json).frameworkVersion
if ($flutterVersion) { Write-Host "    версия:  $flutterVersion" }

# ── 2. Очистка (опционально) ─────────────────────────────────────────────────
if ($Clean) {
    Write-Step "Удаление существующих платформенных папок"
    foreach ($p in $platforms) {
        $target = Join-Path $clientDir $p
        if (Test-Path $target) {
            Write-Warn2 "rm -r $p"
            Remove-Item -LiteralPath $target -Recurse -Force
        }
    }
}

# ── 3. Генерация во временном каталоге ───────────────────────────────────────
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("mangaflow_gen_" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null

try {
    Write-Step "flutter create --platforms=$($platforms -join ',') (во временном каталоге)"
    & flutter create `
        --platforms=android,windows,linux,macos `
        --org app.mangaflow `
        --project-name mangaflow `
        --description "MangaFlow - self-hosted manga, manhwa and manhua reader with automatic Russian translation" `
        $tmp
    if ($LASTEXITCODE -ne 0) { throw "flutter create завершился с кодом $LASTEXITCODE" }

    foreach ($p in $platforms) {
        $from = Join-Path $tmp $p
        if (-not (Test-Path $from)) { Write-Warn2 "платформа $p не сгенерирована - пропуск"; continue }
        $to = Join-Path $clientDir $p
        New-Item -ItemType Directory -Path $to -Force | Out-Null
        Copy-Item -Path (Join-Path $from '*') -Destination $to -Recurse -Force
        Write-Ok "сгенерировано: $p/"
    }

    # .metadata нужен Flutter'у для последующих команд
    $meta = Join-Path $tmp '.metadata'
    if (Test-Path $meta) { Copy-Item $meta (Join-Path $clientDir '.metadata') -Force }

    # .gitignore движка дополняем своим, а не затираем
    $genIgnore = Join-Path $tmp '.gitignore'
    if (Test-Path $genIgnore) {
        $existing = Join-Path $clientDir '.gitignore'
        if (-not (Test-Path $existing)) {
            Copy-Item $genIgnore $existing -Force
            Write-Ok "создан client/.gitignore"
        }
    }
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

# ── 4. Наложение platform_overrides ──────────────────────────────────────────
Write-Step "Наложение platform_overrides/"
$applied = 0
Get-ChildItem -Path $overrides -Recurse -File -Force |
    Where-Object { $_.Name -ne 'README.md' } |
    ForEach-Object {
        $rel  = $_.FullName.Substring($overrides.Length).TrimStart('\', '/')
        $dest = Join-Path $clientDir $rel
        $destDir = Split-Path -Parent $dest
        if (-not (Test-Path $destDir)) { New-Item -ItemType Directory -Path $destDir -Force | Out-Null }
        Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
        Write-Ok "override: $rel"
        $applied++
    }
Write-Host "    применено файлов: $applied" -ForegroundColor Green

# Gradle не допускает одновременного существования build.gradle и build.gradle.kts
# в одном проекте. `flutter create` до 3.29 генерирует Groovy-файлы, а наши
# overrides — Kotlin DSL, поэтому убираем конфликтующие Groovy-версии.
$conflicts = @(
    @{ Kts = 'android\build.gradle.kts';     Groovy = 'android\build.gradle' },
    @{ Kts = 'android\settings.gradle.kts';  Groovy = 'android\settings.gradle' },
    @{ Kts = 'android\app\build.gradle.kts'; Groovy = 'android\app\build.gradle' }
)
foreach ($c in $conflicts) {
    $ktsPath = Join-Path $clientDir $c.Kts
    $grvPath = Join-Path $clientDir $c.Groovy
    if ((Test-Path $ktsPath) -and (Test-Path $grvPath)) {
        Remove-Item -LiteralPath $grvPath -Force
        Write-Warn2 "удалён конфликтующий $($c.Groovy) — используется .kts"
    }
}

# `flutter create --org app.mangaflow --project-name mangaflow` кладёт MainActivity
# в пакет `app.mangaflow.mangaflow`, а namespace приложения — `app.mangaflow.reader`.
# Манифест объявляет активность как ".MainActivity", то есть относительно
# namespace, поэтому в APK должен быть именно `app.mangaflow.reader.MainActivity`.
# Без этой чистки приложение устанавливается, но НЕ запускается:
#   ClassNotFoundException: app.mangaflow.reader.MainActivity
$expectedPkg = 'app\mangaflow\reader'
foreach ($lang in @('kotlin', 'java')) {
    $langDir = Join-Path $clientDir "android\app\src\main\$lang"
    if (-not (Test-Path $langDir)) { continue }
    Get-ChildItem $langDir -Recurse -Filter 'MainActivity.*' -File -ErrorAction SilentlyContinue |
        Where-Object { $_.DirectoryName -notlike "*$expectedPkg*" } |
        ForEach-Object {
            Remove-Item -LiteralPath $_.FullName -Force
            Write-Warn2 "удалён сгенерированный $($_.Name) вне пакета $expectedPkg (ломал запуск)"
        }
}

# Версия приложения берётся ИЗ ТЕГА. Иначе `version:` в pubspec.yaml приходится
# поднимать руками, и релиз vX.Y.Z приносит файлы с именем прошлой версии:
# пользователь скачивает «MangaFlow-1.0.2-...» из релиза v1.0.3 и не понимает,
# что установил. Локальные сборки (без GITHUB_REF_TYPE) не трогаем.
if ($env:GITHUB_REF_TYPE -eq 'tag' -and $env:GITHUB_REF_NAME) {
    $appVersion = $env:GITHUB_REF_NAME.TrimStart('v')
    $buildNumber = if ($env:GITHUB_RUN_NUMBER) { $env:GITHUB_RUN_NUMBER } else { '1' }
    $pubspec = Join-Path $clientDir 'pubspec.yaml'
    $text = [System.IO.File]::ReadAllText($pubspec, [System.Text.Encoding]::UTF8)
    $updated = [regex]::Replace($text, '(?m)^version:\s*\S+', "version: $appVersion+$buildNumber")
    [System.IO.File]::WriteAllText($pubspec, $updated, (New-Object System.Text.UTF8Encoding($false)))
    Write-Ok "версия из тега: $appVersion+$buildNumber"
}

# ── 5. Зависимости ───────────────────────────────────────────────────────────
if ($SkipPubGet) {
    Write-Warn2 "SkipPubGet: пропускаю flutter pub get / gen-l10n"
}
else {
    Write-Step "flutter pub get"
    Push-Location $clientDir
    try {
        & flutter pub get
        if ($LASTEXITCODE -ne 0) { throw "flutter pub get завершился с кодом $LASTEXITCODE" }

        Write-Step "flutter gen-l10n"
        & flutter gen-l10n
        if ($LASTEXITCODE -ne 0) { Write-Warn2 "flutter gen-l10n вернул $LASTEXITCODE (не критично: генерация идёт и при сборке)" }
    }
    finally { Pop-Location }
}

Write-Host ""
Write-Host "Готово. Дальше:" -ForegroundColor Green
Write-Host "  cd client"
Write-Host "  flutter devices"
Write-Host "  flutter run -d windows            # или -d linux / -d macos / -d <android-id>"
Write-Host "  pwsh -File ../scripts/build_apk.ps1"
