param (
    [ValidateSet("Debug", "Release")]
    [string]$Configuration = "Debug"
)

$ErrorActionPreference = "Stop"

$vsPath = "C:\Program Files\Microsoft Visual Studio\18\Community"
$vcvars = Join-Path $vsPath "VC\Auxiliary\Build\vcvars64.bat"
$wdkInclude = "C:\Program Files (x86)\Windows Kits\10\Include\10.0.26100.0"
$wdkLib = "C:\Program Files (x86)\Windows Kits\10\Lib\10.0.26100.0"

$workspaceRoot = $PSScriptRoot | Split-Path -Parent
$srcDir = Join-Path $workspaceRoot "MinifilterDriver"
$outDir = Join-Path $srcDir "bin"
if (-not (Test-Path $outDir)) {
    New-Item -ItemType Directory -Path $outDir | Out-Null
}

$sourceNames = @(
    "entropy.c",
    "process_manager.c",
    "filter_callbacks.c",
    "driver_entry.c"
)

foreach ($name in $sourceNames) {
    $fullPath = Join-Path $srcDir $name
    if (-not (Test-Path $fullPath)) {
        Write-Host "[ERROR] Source file not found: $fullPath" -ForegroundColor Red
        exit 1
    }
}

$infFile = Join-Path $srcDir "RansomAgent.inf"
$infDest = Join-Path $outDir "RansomAgent.inf"
if (Test-Path $infFile) {
    Copy-Item $infFile $infDest -Force
}

$sysFile = Join-Path $outDir "RansomAgent.sys"
Get-ChildItem -Path $outDir -Filter "*.obj" -ErrorAction SilentlyContinue | Remove-Item -Force
if (Test-Path $sysFile) {
    Remove-Item -Path $sysFile -Force
}

if ($Configuration -eq "Release") {
    $optFlags = "/O2 /Oi"
    $dbgDefines = "/D DEVL=1"
} else {
    $optFlags = "/Od /Oi"
    $dbgDefines = "/D DEVL=1 /D DBG=1"
}

$clSources = ($sourceNames | ForEach-Object { "`"$_`"" }) -join " "
$objInputs = ($sourceNames | ForEach-Object {
    $baseName = [System.IO.Path]::GetFileNameWithoutExtension($_)
    "`"bin\$baseName.obj`""
}) -join " "

# Run inside $srcDir to avoid any Unicode path issues with cl.exe / cmd.exe
Push-Location $srcDir
$tempBase = $null
$tempBat = $null
try {
    $cmd = @"
@echo off
chcp 65001 >nul
call "$vcvars" >nul

echo [1/2] Compiling ($Configuration): $clSources
cl.exe /c /nologo /W3 /WX- $optFlags /kernel /std:c17 /FC ^
  /I "$wdkInclude\km" ^
  /I "$wdkInclude\km\crt" ^
  /I "$wdkInclude\shared" ^
  /D _AMD64_ /D AMD64 /D CONDITION_HANDLING=1 /D NT_UP=1 /D NT_INST=0 /D WIN32=100 /D _NT1X_=100 /D WINNT=1 /D _WIN32_WINNT=0x0A00 /D WINVER=0x0A00 $dbgDefines ^
  /Fo"bin/" $clSources

if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%

echo [2/2] Linking bin\RansomAgent.sys (/INTEGRITYCHECK)...
link.exe /nologo /DRIVER /ENTRY:DriverEntry /SUBSYSTEM:NATIVE /INTEGRITYCHECK /MERGE:_PAGE=PAGE /MERGE:_TEXT=.text /SECTION:INIT,d /OPT:REF /OPT:ICF /INCREMENTAL:NO ^
  /LIBPATH:"$wdkLib\km\x64" ^
  fltMgr.lib ntoskrnl.lib BufferOverflowK.lib hal.lib ^
  /OUT:"bin\RansomAgent.sys" $objInputs

if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%
"@

    $tempBase = [System.IO.Path]::GetTempFileName()
    $tempBat = "$tempBase.bat"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($tempBat, $cmd, $utf8NoBom)

    & cmd.exe /c $tempBat
    $exitCode = $LASTEXITCODE

    if ($exitCode -eq 0 -and (Test-Path $sysFile)) {
        $sysInfo = Get-Item $sysFile
        Write-Host ""
        Write-Host "==========================================================" -ForegroundColor Green
        Write-Host " [SUCCESS] Minifilter Driver built ($Configuration)!" -ForegroundColor Green
        Write-Host " Binary: $sysFile ($($sysInfo.Length) bytes)" -ForegroundColor Cyan
        Write-Host " INF:    $infDest" -ForegroundColor Cyan
        Write-Host "==========================================================" -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "[ERROR] Driver build failed with exit code $exitCode" -ForegroundColor Red
        exit 1
    }
}
finally {
    if ($tempBat -and (Test-Path $tempBat)) {
        Remove-Item -Path $tempBat -Force -ErrorAction SilentlyContinue
    }
    if ($tempBase -and (Test-Path $tempBase)) {
        Remove-Item -Path $tempBase -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
