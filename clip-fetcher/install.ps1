# Puts clip fetcher v2 in charge on this PC: stops the old one, starts this one now and at every sign-in.
# Called by UPDATE.cmd. Needs no administrator rights. Changes nothing in the HQ folder except the queue files.
param([string]$Hq = (Join-Path $env:USERPROFILE 'Ecom\Claude\HQ'))
$ErrorActionPreference = 'Continue'
$me = Join-Path $PSScriptRoot 'clip-fetcher.ps1'
if (-not (Test-Path (Join-Path $Hq 'tvclips'))) { Write-Host "HQ folder not found at $Hq, so the clip fetcher was left as it is."; exit 0 }
$cfg = @{ hq = $Hq; health_copy = (Join-Path (Split-Path -Parent $PSScriptRoot) 'downloader-health') }
if (-not (Test-Path (Join-Path $PSScriptRoot 'config.json'))) { [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'config.json'), ($cfg | ConvertTo-Json), (New-Object Text.UTF8Encoding($false))) }
# only PowerShell windows running a clip-fetcher script: the old one, and an earlier copy of this one
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match '-File' -and $_.CommandLine -match 'clip-fetcher\.ps1' -and $_.ProcessId -ne $PID } |
  ForEach-Object { Write-Host "Stopping the earlier clip fetcher (process $($_.ProcessId))"; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
schtasks /Query /TN ClipFetcher 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { schtasks /Delete /TN ClipFetcher /F 2>$null | Out-Null; if ($LASTEXITCODE -ne 0) { schtasks /Change /TN ClipFetcher /DISABLE 2>$null | Out-Null } }
$run = "-NoProfile -WindowStyle Minimized -ExecutionPolicy Bypass -File `"$me`""
$lnk = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) 'Clip fetcher.lnk'))
$lnk.TargetPath = 'powershell.exe'; $lnk.Arguments = $run; $lnk.WindowStyle = 7; $lnk.WorkingDirectory = $PSScriptRoot; $lnk.Save()
Start-Process powershell.exe -ArgumentList $run -WindowStyle Minimized
Write-Host 'Clip fetcher v2 is running, and starts by itself when you sign in to Windows.'
