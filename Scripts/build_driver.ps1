param (
    [ValidateSet("Debug", "Release")]
    [string]$Configuration = "Debug",
    [switch]$SkipSign
)

$ErrorActionPreference = "Stop"

$vsPath     = "C:\Program Files\Microsoft Visual Studio\18\Community"
$vcvars     = Join-Path $vsPath "VC\Auxiliary\Build\vcvars64.bat"
$wdkVersion = "10.0.26100.0"
$wdkInclude = "C:\Program Files (x86)\Windows Kits\10\Include\$wdkVersion"
$wdkLib     = "C:\Program Files (x86)\Windows Kits\10\Lib\$wdkVersion"
$inf2cat    = "C:\Program Files (x86)\Windows Kits\10\bin\$wdkVersion\x86\Inf2Cat.exe"
$signtool   = "C:\Program Files (x86)\Windows Kits\10\bin\$wdkVersion\x64\signtool.exe"

$workspaceRoot = $PSScriptRoot | Split-Path -Parent
$srcDir = Join-Path $workspaceRoot "MinifilterDriver"
$outDir = Join-Path $srcDir "bin"
$objDir = Join-Path $srcDir "obj"

if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Path $outDir | Out-Null }
if (-not (Test-Path $objDir)) { New-Item -ItemType Directory -Path $objDir | Out-Null }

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
$sysFile = Join-Path $outDir "RansomAgent.sys"
$catFile = Join-Path $outDir "RansomAgent.cat"
$cerFile = Join-Path $outDir "RansomAgentTest.cer"

# Clean previous outputs so Inf2Cat only sees fresh .sys and .inf
Remove-Item -Path (Join-Path $outDir "*.obj"), (Join-Path $outDir "*.cat"), (Join-Path $outDir "*.cer") -Force -ErrorAction SilentlyContinue
Remove-Item -Path (Join-Path $objDir "*.obj") -Force -ErrorAction SilentlyContinue
if (Test-Path $sysFile) { Remove-Item -Path $sysFile -Force }

if (Test-Path $infFile) {
    Copy-Item $infFile $infDest -Force
} else {
    Write-Host "[ERROR] INF file not found: $infFile" -ForegroundColor Red
    exit 1
}

if ($Configuration -eq "Release") {
    $optFlags   = "/O2 /Oi"
    $dbgDefines = "/D DEVL=1"
} else {
    $optFlags   = "/Od /Oi"
    $dbgDefines = "/D DEVL=1 /D DBG=1"
}

$clSources = ($sourceNames | ForEach-Object { "`"$_`"" }) -join " "
$objInputs = ($sourceNames | ForEach-Object {
    $baseName = [System.IO.Path]::GetFileNameWithoutExtension($_)
    "`"obj\$baseName.obj`""
}) -join " "

# Run inside $srcDir to avoid any Unicode path issues with cl.exe / cmd.exe
Push-Location $srcDir
$tempBase = $null
$tempBat  = $null
try {
    $cmd = @"
@echo off
chcp 65001 >nul
call "$vcvars" >nul

echo [1/5] Compiling ($Configuration): $clSources
cl.exe /c /nologo /W3 /WX- $optFlags /kernel /std:c17 /FC ^
  /I "$wdkInclude\km" ^
  /I "$wdkInclude\km\crt" ^
  /I "$wdkInclude\shared" ^
  /D _AMD64_ /D AMD64 /D CONDITION_HANDLING=1 /D NT_UP=1 /D NT_INST=0 /D WIN32=100 /D _NT1X_=100 /D WINNT=1 /D _WIN32_WINNT=0x0A00 /D WINVER=0x0A00 $dbgDefines ^
  /Fo"obj/" $clSources

if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%

echo [2/5] Linking bin\RansomAgent.sys (/INTEGRITYCHECK)...
link.exe /nologo /DRIVER /ENTRY:DriverEntry /SUBSYSTEM:NATIVE /INTEGRITYCHECK /MERGE:_PAGE=PAGE /MERGE:_TEXT=.text /SECTION:INIT,d /OPT:REF /OPT:ICF /INCREMENTAL:NO ^
  /LIBPATH:"$wdkLib\km\x64" ^
  fltMgr.lib ntoskrnl.lib BufferOverflowK.lib hal.lib ^
  /OUT:"bin\RansomAgent.sys" $objInputs

if %ERRORLEVEL% neq 0 exit /b %ERRORLEVEL%
"@

    $tempBase   = [System.IO.Path]::GetTempFileName()
    $tempBat    = "$tempBase.bat"
    $utf8NoBom  = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($tempBat, $cmd, $utf8NoBom)

    & cmd.exe /c $tempBat
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0 -or -not (Test-Path $sysFile)) {
        Write-Host ""
        Write-Host "[ERROR] Driver build failed with exit code $exitCode" -ForegroundColor Red
        exit 1
    }
}
finally {
    if ($tempBat -and (Test-Path $tempBat)) { Remove-Item -Path $tempBat -Force -ErrorAction SilentlyContinue }
    if ($tempBase -and (Test-Path $tempBase)) { Remove-Item -Path $tempBase -Force -ErrorAction SilentlyContinue }
    Pop-Location
}

if (-not $SkipSign) {
    if (-not (Test-Path $inf2cat)) {
        Write-Host "[ERROR] Inf2Cat.exe not found: $inf2cat" -ForegroundColor Red
        exit 1
    }
    if (-not (Test-Path $signtool)) {
        Write-Host "[ERROR] signtool.exe not found: $signtool" -ForegroundColor Red
        exit 1
    }

    $certSubject = "CN=RansomAgent Test Cert"
    $cert = Get-ChildItem "Cert:\CurrentUser\My" |
        Where-Object { $_.Subject -eq $certSubject -and $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date) } |
        Sort-Object NotAfter -Descending |
        Select-Object -First 1

    if (-not $cert) {
        Write-Host "[3/5] Creating self-signed Test Certificate ($certSubject)..." -ForegroundColor Yellow
        $cert = New-SelfSignedCertificate `
            -Type CodeSigningCert `
            -Subject $certSubject `
            -KeyUsage DigitalSignature `
            -KeyAlgorithm RSA `
            -KeyLength 2048 `
            -HashAlgorithm SHA256 `
            -NotAfter (Get-Date).AddYears(3) `
            -CertStoreLocation "Cert:\CurrentUser\My"
    } else {
        Write-Host "[3/5] Reusing Test Certificate ($($cert.Thumbprint))..." -ForegroundColor Cyan
    }

    # Use an ASCII temp staging directory because Inf2Cat.exe fails on non-ASCII Unicode paths
    $catStage = Join-Path ([System.IO.Path]::GetTempPath()) ("RansomAgent_cat_" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $catStage -Force | Out-Null
    try {
        Copy-Item $sysFile (Join-Path $catStage "RansomAgent.sys") -Force
        Copy-Item $infDest (Join-Path $catStage "RansomAgent.inf") -Force

        Push-Location $catStage
        try {
            Write-Host "[3.5/5] Signing RansomAgent.sys..."
            & $signtool sign /fd SHA256 /sha1 $cert.Thumbprint /s My "RansomAgent.sys"
            if ($LASTEXITCODE -ne 0) {
                Write-Host "[ERROR] signtool failed on RansomAgent.sys (exit $LASTEXITCODE)" -ForegroundColor Red
                exit 1
            }

            Write-Host "[4/5] Generating RansomAgent.cat via Inf2Cat (Windows 10 x64)..."
            & $inf2cat /driver:. /os:10_X64
            $stagedCat = Join-Path $catStage "RansomAgent.cat"
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path $stagedCat)) {
                Write-Host "[ERROR] Inf2Cat failed (exit $LASTEXITCODE)" -ForegroundColor Red
                exit 1
            }

            Write-Host "[5/5] Signing RansomAgent.cat..."
            & $signtool sign /fd SHA256 /sha1 $cert.Thumbprint /s My "RansomAgent.cat"
            if ($LASTEXITCODE -ne 0) {
                Write-Host "[ERROR] signtool failed on RansomAgent.cat (exit $LASTEXITCODE)" -ForegroundColor Red
                exit 1
            }

            Copy-Item (Join-Path $catStage "RansomAgent.sys") $sysFile -Force
            Copy-Item $stagedCat $catFile -Force
        }
        finally {
            Pop-Location
        }
    }
    finally {
        if (Test-Path $catStage) {
            Remove-Item -Path $catStage -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    # Export public .cer AFTER Inf2Cat so Inf2Cat only scans .sys and .inf
    Export-Certificate -Cert $cert -FilePath $cerFile -Force | Out-Null
}

$sysInfo = Get-Item $sysFile
Write-Host ""
Write-Host "==========================================================" -ForegroundColor Green
Write-Host " [SUCCESS] Minifilter Driver built ($Configuration)!" -ForegroundColor Green
Write-Host " SYS:  $sysFile ($($sysInfo.Length) bytes)" -ForegroundColor Cyan
Write-Host " INF:  $infDest" -ForegroundColor Cyan
if (-not $SkipSign) {
    $catInfo = Get-Item $catFile
    Write-Host " CAT:  $catFile ($($catInfo.Length) bytes)" -ForegroundColor Cyan
    Write-Host " CER:  $cerFile" -ForegroundColor Cyan
}
Write-Host "==========================================================" -ForegroundColor Green
