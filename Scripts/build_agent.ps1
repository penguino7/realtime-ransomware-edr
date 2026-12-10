param (
    [ValidateSet("Debug", "Release")]
    [string]$Configuration = "Release"
)

$ErrorActionPreference = "Stop"

$vsPath   = "C:\Program Files\Microsoft Visual Studio\18\Community"
$vcvars   = Join-Path $vsPath "VC\Auxiliary\Build\vcvars64.bat"
$sdkLib   = "C:\Program Files (x86)\Windows Kits\10\Lib\10.0.26100.0\um\x64"

$workspaceRoot = $PSScriptRoot | Split-Path -Parent
$agentDir      = Join-Path $workspaceRoot "UserAgent"
$outDir        = Join-Path $agentDir "bin"
$objDir        = Join-Path $agentDir "obj"

if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Path $outDir | Out-Null }
if (-not (Test-Path $objDir)) { New-Item -ItemType Directory -Path $objDir | Out-Null }

$sourceRelPaths = @(
    "src\driver_listener.c",
    "src\irp_logger.c",
    "src\main.c"
)

foreach ($rel in $sourceRelPaths) {
    $full = Join-Path $agentDir $rel
    if (-not (Test-Path $full)) {
        Write-Host "[ERROR] Source file not found: $full" -ForegroundColor Red
        exit 1
    }
}

$exeFile = Join-Path $outDir "RansomAgent.exe"
Remove-Item -Path (Join-Path $objDir "*.obj") -Force -ErrorAction SilentlyContinue
if (Test-Path $exeFile) { Remove-Item -Path $exeFile -Force }

if ($Configuration -eq "Release") {
    $clFlags = "/O2 /MT"
} else {
    $clFlags = "/Od /Zi /MTd"
}

$clSources = ($sourceRelPaths | ForEach-Object { "`"$_`"" }) -join " "
$objInputs = ($sourceRelPaths | ForEach-Object {
    $base = [System.IO.Path]::GetFileNameWithoutExtension($_)
    "`"obj\$base.obj`""
}) -join " "

# Run inside $agentDir so cl.exe never sees Unicode characters in workspace root
Push-Location $agentDir
$tempBase = $null
$tempBat  = $null
try {
    $cmd = @"
@echo off
chcp 65001 >nul
call "$vcvars" >nul

echo [1/2] Compiling UserAgent ($Configuration)...
cl.exe /c /nologo /W3 /WX $clFlags /std:c17 /FC ^
  /I "include" ^
  /I "..\MinifilterDriver" ^
  /Fo"obj/" $clSources

if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%

echo [2/2] Linking bin\RansomAgent.exe...
link.exe /nologo /SUBSYSTEM:CONSOLE /OPT:REF /OPT:ICF /INCREMENTAL:NO ^
  /LIBPATH:"$sdkLib" ^
  fltLib.lib ^
  /OUT:"bin\RansomAgent.exe" $objInputs

if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%
"@

    $tempBase  = [System.IO.Path]::GetTempFileName()
    $tempBat   = "$tempBase.bat"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($tempBat, $cmd, $utf8NoBom)

    & cmd.exe /c $tempBat
    $exitCode = $LASTEXITCODE

    if ($exitCode -eq 0 -and (Test-Path $exeFile)) {
        $exeInfo = Get-Item $exeFile
        Write-Host ""
        Write-Host "==========================================================" -ForegroundColor Green
        Write-Host " [SUCCESS] UserAgent built ($Configuration)!" -ForegroundColor Green
        Write-Host " Binary: $exeFile ($($exeInfo.Length) bytes)" -ForegroundColor Cyan
        Write-Host "==========================================================" -ForegroundColor Green
    } else {
        Write-Host ""
        Write-Host "[ERROR] UserAgent build failed with exit code $exitCode" -ForegroundColor Red
        exit 1
    }
}
finally {
    if ($tempBat -and (Test-Path $tempBat)) { Remove-Item -Path $tempBat -Force -ErrorAction SilentlyContinue }
    if ($tempBase -and (Test-Path $tempBase)) { Remove-Item -Path $tempBase -Force -ErrorAction SilentlyContinue }
    Pop-Location
}
