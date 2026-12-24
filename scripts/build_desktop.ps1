<#
.SYNOPSIS
    Собирает desktop-версию MangaFlow (Windows .exe / при необходимости Linux, macOS).

.DESCRIPTION
    Flutter Desktop не кросс-компилируется: Windows-сборка выполняется только на Windows,
    macOS — только на macOS, Linux — только на Linux. Скрипт определяет текущую ОС.

.PARAMETER Target
    windows | linux | macos | current (по умолчанию current).

.PARAMETER Package
    Упаковать Windows-сборку в zip (dist/MangaFlow-<version>-windows-x64.zip).
    Если установлен Inno Setup (ISCC.exe) — дополнительно соберёт установщик.

.PARAMETER NoClean
    Не выполнять flutter clean.

.EXAMPLE
    pwsh -File scripts/build_desktop.ps1
    pwsh -File scripts/build_desktop.ps1 -Package
#>
[CmdletBinding()]
param(
    [ValidateSet('current', 'windows', 'linux', 'macos')]
    [string]$Target = 'current',
    [switch]$Package,
    [switch]$NoClean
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
$sw = [System.Diagnostics.Stopwatch]::StartNew()

# ── 0. Какая ОС и какая цель ─────────────────────────────────────────────────
$hostOs = if ($IsWindows -or $env:OS -eq 'Windows_NT') { 'windows' }
          elseif ($IsMacOS) { 'macos' }
          else { 'linux' }

if ($Target -eq 'current') { $Target = $hostOs }

if ($Target -ne $hostOs) {
    Bad "Flutter Desktop не кросс-компилируется."
    Bad "Сейчас хост: $hostOs, запрошена цель: $Target."
    switch ($Target) {
        'windows' { Warn "Соберите на Windows: flutter build windows --release" }
        'linux'   { Warn "Соберите на Linux:   flutter build linux --release" }
        'macos'   { Warn "Соберите на macOS:   flutter build macos --release" }
    }
    exit 1
}

if (-not (Get-Command flutter -ErrorAction SilentlyContinue)) { Bad "Flutter SDK не найден в PATH"; exit 1 }
if (-not (Test-Path (Join-Path $clientDir $Target))) {
    Bad "Нет client/$Target. Сначала: pwsh -File scripts/bootstrap_client.ps1"
    exit 1
}

Write-Host "Хост: $hostOs · цель: $Target" -ForegroundColor Cyan

# ── 1. Предварительные требования ────────────────────────────────────────────
Step "Проверка инструментов сборки"
if ($Target -eq 'windows') {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (Test-Path $vswhere) {
        $vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
        if ($vs) { Ok "Visual Studio C++: $vs" } else { Warn "Не найден workload «Desktop development with C++»" }
    } else { Warn "vswhere не найден — проверьте наличие Visual Studio 2022 с C++" }
}
elseif ($Target -eq 'linux') {
    foreach ($t in @('cmake', 'ninja', 'clang', 'pkg-config')) {
        if (Get-Command $t -ErrorAction SilentlyContinue) { Ok "$t найден" } else { Warn "$t не найден (apt install clang cmake ninja-build libgtk-3-dev)" }
    }
}
elseif ($Target -eq 'macos') {
    if (Get-Command xcodebuild -ErrorAction SilentlyContinue) { Ok "xcodebuild найден" } else { Warn "Xcode не найден" }
}

# ── 2. Сборка ────────────────────────────────────────────────────────────────
Push-Location $clientDir
try {
    if (-not $NoClean) { Step "flutter clean"; & flutter clean } else { Warn "-NoClean" }

    Step "flutter pub get"
    & flutter pub get
    if ($LASTEXITCODE -ne 0) { throw "flutter pub get: код $LASTEXITCODE" }

    Step "flutter build $Target --release"
    # Адрес бэкенда, зашиваемый в сборку (CI передаёт MANGAFLOW_API_BASE_URL).
    $dartDefines = @()
    if ($env:MANGAFLOW_API_BASE_URL) {
        $dartDefines += "--dart-define=MANGAFLOW_API_BASE_URL=$($env:MANGAFLOW_API_BASE_URL)"
        Ok "Адрес бэкенда в сборке: $($env:MANGAFLOW_API_BASE_URL)"
    }
    & flutter build $Target --release @dartDefines
    if ($LASTEXITCODE -ne 0) { throw "Сборка завершилась с кодом $LASTEXITCODE" }

    Ok "Сборка завершена за $([math]::Round($sw.Elapsed.TotalMinutes, 1)) мин"
}
finally { Pop-Location }

# ── 3. Где лежит результат ───────────────────────────────────────────────────
$bundleDir = switch ($Target) {
    'windows' { Join-Path $clientDir 'build\windows\x64\runner\Release' }
    'linux'   { Join-Path $clientDir 'build\linux\x64\release\bundle' }
    'macos'   { Join-Path $clientDir 'build\macos\Build\Products\Release' }
}

if (-not (Test-Path $bundleDir)) { Bad "Не найден каталог сборки: $bundleDir"; exit 1 }

Step "Результат"
Ok $bundleDir
Get-ChildItem -Path $bundleDir -File | Select-Object -First 12 |
    ForEach-Object { Write-Host ("      {0,-40} {1,10:N0} байт" -f $_.Name, $_.Length) }

# ── 4. Упаковка ──────────────────────────────────────────────────────────────
if ($Package -and $Target -eq 'windows') {
    Step "Упаковка"
    New-Item -ItemType Directory -Path $distDir -Force | Out-Null

    $version = (Select-String -Path (Join-Path $clientDir 'pubspec.yaml') -Pattern '^version:\s*(\S+)' |
                Select-Object -First 1).Matches.Groups[1].Value -replace '\+.*$', ''
    if (-not $version) { $version = '1.0.0' }

    $zipPath = Join-Path $distDir "MangaFlow-$version-windows-x64.zip"
    if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
    Compress-Archive -Path (Join-Path $bundleDir '*') -DestinationPath $zipPath -CompressionLevel Optimal
    Ok "ZIP: $zipPath  ($([math]::Round((Get-Item $zipPath).Length / 1MB, 1)) МБ)"

    # Inno Setup, если установлен
    $iscc = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1

    $issScript = Join-Path $repoRoot 'scripts\windows\mangaflow.iss'
    if ($iscc -and (Test-Path $issScript)) {
        & $iscc "/DMyAppVersion=$version" "/DSourceDir=$bundleDir" "/DOutputDir=$distDir" $issScript
        if ($LASTEXITCODE -eq 0) { Ok "Установщик собран" } else { Warn "ISCC вернул $LASTEXITCODE" }
    } else {
        Warn "Inno Setup не найден — установщик не собран (ZIP готов к использованию)"
    }
}

Write-Host ""
Write-Host "Запуск:" -ForegroundColor Green
switch ($Target) {
    'windows' { Write-Host "  & '$bundleDir\mangaflow.exe'" }
    'linux'   { Write-Host "  '$bundleDir/mangaflow'" }
    'macos'   { Write-Host "  open '$bundleDir/mangaflow.app'" }
}
Write-Host ""
Warn "Для переноса на другую машину копируйте ВЕСЬ каталог сборки, а не только исполняемый файл."
