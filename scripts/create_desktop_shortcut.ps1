# Run again if the project folder is moved or the shortcut is removed.
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$desktopPath = [Environment]::GetFolderPath('Desktop')
$shortcutPath = Join-Path $desktopPath 'Portfolio Ledger.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$shortcut.Arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f (Join-Path $PSScriptRoot 'launch_desktop.ps1')
$shortcut.WorkingDirectory = $projectRoot
$shortcut.IconLocation = '{0},0' -f (Join-Path $projectRoot 'assets\portfolio.ico')
$shortcut.Description = 'Open the local Portfolio Ledger investment tracker'
$shortcut.WindowStyle = 7
$shortcut.Save()
Write-Output "Created desktop shortcut: $shortcutPath"
