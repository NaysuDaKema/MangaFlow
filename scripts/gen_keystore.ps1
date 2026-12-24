<#
.SYNOPSIS
    Создаёт release-keystore для подписи Android-сборки MangaFlow
    и файл key.properties, который читает android/app/build.gradle.kts.

.DESCRIPTION
    Файлы создаются в client/android/app/ и уже перечислены в .gitignore —
    они НИКОГДА не должны попадать в репозиторий.

    Keystore нельзя восстановить. Потеряете файл или пароль — потеряете
    возможность обновлять приложение в Google Play под тем же пакетом.
    Сделайте резервную копию в надёжном месте.

.PARAMETER Alias
    Псевдоним ключа. По умолчанию mangaflow.

.PARAMETER ValidityDays
    Срок действия ключа в днях. Google требует минимум 25 лет после
    предполагаемой даты последнего обновления, поэтому по умолчанию 10000 (~27 лет).

.PARAMETER Force
    Перезаписать существующий keystore.

.EXAMPLE
    pwsh -File scripts/gen_keystore.ps1
    pwsh -File scripts/gen_keystore.ps1 -Alias mykey -Force
#>
[CmdletBinding()]
param(
    [string]$Alias = 'mangaflow',
    [int]$ValidityDays = 10000,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$repoRoot  = Split-Path -Parent $PSScriptRoot
$appDir    = Join-Path $repoRoot 'client\android\app'
$storeFile = 'mangaflow-release.jks'
$storePath = Join-Path $appDir $storeFile
$propsPath = Join-Path $appDir 'key.properties'

if (-not (Test-Path $appDir)) {
    Write-Host "Нет каталога $appDir" -ForegroundColor Red
    Write-Host "Сначала выполните: pwsh -File scripts/bootstrap_client.ps1" -ForegroundColor Yellow
    exit 1
}

$keytool = Get-Command keytool -ErrorAction SilentlyContinue
if (-not $keytool) {
    Write-Host "keytool не найден в PATH." -ForegroundColor Red
    Write-Host "Установите JDK 17 и добавьте его bin в PATH, либо укажите полный путь." -ForegroundColor Yellow
    Write-Host "Обычно: C:\Program Files\Java\jdk-17\bin\keytool.exe" -ForegroundColor Yellow
    exit 1
}
Write-Host "keytool: $($keytool.Source)" -ForegroundColor Cyan

if ((Test-Path $storePath) -and -not $Force) {
    Write-Host "Keystore уже существует: $storePath" -ForegroundColor Yellow
    Write-Host "Используйте -Force, чтобы перезаписать (это сломает обновления для уже выпущенных сборок!)." -ForegroundColor Yellow
    exit 1
}

# ── Пароль ───────────────────────────────────────────────────────────────────
$secure = Read-Host -Prompt "Пароль для keystore (Enter — сгенерировать случайный)" -AsSecureString
$plain  = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
            [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))

if ([string]::IsNullOrWhiteSpace($plain)) {
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $plain = [Convert]::ToBase64String($bytes).Replace('+','A').Replace('/','B').Replace('=','')
    Write-Host ""
    Write-Host "Сгенерированный пароль: $plain" -ForegroundColor Green
    Write-Host "СОХРАНИТЕ ЕГО. Восстановить нельзя." -ForegroundColor Yellow
    Write-Host ""
}

if ($plain.Length -lt 6) { Write-Host "Пароль слишком короткий (минимум 6 символов)." -ForegroundColor Red; exit 1 }

# ── Генерация ────────────────────────────────────────────────────────────────
Write-Host "==> keytool -genkeypair" -ForegroundColor Cyan

& $keytool.Source -genkeypair -v `
    -keystore $storePath `
    -storetype JKS `
    -keyalg RSA `
    -keysize 2048 `
    -validity $ValidityDays `
    -alias $Alias `
    -storepass $plain `
    -keypass $plain `
    -dname "CN=MangaFlow, OU=Self-hosted, O=MangaFlow, C=RU"

if ($LASTEXITCODE -ne 0) { Write-Host "keytool завершился с кодом $LASTEXITCODE" -ForegroundColor Red; exit 1 }

# ── key.properties ───────────────────────────────────────────────────────────
# Пишем БЕЗ BOM: `java.util.Properties.load()` не удаляет BOM, и первый ключ
# превратился бы в "\uFEFFstorePassword" — сборка падала бы с сообщением
# "SigningConfig "release" is missing required property "storePassword"".
# (build.gradle.kts тоже терпим к BOM, но писать его всё равно не нужно.)
$propsContent = @"
# MangaFlow — подпись release-сборки Android.
# НЕ КОММИТИТЬ. Файл в .gitignore.
# Читается в client/android/app/build.gradle.kts.
storePassword=$plain
keyPassword=$plain
keyAlias=$Alias
storeFile=$storeFile
"@
[System.IO.File]::WriteAllText($propsPath, $propsContent, (New-Object System.Text.UTF8Encoding($false)))

Write-Host ""
Write-Host "Готово." -ForegroundColor Green
Write-Host "  keystore:       $storePath"
Write-Host "  key.properties: $propsPath"
Write-Host ""
Write-Host "Обязательно:" -ForegroundColor Yellow
Write-Host "  1. Сделайте резервную копию .jks и пароля ВНЕ репозитория."
Write-Host "  2. Проверьте, что 'git status' не показывает эти файлы."
Write-Host ""
Write-Host "Сборка:  pwsh -File scripts/build_apk.ps1"
