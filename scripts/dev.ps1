<#
.SYNOPSIS
    Поднимает окружение разработки MangaFlow: backend на :8000, translator на :8100,
    (опционально) Flutter-клиент. Логи пишутся в logs/.

.DESCRIPTION
    В каждом сервисе создаётся .venv, ставятся зависимости (если ещё не стоят),
    копируется .env.example -> .env, затем процессы запускаются в фоне.
    Ctrl+C останавливает всё, что запустил скрипт.

.PARAMETER NoClient
    Не запускать Flutter-клиент (только backend + translator).

.PARAMETER Device
    Целевое устройство Flutter (windows, linux, macos, chrome, <android-id>).

.PARAMETER BackendOnly
    Запустить только backend (без воркера перевода).

.PARAMETER Reinstall
    Переустановить зависимости в обоих venv.

.EXAMPLE
    pwsh -File scripts/dev.ps1
    pwsh -File scripts/dev.ps1 -NoClient
    pwsh -File scripts/dev.ps1 -Device windows -Reinstall
#>
[CmdletBinding()]
param(
    [switch]$NoClient,
    [string]$Device = 'windows',
    [switch]$BackendOnly,
    [switch]$Reinstall
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Step { param([string]$m) Write-Host "==> $m" -ForegroundColor Cyan }
function Ok   { param([string]$m) Write-Host "    $m" -ForegroundColor Green }
function Warn { param([string]$m) Write-Host "    $m" -ForegroundColor Yellow }
function Bad  { param([string]$m) Write-Host "    $m" -ForegroundColor Red }

$repoRoot   = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $repoRoot 'backend'
$workerDir  = Join-Path $repoRoot 'translator'
$clientDir  = Join-Path $repoRoot 'client'
$logsDir    = Join-Path $repoRoot 'logs'
New-Item -ItemType Directory -Path $logsDir -Force | Out-Null

$py = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $py) { Bad "python не найден в PATH"; exit 1 }
Ok "python: $($py.Source)"

$procs = New-Object System.Collections.ArrayList

function Initialize-Service {
    param([string]$Name, [string]$Dir)

    Step "$Name ($Dir)"
    $venv = Join-Path $Dir '.venv'
    $venvPy = Join-Path $venv 'Scripts\python.exe'

    if (-not (Test-Path $venvPy) -or $Reinstall) {
        if ($Reinstall -and (Test-Path $venv)) { Remove-Item -LiteralPath $venv -Recurse -Force }
        Write-Host "    создаю venv..."
        & python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "python -m venv завершился с кодом $LASTEXITCODE" }
        Write-Host "    pip install -r requirements.txt ..."
        & $venvPy -m pip install --upgrade pip --quiet
        & $venvPy -m pip install -r (Join-Path $Dir 'requirements.txt') --quiet
        if ($LASTEXITCODE -ne 0) { Warn "pip вернул $LASTEXITCODE — проверьте вывод вручную" }
        Ok "зависимости установлены"
    } else {
        Ok "venv уже готов"
    }

    $envFile    = Join-Path $Dir '.env'
    $envExample = Join-Path $Dir '.env.example'
    if (-not (Test-Path $envFile) -and (Test-Path $envExample)) {
        Copy-Item $envExample $envFile
        Ok "создан .env из .env.example"
    }
    return $venvPy
}

function Start-Service {
    param([string]$Name, [string]$Dir, [string]$Python, [string]$LogName)
    $log = Join-Path $logsDir "$LogName.log"
    $err = Join-Path $logsDir "$LogName.err.log"
    $p = Start-Process -FilePath $Python `
        -ArgumentList 'run.py' `
        -WorkingDirectory $Dir `
        -RedirectStandardOutput $log `
        -RedirectStandardError $err `
        -PassThru -WindowStyle Hidden
    [void]$procs.Add($p)
    Ok "$Name запущен (PID $($p.Id)) — логи: logs\$LogName.log"
    return $p
}

function Wait-Http {
    param([string]$Url, [int]$TimeoutSec = 40)
    for ($i = 0; $i -lt $TimeoutSec; $i++) {
        try {
            $r = Invoke-WebRequest -Uri $Url -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
            if ($r.StatusCode -eq 200) { return $true }
        } catch { Start-Sleep -Seconds 1 }
    }
    return $false
}

try {
    # ── backend ──────────────────────────────────────────────────────────────
    $bePy = Initialize-Service -Name 'backend' -Dir $backendDir
    Start-Service -Name 'backend' -Dir $backendDir -Python $bePy -LogName 'backend' | Out-Null
    if (Wait-Http -Url 'http://127.0.0.1:8000/api/v1/health') { Ok "backend отвечает: http://127.0.0.1:8000/api/v1/health" }
    else { Warn "backend не ответил за 40 с — смотрите logs\backend.err.log" }

    # ── translator ───────────────────────────────────────────────────────────
    if (-not $BackendOnly) {
        $trPy = Initialize-Service -Name 'translator' -Dir $workerDir
        Start-Service -Name 'translator' -Dir $workerDir -Python $trPy -LogName 'translator' | Out-Null
        if (Wait-Http -Url 'http://127.0.0.1:8100/health') { Ok "translator отвечает: http://127.0.0.1:8100/health" }
        else { Warn "translator не ответил за 40 с — смотрите logs\translator.err.log" }
    }

    # ── client ───────────────────────────────────────────────────────────────
    if (-not $NoClient) {
        Step "Flutter-клиент ($Device)"
        if (-not (Test-Path (Join-Path $clientDir $Device))) {
            Warn "Нет client/$Device — сначала выполните: pwsh -File scripts/bootstrap_client.ps1"
        } elseif (-not (Get-Command flutter -ErrorAction SilentlyContinue)) {
            Warn "Flutter SDK не найден в PATH"
        } else {
            Push-Location $clientDir
            try {
                & flutter pub get
                Write-Host ""
                Ok "Запускаю flutter run -d $Device (Ctrl+C остановит всё)"
                & flutter run -d $Device
            }
            finally { Pop-Location }
        }
    } else {
        Write-Host ""
        Ok "Сервисы работают. Ctrl+C — остановить."
        Write-Host "    backend:    http://127.0.0.1:8000/api/v1/health"
        if (-not $BackendOnly) { Write-Host "    translator: http://127.0.0.1:8100/health" }
        Write-Host "    docs:       http://127.0.0.1:8000/docs"
        while ($true) { Start-Sleep -Seconds 5 }
    }
}
finally {
    Write-Host ""
    Step "Остановка запущенных сервисов"
    foreach ($p in $procs) {
        if ($p -and -not $p.HasExited) {
            try { Stop-Process -Id $p.Id -Force -ErrorAction Stop; Ok "остановлен PID $($p.Id)" }
            catch { Warn "не удалось остановить PID $($p.Id)" }
        }
    }
    Ok "Логи: $logsDir"
}
