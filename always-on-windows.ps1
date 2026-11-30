# Always-on Momentum on a Windows PC that stays on (for example at the dealership).
# Run once from the unzipped folder, in PowerShell opened with "Run as administrator":
#   powershell -ExecutionPolicy Bypass -File .\always-on-windows.ps1
# It installs the tool for the signed-in Windows user and starts it with Windows itself: after a restart (for example a
# Windows update) it runs again without anyone signing in to the PC. Its browser has no window; sign in to Momentum
# in the dashboard (http://127.0.0.1:8765, menu Autopilot, button "Sign in to Momentum").
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw 'Open PowerShell with "Run as administrator" (needed to start the tool with Windows), then run this again.' }

$python = Get-Command py -ErrorAction SilentlyContinue
if ($python) { $base = 'py'; $baseArgs = @('-3') } else {
  $python = Get-Command python -ErrorAction SilentlyContinue
  if (-not $python) { throw 'Install Python 3.11 or newer from python.org (tick "Add python.exe to PATH"), then run this again.' }
  $base = 'python'; $baseArgs = @()
}
& $base @baseArgs -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11 or newer is required"'
if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 or newer is required. Install it from python.org, then run this again.' }

$app = Join-Path $env:LOCALAPPDATA 'MomentumAutopilot'
$venv = Join-Path $app '.venv'
$py = Join-Path $venv 'Scripts\python.exe'
$pyw = Join-Path $venv 'Scripts\pythonw.exe'
New-Item -ItemType Directory -Force -Path $app | Out-Null
$old = Get-ScheduledTask -TaskName 'Momentum Autopilot' -ErrorAction SilentlyContinue
if ($old) {
  # An update: the every-minute trigger would start the old build again while it is being reinstalled (and Windows
  # would refuse to replace files in use), so the task is switched off until it is registered again below.
  Disable-ScheduledTask -TaskName 'Momentum Autopilot' -ErrorAction SilentlyContinue | Out-Null
  Stop-ScheduledTask -TaskName 'Momentum Autopilot' -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 3
}
trap {
  # Stopped partway: the tool must not stay off. Start the build it had before again.
  if ($old) {
    Enable-ScheduledTask -TaskName 'Momentum Autopilot' -ErrorAction SilentlyContinue | Out-Null
    Start-ScheduledTask -TaskName 'Momentum Autopilot' -ErrorAction SilentlyContinue
  }
  break
}
if (-not (Test-Path $py)) { & $base @baseArgs -m venv $venv }
& $py -m pip install --upgrade pip
& $py -m pip install --force-reinstall --no-cache-dir .
if ($LASTEXITCODE -ne 0) { throw 'Installing the tool failed (see above). Nothing was changed in Windows.' }
# Chromium for the always-on browser, in this user's own folder (the default place, found again at every start).
& $py -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw 'Downloading the browser failed (see above). Check the internet connection and run this again.' }

& $py -m momentum.setup_cli --check
if ($LASTEXITCODE -ne 0) {
  $crm = Read-Host 'Your Momentum address (for example https://yourstore.udccrm.com)'
  $account = Read-Host 'Your name exactly as Momentum shows it at the top right'
  & $py -m momentum.setup_cli --crm $crm --account $account --force
  if ($LASTEXITCODE -ne 0) { throw 'The Momentum address or name was not accepted (see above). Run this again.' }
}

# Starts with Windows as this user, signed in or not. Windows does not restart a task whose program stopped or
# crashed, so a third trigger looks every minute: it starts the tool again if it is not running (never a second copy).
$action = New-ScheduledTaskAction -Execute $pyw -Argument '-m momentum.server --always-on --headless' -WorkingDirectory $app
$everyMinute = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$triggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"), $everyMinute)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 999 `
  -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'Momentum Autopilot' -Action $action -Trigger $triggers -Principal $principal -Settings $settings `
  -Description 'Momentum follow-ups: always-on browser and Autopilot' -Force | Out-Null
Start-ScheduledTask -TaskName 'Momentum Autopilot'

# The PC must not sleep or hibernate while plugged in, or Autopilot stops with it (the screen may still turn off).
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0

Write-Host ''
Write-Host 'Done. Open http://127.0.0.1:8765 (menu Autopilot) on this PC, click "Sign in to Momentum" and sign in there with your code'
Write-Host '(tick "remember this device" if Momentum offers it). Then choose the text, the email and the task type, and turn Autopilot on.'
Write-Host 'It starts again by itself after a restart, even before anyone signs in to Windows.'
