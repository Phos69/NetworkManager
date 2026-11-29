param([string]$Python = "python", [string]$Iscc = "ISCC.exe", [string]$Tag)
$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $versionArgs = @("tools/catalog.py")
    if ($Tag) { $versionArgs += @("--tag", $Tag) }
    $version = & $Python @versionArgs
    if ($LASTEXITCODE -ne 0) { throw "Versione del pacchetto non valida." }
    if (-not (Get-Command $Iscc -ErrorAction SilentlyContinue)) {
        $Iscc = @("$env:LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe", "${env:ProgramFiles(x86)}/Inno Setup 6/ISCC.exe") |
            Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
    if (-not $Iscc) { throw "Installare Inno Setup 6 per creare il setup." }
    & $Python tools/bundle-notices.py
    if ($LASTEXITCODE -ne 0) { throw "Raccolta delle licenze fallita." }
    & $Python -m PyInstaller --noconfirm --onefile --name NetworkManagerWeb --specpath build --paths src `
        --add-data "${PWD}/src/network_manager/web/static:network_manager/web/static" `
        --add-data "${PWD}/src/network_manager/web/templates:network_manager/web/templates" `
        --add-data "${PWD}/src/network_manager/assets/mdi:network_manager/assets/mdi"  --hidden-import keyring.backends.Windows --collect-submodules win32ctypes --collect-all pysnmp --collect-submodules pyasn1 --collect-data tzdata --exclude-module PySide6 `
        run_web.py
    if ($LASTEXITCODE -ne 0) { throw "Build PyInstaller fallita." }
    & $Iscc "/DAppVersion=$version" tools/windows.iss
    if ($LASTEXITCODE -ne 0) { throw "Creazione installer fallita." }
} finally {
    Pop-Location
}
