# Starts the chat helper, hidden. Called by START.cmd, UPDATE.cmd and "Set up Claude chat.cmd". Safe to run any number of times.
#   -Restart   stops the running copy first, so that new code is used (UPDATE.cmd)
#   -Stop      only stops it (STOP.cmd)
param([string]$Phase0 = (Split-Path (Split-Path $PSScriptRoot)), [string]$Program = '', [switch]$Restart, [switch]$Stop, [switch]$KeepOnly)
. (Join-Path $PSScriptRoot 'common.ps1')
$Phase0 = Get-Folder $Phase0
$Loc = Get-Places $Phase0
foreach ($d in 'chat', 'in', 'out', 'desk', 'state', 'now', 'notes', 'docs') { New-Item -ItemType Directory -Force -Path $Loc[$d] | Out-Null }

function Test-Free([string]$what) {
  $made = $false
  $m = New-Object Threading.Mutex($false, (Get-MutexName $Phase0 $what), [ref]$made)
  try { $got = $false; try { $got = $m.WaitOne(0) } catch [Threading.AbandonedMutexException] { $got = $true }; if ($got) { $m.ReleaseMutex() }; return $got } finally { $m.Dispose() }
}
if ($Restart -or $Stop) {
  [IO.File]::WriteAllText((Join-Path $Loc.state 'quit'), (Get-Date).ToString('o'))
  for ($n = 0; $n -lt 60 -and -not ((Test-Free 'keep') -and (Test-Free 'work')); $n++) { Start-Sleep -Milliseconds 500 }
  Start-Sleep -Milliseconds 50
  if ($Stop) { Write-Host 'The Claude chat helper is stopped.'; exit 0 }
}
if (-not $KeepOnly -and -not (Test-Free 'keep')) { Write-Host 'The Claude chat helper is already running.'; exit 0 }
$keep = Join-Path $PSScriptRoot 'keep.ps1'
$x = if ($script:Win) { '-ExecutionPolicy Bypass ' } else { '' }
$a = "-NoProfile -NonInteractive ${x}-File `"$keep`" -Phase0 `"$Phase0`"" + $(if ($Program) { " -Program `"$Program`"" } else { '' })
if ($script:Win) { Start-Process -FilePath (Get-Shell) -ArgumentList $a -WindowStyle Hidden } else { Start-Process -FilePath (Get-Shell) -ArgumentList $a -RedirectStandardOutput /dev/null -RedirectStandardError (Join-Path $Loc.state 'keep-errors.txt') }
if (-not $KeepOnly) { Write-Host 'The Claude chat helper is running (hidden).' }
exit 0
