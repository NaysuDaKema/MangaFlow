<#
.SYNOPSIS
    Сквозная проверка целостности монорепозитория MangaFlow (без сборки).

.DESCRIPTION
    Проверяет то, что легко разъезжается при параллельной разработке:

      1. Python: синтаксис всех .py в backend/ и translator/.
      2. JSON: валидность genres.json и всех ARB-файлов локализации.
      3. Локализация: совпадение наборов ключей app_en.arb и app_ru.arb.
      4. Контракт API: каждый путь из docs/API.md встречается в коде бэкенда.
      5. Dart: наличие всех файлов, обещанных docs/CLIENT_INTERFACES.md.
      6. Импорты Dart: каждый `package:mangaflow/...` указывает на существующий файл.
      7. Платформа: наличие обязательных файлов platform_overrides.
      8. Секреты: отсутствие .env / key.properties / *.jks в индексе git.

    Скрипт ничего не меняет и не требует установленных зависимостей проекта.

.PARAMETER Quiet
    Печатать только итоговую сводку и ошибки.

.EXAMPLE
    pwsh -File scripts/verify.ps1
#>
[CmdletBinding()]
param([switch]$Quiet)

$ErrorActionPreference = 'Continue'
Set-StrictMode -Version Latest

$repoRoot = Split-Path -Parent $PSScriptRoot
$script:pass = 0
$script:fail = 0
$script:warn = 0

function Section { param([string]$t)
    if (-not $Quiet) { Write-Host ""; Write-Host "── $t " -ForegroundColor Cyan -NoNewline; Write-Host ("─" * [Math]::Max(0, 60 - $t.Length)) -ForegroundColor DarkCyan }
}
function Pass { param([string]$m) $script:pass++; if (-not $Quiet) { Write-Host "  OK   $m" -ForegroundColor Green } }
function Fail { param([string]$m) $script:fail++; Write-Host "  FAIL $m" -ForegroundColor Red }
function Warn2 { param([string]$m) $script:warn++; if (-not $Quiet) { Write-Host "  WARN $m" -ForegroundColor Yellow } }
function Skip { param([string]$m) if (-not $Quiet) { Write-Host "  --   $m" -ForegroundColor DarkGray } }

# ── Python ───────────────────────────────────────────────────────────────────
Section "Python: синтаксис"

$pyCandidates = @(
    'C:\Users\Zerge\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe',
    'python', 'python3', 'py'
)
$python = $null
foreach ($c in $pyCandidates) {
    try {
        if ($c -like '*\*') { if (Test-Path $c) { $python = $c; break } }
        else { $cmd = Get-Command $c -ErrorAction Stop; $python = $cmd.Source; break }
    } catch { }
}

if (-not $python) {
    Skip "интерпретатор Python не найден"
} else {
    if (-not $Quiet) { Write-Host "  python: $python" -ForegroundColor DarkGray }
    foreach ($dir in @('backend', 'translator')) {
        $abs = Join-Path $repoRoot $dir
        if (-not (Test-Path $abs)) { Skip "$dir/ отсутствует"; continue }
        $files = Get-ChildItem $abs -Recurse -Filter '*.py' -File -ErrorAction SilentlyContinue |
                 Where-Object { $_.FullName -notmatch '\\(\.venv|venv|__pycache__|data)\\' }
        if (-not $files) { Skip "$dir/ — .py не найдены"; continue }
        $bad = 0
        foreach ($f in $files) {
            $out = & $python -c "import ast,sys; ast.parse(open(sys.argv[1],encoding='utf-8').read(), sys.argv[1])" $f.FullName 2>&1
            if ($LASTEXITCODE -ne 0) { Fail "$dir/$($f.Name): $out"; $bad++ }
        }
        if ($bad -eq 0) { Pass "$dir/ — $($files.Count) файлов разобраны" }
    }
}

# ── JSON ─────────────────────────────────────────────────────────────────────
Section "JSON и локализация"

$jsonFiles = @(Join-Path $repoRoot 'backend/app/data/genres.json')
$arbDir = Join-Path $repoRoot 'client/lib/l10n'
if (Test-Path $arbDir) { $jsonFiles += (Get-ChildItem $arbDir -Filter '*.arb' -File -ErrorAction SilentlyContinue).FullName }

foreach ($j in ($jsonFiles | Where-Object { Test-Path $_ })) {
    try {
        $null = Get-Content -LiteralPath $j -Raw -Encoding UTF8 | ConvertFrom-Json
        Pass (Split-Path $j -Leaf)
    } catch { Fail "$(Split-Path $j -Leaf): $($_.Exception.Message)" }
}

$en = Join-Path $arbDir 'app_en.arb'
$ru = Join-Path $arbDir 'app_ru.arb'
if ((Test-Path $en) -and (Test-Path $ru)) {
    function Get-ArbKeys { param([string]$p)
        $o = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json
        $o.PSObject.Properties.Name | Where-Object { $_ -notlike '@*' } | Sort-Object
    }
    $ek = Get-ArbKeys $en
    $rk = Get-ArbKeys $ru
    $missingRu = $ek | Where-Object { $_ -notin $rk }
    $missingEn = $rk | Where-Object { $_ -notin $ek }
    if ($missingRu) { Fail ("нет в app_ru.arb: " + ($missingRu -join ', ')) }
    if ($missingEn) { Fail ("нет в app_en.arb: " + ($missingEn -join ', ')) }
    if (-not $missingRu -and -not $missingEn) { Pass "ARB: наборы ключей совпадают ($($ek.Count) ключей)" }
} else { Skip "ARB-файлы ещё не созданы" }

# ── Контракт API vs бэкенд ───────────────────────────────────────────────────
Section "Контракт API → код бэкенда"

$apiDoc = Join-Path $repoRoot 'docs/API.md'
$backendDir = Join-Path $repoRoot 'backend'
if ((Test-Path $apiDoc) -and (Test-Path $backendDir)) {
    $paths = Select-String -LiteralPath $apiDoc -Pattern '^###\s+`(GET|POST|PUT|DELETE)\s+(/[^`]*)`' |
             ForEach-Object { $_.Matches[0].Groups[2].Value } |
             ForEach-Object { ($_ -split '\?')[0] -replace '\{[^}]+\}', '' } |
             Sort-Object -Unique

    $sources = Get-ChildItem $backendDir -Recurse -Filter '*.py' -File -ErrorAction SilentlyContinue |
               Where-Object { $_.FullName -notmatch '\\(\.venv|__pycache__|data)\\' } |
               ForEach-Object { Get-Content -LiteralPath $_.FullName -Raw -Encoding UTF8 }
    $blob = $sources -join "`n"

    $missing = @()
    foreach ($p in $paths) {
        if ($p -in @('/health')) { $needle = $p } else { $needle = $p }
        $tail = ($p -split '/')[-1]
        if ($p -eq '/' -or $tail -eq '') { continue }
        if ($blob -notmatch [regex]::Escape($tail)) { $missing += $p }
    }
    if (-not $sources) { Skip "backend/ ещё пуст" }
    elseif ($missing) { Fail ("пути не найдены в коде: " + ($missing -join ', ')) }
    else { Pass "все $($paths.Count) путей из docs/API.md упомянуты в backend/" }
} else { Skip "docs/API.md или backend/ отсутствуют" }

# ── Dart: файлы контракта и импорты ──────────────────────────────────────────
Section "Dart: структура и импорты"

$clientDir = Join-Path $repoRoot 'client'
$libDir = Join-Path $clientDir 'lib'
if (-not (Test-Path $libDir)) {
    Skip "client/lib/ отсутствует"
} else {
    $iface = Join-Path $repoRoot 'docs/CLIENT_INTERFACES.md'
    $expected = @()
    if (Test-Path $iface) {
        $expected = Select-String -LiteralPath $iface -Pattern '`lib/[A-Za-z0-9_./]+\.dart`' -AllMatches |
                    ForEach-Object { $_.Matches } | ForEach-Object { $_.Value.Trim('`') } |
                    Sort-Object -Unique
    }
    $absent = @()
    foreach ($rel in $expected) {
        if ($rel -match '\*') { continue }
        if (-not (Test-Path (Join-Path $clientDir $rel))) { $absent += $rel }
    }
    if (-not $expected) { Skip "не удалось извлечь список файлов из контракта" }
    elseif ($absent) { Fail ("отсутствуют файлы: " + ($absent -join ', ')) }
    else { Pass "все $($expected.Count) файлов из контракта на месте" }

    # импорты package:mangaflow/... должны указывать на существующие файлы
    # (lib/l10n/generated/** создаётся `flutter gen-l10n` и в репозитории отсутствует)
    $dartFiles = Get-ChildItem $libDir -Recurse -Filter '*.dart' -File -ErrorAction SilentlyContinue
    $broken = @()
    foreach ($f in $dartFiles) {
        $matches = Select-String -LiteralPath $f.FullName -Pattern "package:mangaflow/([A-Za-z0-9_./]+\.dart)" -AllMatches |
                   ForEach-Object { $_.Matches } | ForEach-Object { $_.Groups[1].Value }
        foreach ($rel in ($matches | Select-Object -Unique)) {
            if ($rel -like 'l10n/generated/*') { continue }
            $target = Join-Path $libDir ($rel -replace '/', '\')
            if (-not (Test-Path $target)) { $broken += "$(Split-Path $f.FullName -Leaf) -> $rel" }
        }
    }
    if ($dartFiles.Count -eq 0) { Skip "Dart-файлы ещё не созданы" }
    elseif ($broken) { Fail ("битые импорты: `n         " + (($broken | Sort-Object -Unique) -join "`n         ")) }
    else { Pass "импорты package:mangaflow/* разрешаются ($($dartFiles.Count) файлов)" }
}

# ── platform_overrides ───────────────────────────────────────────────────────
Section "platform_overrides"

$required = @(
    'android/app/build.gradle.kts',
    'android/app/src/main/AndroidManifest.xml',
    'android/app/src/main/res/xml/network_security_config.xml',
    'android/app/src/main/res/xml/file_paths.xml',
    'android/app/key.properties.example',
    'android/app/proguard-rules.pro',
    'android/build.gradle.kts',
    'android/settings.gradle.kts',
    'android/gradle.properties'
)
$ovRoot = Join-Path $clientDir 'platform_overrides'
if (-not (Test-Path $ovRoot)) { Skip "client/platform_overrides/ отсутствует" }
else {
    $miss = $required | Where-Object { -not (Test-Path (Join-Path $ovRoot $_)) }
    if ($miss) { Fail ("нет файлов: " + ($miss -join ', ')) } else { Pass "все $($required.Count) обязательных файлов на месте" }

    $manifest = Join-Path $ovRoot 'android/app/src/main/AndroidManifest.xml'
    if (Test-Path $manifest) {
        $xml = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8
        foreach ($needle in @('INTERNET', 'WRITE_EXTERNAL_STORAGE', 'READ_MEDIA_IMAGES', 'FileProvider', 'networkSecurityConfig')) {
            if ($xml -match [regex]::Escape($needle)) { Pass "manifest: $needle" } else { Fail "manifest: нет $needle" }
        }
    }
    $gradle = Join-Path $ovRoot 'android/app/build.gradle.kts'
    if (Test-Path $gradle) {
        $g = Get-Content -LiteralPath $gradle -Raw -Encoding UTF8
        foreach ($needle in @('minSdk = 24', 'targetSdk = 34', 'compileSdk = 34', 'signingConfigs', 'app.mangaflow.reader')) {
            if ($g -match [regex]::Escape($needle)) { Pass "gradle: $needle" } else { Fail "gradle: нет $needle" }
        }
    }
}

# ── Секреты ──────────────────────────────────────────────────────────────────
Section "Секреты не в индексе git"

if (Test-Path (Join-Path $repoRoot '.git')) {
    $tracked = & git -C $repoRoot ls-files 2>$null
    $leak = $tracked | Where-Object { $_ -match '(^|/)(\.env$|key\.properties$)' -or $_ -match '\.(jks|keystore)$' }
    if ($leak) { Fail ("в индексе: " + ($leak -join ', ')) } else { Pass "секретов в индексе нет" }
} else {
    $envFile = Join-Path $repoRoot 'backend/.env'
    $keyProps = Join-Path $clientDir 'android/app/key.properties'
    $present = @()
    if (Test-Path $envFile) { $present += 'backend/.env' }
    if (Test-Path $keyProps) { $present += 'client/android/app/key.properties' }
    if ($present) { Warn2 ("существуют (убедитесь, что в .gitignore): " + ($present -join ', ')) }
    else { Pass "секретов в рабочем дереве нет" }
}

# ── Сводка ───────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host ("═" * 62) -ForegroundColor DarkGray
$color = if ($script:fail -gt 0) { 'Red' } elseif ($script:warn -gt 0) { 'Yellow' } else { 'Green' }
Write-Host ("  ИТОГ:  OK {0}   WARN {1}   FAIL {2}" -f $script:pass, $script:warn, $script:fail) -ForegroundColor $color
Write-Host ("═" * 62) -ForegroundColor DarkGray

exit ([Math]::Min($script:fail, 125))
