# Keeps the chat helper alive: starts it, and starts it again whenever it ends. One copy only. Runs hidden.
param([string]$Phase0 = (Split-Path (Split-Path $PSScriptRoot)), [string]$Program = '')
. (Join-Path $PSScriptRoot 'common.ps1')
$Phase0 = Get-Folder $Phase0
$Loc = Get-Places $Phase0
$made = $false
$mutex = New-Object Threading.Mutex($true, (Get-MutexName $Phase0 'keep'), [ref]$made)
if (-not $made) { try { $made = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $made = $true } }
if (-not $made) { exit 0 }
$born = [DateTime]::UtcNow; $quit = Join-Path $Loc.state 'quit'
function Test-Quit { [IO.File]::Exists($quit) -and [IO.File]::GetLastWriteTimeUtc($quit) -gt $born }
Write-Log $Loc.state "keeper started ($PID)"
while (-not (Test-Quit)) {
  $i = New-Object Diagnostics.ProcessStartInfo
  $i.FileName = Get-Shell; $i.UseShellExecute = $false; $i.CreateNoWindow = $true; $i.WorkingDirectory = $PSScriptRoot
  $x = if ($script:Win) { '-ExecutionPolicy Bypass ' } else { '' }
  $i.Arguments = "-NoProfile -NonInteractive ${x}-File `"$(Join-Path $PSScriptRoot 'helper.ps1')`" -Phase0 `"$Phase0`" -KeeperPid $PID" + $(if ($Program) { " -Program `"$Program`"" } else { '' })
  try {
    $c = [Diagnostics.Process]::Start($i)
    while (-not $c.WaitForExit(1000)) { if ((Test-Quit) -and -not $c.WaitForExit(15000)) { Stop-Tree $c } }
    if ($c.ExitCode -ne 9) { Write-Log $Loc.state "helper ended ($($c.ExitCode))" }
  } catch { Write-Log $Loc.state ('could not start the helper: ' + $_.Exception.Message) }
  if (-not (Test-Quit)) { Start-Sleep -Seconds 3 }
}
Write-Log $Loc.state 'keeper stopped'
$mutex.ReleaseMutex()
