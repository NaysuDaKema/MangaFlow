<#
.SYNOPSIS
    Собирает release-APK для MangaFlow.

.DESCRIPTION
    Полный конвейер: санитарные проверки -> clean -> pub get -> gen-l10n ->
    flutter build apk --release --split-per-abi -> копирование в dist/ с sha256.

.PARAMETER Universal
    Один APK со всеми ABI (app-release.apk) вместо split-per-abi.

.PARAMETER Bundle
    Собрать Android App Bundle (.aab) для Google Play.

.PARAMETER NoClean
    Не выполнять flutter clean (быстрее при повторной сборке).

.PARAMETER Sign
    Требовать наличие key.properties; без него release подписывается debug-ключом.

.EXAMPLE
    pwsh -File scripts/build_apk.ps1
    pwsh -File scripts/build_apk.ps1 -Universal
    pwsh -File scripts/build_apk.ps1 -Bundle
#>
[CmdletBinding()]
param(
    [switch]$Universal,
    [switch]$Bundle,
    [switch]$NoClean,
    [switch]$Sign
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Step { param([string]$m) Write-Host "==> $m" -ForegroundColor Cyan }
function Ok   { param([string]$m) Write-Host "    $m" -ForegroundColor Green }
function Warn { param([string]$m) Write-Host "    $m" -ForegroundColor Yellow }
function Bad  { param([string]$m) Write-Host "    $m" -ForegroundColor Red }

$repoRoot  = Split-Path -Parent $PSScriptRoot
$clientDir = Join-Path $repoRoot 'client'
$distDir   = Join-Path $repoRoot 'dist'

# Адрес бэкенда, зашиваемый в сборку. CI передаёт его через MANGAFLOW_API_BASE_URL;
# в приложении значение можно переопределить в настройках.
$dartDefines = @()
if ($env:MANGAFLOW_API_BASE_URL) {
    $dartDefines += "--dart-define=MANGAFLOW_API_BASE_URL=$($env:MANGAFLOW_API_BASE_URL)"
    Write-Host "==> Адрес бэкенда в сборке: $($env:MANGAFLOW_API_BASE_URL)" -ForegroundColor Cyan
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()

# ── 0. Проверки окружения ────────────────────────────────────────────────────
Step "Проверка окружения"

if (-not (Get-Command flutter -ErrorAction SilentlyContinue)) {
    Bad "Flutter SDK не найден в PATH. Установите Flutter 3.24+ и выполните flutter doctor -v"
    exit 1
}
if (-not (Test-Path $clientDir)) { Bad "Не найден каталог client/"; exit 1 }
if (-not (Test-Path (Join-Path $clientDir 'android'))) {
    Bad "Нет client/android/. Сначала выполните: pwsh -File scripts/bootstrap_client.ps1"
    exit 1
}

$keyProps = Join-Path $clientDir 'android\app\key.properties'
if (Test-Path $keyProps) {
    Ok "key.properties найден — APK будет подписан вашим release-ключом"
} else {
    Warn "key.properties НЕ найден."
    Warn "APK будет подписан DEBUG-ключом и не подходит для распространения."
    Warn "Создайте ключ:  pwsh -File scripts/gen_keystore.ps1"
    if ($Sign) { Bad "-Sign указан, но подписывать нечем."; exit 1 }
}

if ($env:JAVA_HOME) { Ok "JAVA_HOME = $env:JAVA_HOME" } else { Warn "JAVA_HOME не задан (нужен JDK 17)" }

# ── 1. Clean ─────────────────────────────────────────────────────────────────
Push-Location $clientDir
try {
    if (-not $NoClean) { Step "flutter clean"; & flutter clean }
    else               { Warn "-NoClean: пропускаю flutter clean" }

    Step "flutter pub get"
    & flutter pub get
    if ($LASTEXITCODE -ne 0) { throw "flutter pub get завершился с кодом $LASTEXITCODE" }

    Step "flutter gen-l10n"
    & flutter gen-l10n
    if ($LASTEXITCODE -ne 0) { Warn "gen-l10n вернул $LASTEXITCODE (генерация выполнится и при сборке)" }

    # ── 2. Сборка ────────────────────────────────────────────────────────────
    if ($Bundle) {
        Step "flutter build appbundle --release"
        & flutter build appbundle --release @dartDefines
        $artifactGlob = 'build\app\outputs\bundle\release\*.aab'
    }
    elseif ($Universal) {
        Step "flutter build apk --release  (универсальный APK)"
        & flutter build apk --release @dartDefines
        $artifactGlob = 'build\app\outputs\flutter-apk\*.apk'
    }
    else {
        Step "flutter build apk --release --split-per-abi"
        & flutter build apk --release --split-per-abi @dartDefines
        $artifactGlob = 'build\app\outputs\flutter-apk\*-release.apk'
    }

    if ($LASTEXITCODE -ne 0) { throw "Сборка завершилась с кодом $LASTEXITCODE" }
    Ok "Сборка завершена за $([math]::Round($sw.Elapsed.TotalMinutes, 1)) мин"
}
finally {
    Pop-Location
}

# ── 3. Копирование в dist/ + контрольные суммы ───────────────────────────────
Step "Копирование артефактов в dist/"
New-Item -ItemType Directory -Path $distDir -Force | Out-Null

$artifacts = Get-ChildItem -Path (Join-Path $clientDir $artifactGlob) -File -ErrorAction SilentlyContinue
if (-not $artifacts) { Bad "Артефакты не найдены по маске $artifactGlob"; exit 1 }

$rows = @()
foreach ($a in $artifacts) {
    $dest = Join-Path $distDir $a.Name
    Copy-Item -LiteralPath $a.FullName -Destination $dest -Force
    $hash = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash.ToLower()
    $sizeMb = [math]::Round($a.Length / 1MB, 2)
    Ok ("{0}  ({1} МБ)  sha256={2}" -f $a.Name, $sizeMb, $hash.Substring(0, 16) + '…')
    $rows += [pscustomobject]@{ File = $a.Name; SizeMB = $sizeMb; SHA256 = $hash }
}

# ── 4. Проверка содержимого APK ──────────────────────────────────────────────
if (-not $Bundle) {
    Step "Проверка содержимого (AAPT, если доступен)"
    $aapt = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Android\Sdk\build-tools') -Filter 'aapt2.exe' -Recurse -ErrorAction SilentlyContinue |
            Sort-Object FullName -Descending | Select-Object -First 1
    if ($aapt) {
        $apk = Join-Path $distDir $artifacts[0].Name
        $info = & $aapt.FullName dump badging $apk 2>$null
        ($info | Select-String -Pattern 'package: name=|sdkVersion|targetSdkVersion|native-code') |
            ForEach-Object { Ok $_.Line.Trim() }
    } else {
        Warn "aapt2 не найден — пропускаю проверку манифеста"
    }
}

# ── 5. Итог ──────────────────────────────────────────────────────────────────
$rows | Format-Table -AutoSize | Out-String | Write-Host

Write-Host "Артефакты: $distDir" -ForegroundColor Green
Write-Host ""
Write-Host "Установка на устройство:"
Write-Host "  adb install -r `"$distDir\app-arm64-v8a-release.apk`""
Write-Host ""
if (-not (Test-Path $keyProps)) {
    Write-Host "ВНИМАНИЕ: сборка подписана debug-ключом. Для публикации:" -ForegroundColor Yellow
    Write-Host "  pwsh -File scripts/gen_keystore.ps1" -ForegroundColor Yellow
}
