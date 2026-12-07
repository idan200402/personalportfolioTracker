# Start the local application if needed, then open it in the default browser.
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$appPath = Join-Path $projectRoot 'app.py'
$appUrl = 'http://127.0.0.1:8501'

function Test-TrackerServer {
    try {
        $response = Invoke-WebRequest -Uri "$appUrl/_stcore/health" -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200 -and $response.Content.Trim() -eq 'ok'
    } catch {
        return $false
    }
}

try {
    if (-not (Test-TrackerServer)) {
        if (-not (Test-Path -LiteralPath $pythonPath)) {
            throw 'The project Python environment is missing. Follow the installation instructions in README.md.'
        }
        $launchArguments = '-m streamlit run "{0}" --server.address 127.0.0.1 --server.port 8501 --server.headless true' -f $appPath
        $serverProcess = Start-Process -FilePath $pythonPath -ArgumentList $launchArguments -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru
        $deadline = (Get-Date).AddSeconds(60)
        while (-not (Test-TrackerServer)) {
            $serverProcess.Refresh()
            if ($serverProcess.HasExited) {
                throw 'The application did not start. Run launch.bat in the project folder to see its error output.'
            }
            if ((Get-Date) -gt $deadline) {
                throw 'The application is taking too long to start. Run launch.bat in the project folder for details.'
            }
            Start-Sleep -Milliseconds 500
        }
    }
    Start-Process $appUrl
} catch {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Portfolio Ledger', 'OK', 'Error') | Out-Null
    exit 1
}
