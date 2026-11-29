param([Parameter(Mandatory)][string]$Setup)
$ErrorActionPreference = "Stop"
$program = Join-Path $env:LOCALAPPDATA "Programs/NetworkManagerWeb"
$dataDir = Join-Path $env:LOCALAPPDATA "Network_Manager/web"
$shortcut = Join-Path ([Environment]::GetFolderPath("Programs")) "Network Manager Web.lnk"
if ((Test-Path $program) -or (Test-Path $dataDir) -or (Test-Path $shortcut)) {
    throw "Eseguire su un account Windows di prova vuoto."
}
function Run-Setup([string]$file) {
    $run = Start-Process -FilePath $file -ArgumentList "/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART" -WindowStyle Hidden -Wait -PassThru
    if ($run.ExitCode -ne 0) { throw "Errore installer $($run.ExitCode)" }
}
# Reproduce the previous ZIP installer's program and data layout.
New-Item -ItemType Directory -Path $program,$dataDir -Force | Out-Null
Copy-Item dist/NetworkManagerWeb.exe $program
$database = Join-Path $dataDir "network.sqlite3"
python -c "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); db.execute('CREATE TABLE upgrade_probe(tag)'); db.execute('INSERT INTO upgrade_probe VALUES (123)'); db.commit()" $database
if ($LASTEXITCODE) { throw "Preparazione database fallita." }
Run-Setup $Setup
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut)
$exe = Join-Path $program "NetworkManagerWeb.exe"
if ($link.TargetPath -ne $exe) { throw "Collegamento Start non valido." }
& $exe --check-package
if ($LASTEXITCODE) { throw "Verifica del pacchetto installato fallita." }
$server = Start-Process -FilePath $link.TargetPath -ArgumentList "--no-browser","--port","18199" -WindowStyle Hidden -PassThru
try {
    $html = ""
    for ($i = 0; $i -lt 45; $i++) {
        try { $html = (Invoke-WebRequest "http://127.0.0.1:18199/" -TimeoutSec 2).Content; break }
        catch { Start-Sleep -Seconds 1 }
    }
    if ($html -notmatch 'class="app-version">v' -or $html -match 'data-view="ports"') {
        throw "Interfaccia web installata non valida."
    }
} finally {
    if (-not $server.HasExited) { & taskkill /PID $server.Id /T /F | Out-Null }
}
Run-Setup $Setup
Run-Setup (Join-Path $program "unins000.exe")
if ((Test-Path $exe) -or (Test-Path $shortcut)) { throw "Disinstallazione incompleta." }
python -c "import sqlite3,sys; assert sqlite3.connect(sys.argv[1]).execute('SELECT tag FROM upgrade_probe').fetchone()==(123,)" $database
if ($LASTEXITCODE) { throw "Dati precedenti non conservati." }
