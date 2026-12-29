# The chat helper: the only bridge between CreatorOS (in Docker) and Claude Code (on Windows, with Hamdan's own plan sign-in).
# CreatorOS leaves a message as a file in claude-chat/in; this passes it to Claude Code and writes the answer to claude-chat/out.
# It opens no network port, runs nothing but the official program with the limits below, and holds no key, password or token.
param([string]$Phase0 = (Split-Path (Split-Path $PSScriptRoot)), [int]$KeeperPid = 0, [string]$Program = '', [int]$Quiet = 300, [int]$Longest = 1200, [int]$Rest = 400)
. (Join-Path $PSScriptRoot 'common.ps1')
$Phase0 = Get-Folder $Phase0
$Loc = Get-Places $Phase0
$made = $false
$mutex = New-Object Threading.Mutex($true, (Get-MutexName $Phase0 'work'), [ref]$made)
if (-not $made) { try { $made = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $made = $true } }
if (-not $made) { exit 9 }                                                 # one copy only
$born = [DateTime]::UtcNow
$IdShape = '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
$script:claude = @{ state = 'checking' }; $script:checked = [DateTime]::MinValue; $script:exe = $null; $script:busy = ''; $script:beat = 0; $script:told = [DateTime]::MinValue
$script:limits = $null; $script:shut = $null; $script:locks = $false

# -- what Claude may read ------------------------------------------------------------------------------------------------
# Named folders only. A new folder in phase0 stays closed until it is added here. Never: creatoros-local (keys, the clip downloader,
# database copies), macbook-link, clip-store (its .env), _old, _to_delete, this helper's own files, and anything outside phase0.
$Open = '^(episodes|research|identities|0 START HERE|channel-setup|winning-template|pipeline-26dec|check-out|(benny|marlo|kenji|quinn|finale|ep|who|repair)[a-z0-9-]*)$'
# One list of names that are never read, used by both locks: as rules for Claude Code (its search too) and as patterns for guard.ps1.
$Names = '.env', '.env.*', '*.env', '*.env.*', '*secret*', '*token*', '*credential*', '*password*', '*passwd*', '*apikey*', '*api?key*', '*.key', '*.pem', '*.pfx', '*.p12', '*.ppk', '*.kdbx', '*.sql', '*.dump',
  'id_rsa*', 'id_dsa*', 'id_ecdsa*', 'id_ed25519*'
$Folders = '.git', '.ssh', '.aws', '.docker', '.claude', '.gnupg'
$Secret = '(?i)^(' + ((@($Names | ForEach-Object { [regex]::Escape($_).Replace('\*', '.*').Replace('\?', '.') }) + @($Folders | ForEach-Object { [regex]::Escape($_) })) -join '|') + ')$'
function Any-Case([string]$s) { -join ($s.ToCharArray() | ForEach-Object { if ([char]::IsLetter($_)) { '[' + [char]::ToUpperInvariant($_) + $_ + ']' } else { $_ } }) }
$SecretGlobs = @($Names | ForEach-Object { Any-Case $_ }) + @($Folders | ForEach-Object { (Any-Case $_) + '/**' })

function Get-Roots {
  $r = @($Loc.desk)
  foreach ($d in (Get-ChildItem -LiteralPath $Loc.phase0 -Directory -Force | Sort-Object Name)) {
    if ($d.Name -cmatch $Open -and -not ($d.Attributes -band [IO.FileAttributes]::ReparsePoint)) { $r += $d.FullName }
  }
  $t = Join-Path $Loc.phase0 'clip-store/transcripts'
  if (Test-Path -LiteralPath $t) { $r += [IO.Path]::GetFullPath($t) }
  return $r
}

function To-Rule([string]$path) { if ($script:Win) { '//' + $path.Substring(0, 1).ToLowerInvariant() + $path.Substring(2).Replace('\', '/') } else { '/' + $path } }

function Write-Limits {
  [string[]]$roots = @(Get-Roots)          # plain arrays: Windows PowerShell writes other lists into JSON in another shape
  $rf = Join-Path $Loc.state 'roots.json'
  Write-Whole $rf (@{ desk = $Loc.desk; roots = $roots; secret = $Secret } | ConvertTo-Json -Depth 4)
  $deny = @('Bash', 'PowerShell', 'Edit', 'Write', 'NotebookEdit', 'WebFetch', 'WebSearch', 'Agent', 'Skill', 'Monitor', 'Artifact', 'mcp__*')
  $deny += $SecretGlobs | ForEach-Object { "Read(//**/$_)" }
  $deny += @((Join-Path $Loc.phase0 'creatoros-local'), (Join-Path $Loc.phase0 'macbook-link'), (Join-Path $Loc.phase0 'clip-store/.env'), $Loc.in, $Loc.out, $Loc.state, (Get-ConfigDir)) |
    ForEach-Object { 'Read(' + (To-Rule ([IO.Path]::GetFullPath($_))) + '/**)' }
  [string[]]$deny = $deny
  $guard = @{ type = 'command'; command = (Get-Shell); timeout = 30; onFailure = 'block'
              args = [string[]]@('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot 'guard.ps1'), '-Roots', $rf) }
  if (-not $script:Win) { $guard.args = [string[]]@('-NoProfile', '-NonInteractive', '-File', (Join-Path $PSScriptRoot 'guard.ps1'), '-Roots', $rf) }
  $s = @{
    permissions = @{ defaultMode = 'dontAsk'; allow = @(); deny = $deny; additionalDirectories = [string[]]@($roots | Select-Object -Skip 1); disableBypassPermissionsMode = 'disable' }
    hooks = @{ PreToolUse = @(@{ matcher = '*'; hooks = @($guard) }) }
    forceLoginMethod = 'claudeai'; autoMemoryEnabled = $false; enableArtifact = $false; cleanupPeriodDays = 90
  }
  Write-Whole (Join-Path $Loc.state 'settings.json') ($s | ConvertTo-Json -Depth 8)
}

function Test-Locks {
  # Before the first message on this PC: were the limits written the way Claude Code reads them, and does the second lock say no and yes
  # when it should? If not, the chat stays shut.
  try {
    Write-Limits
    $j = Read-Json (Join-Path $Loc.state 'settings.json'); $g = $j.hooks.PreToolUse[0].hooks[0]
    if ($j.permissions.defaultMode -ne 'dontAsk' -or $j.permissions.deny -notcontains 'Bash' -or $j.permissions.additionalDirectories -isnot [array] -or $g.onFailure -ne 'block' -or $g.args -isnot [array]) { Write-Log $Loc.state 'lock check: the settings look wrong'; return $false }
    foreach ($x in @(@{ f = (Join-Path $Loc.now 'plan.json'); want = 0 }, @{ f = (Join-Path $Loc.phase0 'creatoros-local/.env'); want = 2 }, @{ f = (Join-Path $Loc.desk '.env'); want = 2 }, @{ f = (Join-Path $Loc.desk '../../macbook-link/x'); want = 2 })) {
      $i = New-ClaudeStart $g.command (($g.args | ForEach-Object { Quote $_ }) -join ' ') $Loc.desk
      $p = [Diagnostics.Process]::Start($i)
      $b = $script:Utf8.GetBytes((@{ tool_name = 'Read'; tool_input = @{ file_path = $x.f } } | ConvertTo-Json))
      $p.StandardInput.BaseStream.Write($b, 0, $b.Length); $p.StandardInput.BaseStream.Close()
      $e = $p.StandardError.ReadToEndAsync(); $o = $p.StandardOutput.ReadToEndAsync()
      if (-not $p.WaitForExit(30000)) { Stop-Tree $p; Write-Log $Loc.state 'lock check: no answer'; return $false }
      if ($p.ExitCode -ne $x.want) { Write-Log $Loc.state ("lock check: answer $($p.ExitCode) instead of $($x.want): " + $e.Result); return $false }
    }
    Write-Log $Loc.state 'lock check: both locks are right'
    return $true
  } catch { Write-Log $Loc.state ('lock check failed: ' + $_.Exception.Message); return $false }
}

# -- telling CreatorOS ---------------------------------------------------------------------------------------------------

function Say([switch]$Now) {
  if (-not $Now -and ([DateTime]::UtcNow - $script:told).TotalSeconds -lt 4) { return }
  $script:told = [DateTime]::UtcNow; $script:beat++
  try {
    Write-Whole (Join-Path $Loc.out 'helper.json') (@{ at = [DateTime]::UtcNow.ToString('o'); beat = "$PID-$($script:beat)"; pid = $PID; since = $born.ToString('o'); busy = $script:busy
      claude = $script:claude; limits = $script:limits; shut_until = $(if ($script:shut) { $script:shut.ToString('o') } else { $null }) } | ConvertTo-Json -Depth 6)
  } catch { Write-Log $Loc.state ('could not report: ' + $_.Exception.Message) }
}

function Check-Claude([switch]$Force) {
  $every = if ($script:claude.state -eq 'ok') { 900 } else { 45 }
  $ask = Join-Path $Loc.state 'recheck'
  if ([IO.File]::Exists($ask)) { try { [IO.File]::Delete($ask) } catch { }; $Force = $true }
  if (-not $Force -and ([DateTime]::UtcNow - $script:checked).TotalSeconds -lt $every) { return }
  $script:exe = if ($Program) { $Program } else { Find-Claude }
  $was = $script:claude.state
  try { $script:claude = Get-ClaudeState $script:exe ([bool]$Program) $Loc.desk } catch { $script:claude = @{ state = 'broken' }; Write-Log $Loc.state ('check failed: ' + $_.Exception.Message) }
  if ($script:claude.state -eq 'ok' -and -not $script:locks) { $script:locks = Test-Locks; if (-not $script:locks) { $script:claude.state = 'unsafe' } }
  $script:checked = [DateTime]::UtcNow
  if ($was -ne $script:claude.state) { Write-Log $Loc.state ('Claude Code: ' + $script:claude.state); Say -Now }
}

function End-Message([string]$id, [string]$state, [string]$code = '', $more = @{}) {
  $b = @{ id = $id; state = $state; code = $code; at = [DateTime]::UtcNow.ToString('o') }
  foreach ($k in $more.Keys) { $b[$k] = $more[$k] }
  Write-Whole (Join-Path $Loc.out "$id.end.json") ($b | ConvertTo-Json -Depth 4)
  Write-Log $Loc.state "message $id $state $code"
}

# -- one message ---------------------------------------------------------------------------------------------------------

function Quote([string]$s) { '"' + $s.TrimEnd('\') + '"' }

function Run-Message($m) {
  $id = $m.id; $script:busy = $id
  Write-Whole (Join-Path $Loc.out "$id.taken") "$PID"
  Say -Now
  if ($script:claude.state -ne 'ok') { Check-Claude -Force }
  if ($script:claude.state -ne 'ok') { End-Message $id 'failed' $script:claude.state; return }
  if ($script:shut -and [DateTime]::UtcNow -lt $script:shut) { End-Message $id 'failed' 'paid_use' @{ resets = $script:shut.ToString('o') }; return }
  Write-Limits
  $a = @('-p', '--restricted', '--tools', 'Read,Glob,Grep', '--permission-mode', 'dontAsk', '--permission-prompts', 'none',
         '--settings', (Quote (Join-Path $Loc.state 'settings.json')), '--strict-mcp-config', '--disable-slash-commands', '--no-chrome', '--max-turns', '60',
         '--append-system-prompt-file', (Quote (Join-Path $PSScriptRoot 'INSTRUCTIONS.md')), '--output-format', 'stream-json', '--verbose', '--include-partial-messages')
  $a += if ($m.resume) { '--resume', $m.session } else { '--session-id', $m.session }
  $code = ''; $state = 'done'; $more = @{}
  $p = [Diagnostics.Process]::Start((New-ClaudeStart $script:exe ($a -join ' ') $Loc.desk))
  Write-Whole (Join-Path $Loc.state 'running.json') (@{ id = $id; pid = $p.Id; started = $p.StartTime.ToUniversalTime().ToString('o') } | ConvertTo-Json)
  $out = New-Object IO.FileStream((Join-Path $Loc.out "$id.jsonl"), [IO.FileMode]::Create, [IO.FileAccess]::Write, [IO.FileShare]::ReadWrite)
  try {
    $e = $p.StandardError.ReadToEndAsync()
    try { $b = $script:Utf8.GetBytes([string]$m.text); $p.StandardInput.BaseStream.Write($b, 0, $b.Length); $p.StandardInput.BaseStream.Close() } catch { }
    $start = [DateTime]::UtcNow; $last = $start; $look = $start
    $next = $p.StandardOutput.ReadLineAsync()
    while ($true) {
      if ($next.Wait(150)) {
        $line = $next.Result
        if ($null -eq $line) { break }
        $last = [DateTime]::UtcNow
        if ($line -match '"type":\s*"rate_limit_event"') {
          try {
            $r = ($line | ConvertFrom-Json).rate_limit_info
            $script:limits = @{ at = [DateTime]::UtcNow.ToString('o'); status = $r.status; kind = $r.rateLimitType; resets = $r.resetsAt; five_hour = $r.unifiedWindows.five_hour.utilization; seven_day = $r.unifiedWindows.seven_day.utilization }
            if ($r.isUsingOverage) {                                       # the plan is used up and it would go on for extra money: stop
              if ($r.resetsAt) { $script:shut = [DateTimeOffset]::FromUnixTimeSeconds([long]$r.resetsAt).UtcDateTime } else { $script:shut = [DateTime]::UtcNow.AddHours(1) }
              $state = 'failed'; $code = 'paid_use'; $more.resets = $script:shut.ToString('o'); Write-Whole (Join-Path $Loc.state 'shut.json') (@{ until = $more.resets } | ConvertTo-Json); Stop-Tree $p; break
            }
          } catch { }
        }
        # what a file said stays out of the hand-over: CreatorOS only needs what Claude says
        if (-not ($line -match '"type":\s*"user"' -and $line -match '"tool_result"')) { $b = $script:Utf8.GetBytes($line + "`n"); $out.Write($b, 0, $b.Length); $out.Flush() }
        $next = $p.StandardOutput.ReadLineAsync()
      }
      $t = [DateTime]::UtcNow
      if (($t - $look).TotalMilliseconds -gt 300) {
        $look = $t; Say
        if ([IO.File]::Exists((Join-Path $Loc.in "$id.stop"))) { $state = 'stopped'; Stop-Tree $p; break }
        if (($t - $last).TotalSeconds -gt $Quiet -or ($t - $start).TotalSeconds -gt $Longest) { $state = 'failed'; $code = 'too_long'; Stop-Tree $p; break }
        if (Test-Quit) { $state = 'failed'; $code = 'restarted'; Stop-Tree $p; break }
      }
    }
    if ($state -eq 'done') { if (-not $p.WaitForExit(20000)) { Stop-Tree $p }; $more.exit = $p.ExitCode }
    if ($e.Wait(3000)) { $x = [string]$e.Result; $more.err = $x.Substring([Math]::Max(0, $x.Length - 600)) }
  } finally {
    $out.Close()
    if (-not $p.HasExited) { Stop-Tree $p }
    try { [IO.File]::Delete((Join-Path $Loc.state 'running.json')) } catch { }
  }
  End-Message $id $state $code $more
  $script:busy = ''
  if ($state -eq 'done' -and $more.exit -ne 0) { $script:checked = [DateTime]::MinValue }        # it may have been signed out: look again
}

function Test-Quit { $q = Join-Path $Loc.state 'quit'; [IO.File]::Exists($q) -and [IO.File]::GetLastWriteTimeUtc($q) -gt $born }

function Take-Messages {
  foreach ($f in (Get-ChildItem -LiteralPath $Loc.in -Filter '*.json' -File | Sort-Object LastWriteTimeUtc)) {
    $id = $f.BaseName
    if ($id -cnotmatch $IdShape -or $f.Length -gt 400KB) { continue }
    if ([IO.File]::Exists((Join-Path $Loc.out "$id.end.json"))) { continue }
    $m = Read-Json $f.FullName
    if ($null -eq $m) { continue }                                         # half written: next round
    if ($m.id -cne $id -or [string]$m.session -cnotmatch $IdShape -or -not ([string]$m.text).Trim() -or $m.resume -isnot [bool]) { End-Message $id 'failed' 'unreadable'; continue }
    if ([IO.File]::Exists((Join-Path $Loc.out "$id.taken"))) { End-Message $id 'failed' 'restarted'; continue }     # an earlier copy of the helper died on this one
    if ([IO.File]::Exists((Join-Path $Loc.in "$id.stop"))) { End-Message $id 'stopped'; continue }
    if (([DateTime]::UtcNow - $f.LastWriteTimeUtc).TotalMinutes -gt 30) { End-Message $id 'failed' 'too_old'; continue }
    try { Run-Message $m } catch { Write-Log $Loc.state ("message $id broke: " + $_.Exception.Message); End-Message $id 'failed' 'broken' }
    $script:busy = ''; Say -Now
  }
}

function Clear-Old {
  # only this helper's own hand-over files, two weeks after the answer was read into CreatorOS
  foreach ($f in (Get-ChildItem -LiteralPath $Loc.out -File)) {
    if ($f.Name -cmatch '^[0-9a-f-]{36}\.(jsonl|taken|end\.json)$' -and $f.LastWriteTimeUtc -lt [DateTime]::UtcNow.AddDays(-14)) { try { [IO.File]::Delete($f.FullName) } catch { } }
  }
}

# -- the life of the helper ----------------------------------------------------------------------------------------------
foreach ($d in 'in', 'out', 'desk', 'state', 'now', 'notes', 'docs') { New-Item -ItemType Directory -Force -Path $Loc[$d] | Out-Null }
New-Item -ItemType Directory -Force -Path (Get-ConfigDir) | Out-Null
Write-Log $Loc.state "helper started ($PID)"
$left = Read-Json (Join-Path $Loc.state 'running.json')                      # an answer that was under way when the last copy died
if ($left -and $left.pid) {
  $o = Get-Process -Id $left.pid -ErrorAction SilentlyContinue
  if ($o -and [Math]::Abs(($o.StartTime.ToUniversalTime() - ([DateTime]$left.started).ToUniversalTime()).TotalSeconds) -lt 2) { Stop-Tree $o }
  try { [IO.File]::Delete((Join-Path $Loc.state 'running.json')) } catch { }
}
$kept = Read-Json (Join-Path $Loc.state 'shut.json')                       # "stop before it costs money" outlives a restart
if ($kept -and $kept.until) { try { $script:shut = ([DateTime]$kept.until).ToUniversalTime() } catch { } }
Say -Now
$cleaned = [DateTime]::MinValue
while ($true) {
  try {
    if (Test-Quit) { Write-Log $Loc.state 'helper told to stop'; break }
    if ($KeeperPid -and -not (Get-Process -Id $KeeperPid -ErrorAction SilentlyContinue)) {      # nobody would restart this copy: bring the keeper back first
      Write-Log $Loc.state 'the keeper was gone; starting it again'
      & (Join-Path $PSScriptRoot 'start.ps1') -Phase0 $Phase0 -Program $Program -KeepOnly
      break
    }
    Check-Claude; Take-Messages; Say
    if (([DateTime]::UtcNow - $cleaned).TotalHours -gt 12) { $cleaned = [DateTime]::UtcNow; Clear-Old }
  } catch { Write-Log $Loc.state ('round failed: ' + $_.Exception.Message); Start-Sleep -Seconds 2 }
  Start-Sleep -Milliseconds $Rest
}
$mutex.ReleaseMutex()
