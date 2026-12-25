# Clip fetcher v2. Runs on the PC, OUTSIDE CreatorOS. It holds no YouTube or Google credentials and CreatorOS never
# starts it, gives it links, or reads anything from it except health.json (status only).
#
# What it does: works through the owner's own queue file one line at a time, records the real reason for every
# failure, keeps its own yt-dlp up to date through the way it was installed, and backs off when YouTube says no.
# What it never does: cookies, sign-in, browser profiles, proxies, changing address, pretending to be another
# browser, tokens or token plug-ins. A "confirm you're not a bot" answer pauses all requests. When the pause is over,
# one video is asked for in the ordinary way; a refusal starts the pause again. A video refused five times is given up. Pacing exists to limit traffic; it is not a way round a restriction.
#
#   clip-fetcher.ps1 -Action run        keep watching the queue (what the logon task runs)
#   clip-fetcher.ps1 -Action once       one pass, then exit
#   clip-fetcher.ps1 -Action maintain   check and update yt-dlp now
#   clip-fetcher.ps1 -Action classify -LogFile x.txt    say what an error text means
param(
  [ValidateSet('run', 'once', 'maintain', 'classify', 'health')] [string]$Action = 'run',
  [string]$Hq = '', [string]$StateDir = '', [string]$HealthCopy = '', [string]$YtDlp = '', [string]$LogFile = '',
  [string]$ReleaseSource = 'https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest', [string]$ConfigFile = '', [string]$AddFile = '', [string]$RequestDir = ''
)
$ErrorActionPreference = 'Continue'
if (-not $StateDir) { $StateDir = Join-Path $PSScriptRoot 'state' }
if (-not $ConfigFile) { $ConfigFile = Join-Path $PSScriptRoot 'config.json' }
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null

# -- settings (config.json overrides) ---------------------------------------------------------------------------
$Cfg = @{
  spacing_seconds = 90; daily_limit = 20; max_attempts = 3; backoff_minutes = 10; poll_seconds = 60
  bot_cooldown_hours = 24; rate_cooldown_hours = 6; breaker_after = 3; max_refusals = 5; breaker_hours = 72; maintain_hours = 24; min_free_gb = 5
}
function ConvertTo-Table($o) {
  if ($null -eq $o) { return $null }
  if ($o -is [System.Management.Automation.PSCustomObject]) {
    $h = @{}; foreach ($p in $o.PSObject.Properties) { $h[$p.Name] = ConvertTo-Table $p.Value }; return $h
  }
  if ($o -is [datetime]) { return $o.ToUniversalTime().ToString('s') + 'Z' }
  if ($o -is [System.Collections.IList] -and $o -isnot [string]) { return , @($o | ForEach-Object { ConvertTo-Table $_ }) }
  return $o
}
if (Test-Path $ConfigFile) {
  $c = ConvertTo-Table (Get-Content $ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json)
  foreach ($k in @($c.Keys)) { if ($Cfg.ContainsKey($k)) { $Cfg[$k] = [double]$c[$k] } }
  if (-not $Hq -and $c.ContainsKey('hq')) { $Hq = $c['hq'] }
  if (-not $HealthCopy -and $c.ContainsKey('health_copy')) { $HealthCopy = $c['health_copy'] }
}

function Now-Utc { return [datetime]::UtcNow }
function Iso([datetime]$t) { return $t.ToString('s') + 'Z' }
function From-Iso($s) {
  if (-not $s) { return [datetime]::MinValue }
  return [datetime]::Parse($s, [Globalization.CultureInfo]::InvariantCulture,
    [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal)
}
function Write-Safe([string]$path, [string]$text) {      # never leaves a half-written file behind
  $tmp = "$path.tmp"
  [IO.File]::WriteAllText($tmp, $text, (New-Object Text.UTF8Encoding($false)))
  Move-Item -Force -Path $tmp -Destination $path
}
function Add-Record([string]$name, $obj) {               # append-only records, one JSON object a line
  $line = (@{ at = (Iso (Now-Utc)) } + $obj) | ConvertTo-Json -Compress -Depth 6
  [IO.File]::AppendAllText((Join-Path $StateDir $name), $line + "`n", (New-Object Text.UTF8Encoding($false)))
}
$StateFile = Join-Path $StateDir 'state.json'
function Load-State {
  if (Test-Path $StateFile) { try { return ConvertTo-Table (Get-Content $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json) } catch { } }
  return @{ items = @{}; strikes = 0; cooldown_until = $null; cooldown_reason = ''; breaker = 'closed'; day = ''; day_count = 0
            tool = @{}; last_maintain = $null; last_request = $null; seeded = $false; exe_override = '' }
}
function Save-State { Write-Safe $StateFile ($script:S | ConvertTo-Json -Depth 8) }

# -- error classification ------------------------------------------------------------------------------------------
# Specific, final answers first; "HTTP 403" only when nothing more precise was said. `signals` lists other facts in
# the output (for example a missing-token warning next to a bot check) without claiming they are the cause.
$Rules = @(
  @('private_video',        'Private video'),
  @('deleted_video',        'has been removed|account associated with this video has been terminated|video (has been )?deleted|HTTP Error 404|HTTP Error 410'),
  @('age_restricted',       'Sign in to confirm your age|age-restricted'),
  @('region_restricted',    'not made this video available in your country|not available in your country|geo.?restrict'),
  @('bot_verification',     'confirm you.{1,8}re not a bot'),
  @('rate_limited',         'HTTP Error 429|Too Many Requests|rate-limited by YouTube'),
  @('disk_full',            'No space left on device|not enough space on the disk|Errno 28'),
  @('http_403',             'HTTP Error 403'),
  @('js_runtime',           'No supported JavaScript runtime|n challenge solving failed|Signature solving failed'),
  @('unsupported_extractor', 'Unsupported URL|No suitable extractor'),
  @('network',              'getaddrinfo failed|Name or service not known|Temporary failure in name resolution|timed out|Connection (reset|refused|aborted)|Network is unreachable|Unable to connect|Tunnel connection failed|CERTIFICATE_VERIFY|RemoteDisconnected'),
  @('corrupt_download',     'Did not get any data blocks|content too short|Postprocessing.*(Invalid data|Conversion failed)|moov atom not found|verification failed'),
  @('unavailable',          'Video unavailable|This video is not available|is no longer available|This live event')
)
$TokenHint = 'PO Token.{0,80}(not provided|missing|required)|require.{0,20}PO Token'
function Get-ErrorClass([string]$text, [string]$version = '', [string]$latest = '') {
  $errs = (($text -split "`r?`n") | Where-Object { $_ -match 'ERROR' }) -join "`n"
  if (-not $errs) { $errs = $text }
  $signals = @(); $class = 'unknown'
  if ($text -match $TokenHint) { $signals += 'missing_po_token_warning' }
  if ($text -match 'No supported JavaScript runtime|JS runtimes: none') { $signals += 'no_js_runtime' }
  $old = ($version -and $latest -and (Compare-Version $version $latest) -lt 0) -or ($text -match 'older than \d+ days')
  if ($old) { $signals += 'outdated_yt_dlp' }
  foreach ($r in $Rules) { if ($errs -match $r[1]) { $class = $r[0]; break } }
  # A missing token shows up as refused or missing formats, with yt-dlp saying so. A bot check is a different answer,
  # given before any format exists, so it is never relabelled as a token problem.
  if (($signals -contains 'missing_po_token_warning') -and ($class -eq 'http_403' -or $errs -match 'Requested format is not available|No video formats')) { $class = 'po_token_missing' }
  elseif ($class -eq 'unknown' -and ($signals -contains 'no_js_runtime') -and $errs -match 'format') { $class = 'js_runtime' }
  elseif ($class -eq 'unknown' -and $old -and $errs -match 'Unable to extract|Requested format|please report') { $class = 'outdated_yt_dlp' }
  $line = ($errs -split "`n" | Select-Object -Last 1).Trim()
  if ($line.Length -gt 600) { $line = $line.Substring(0, 600) }
  return @{ class = $class; signals = $signals; error = $line }
}
$Final = @('private_video', 'deleted_video', 'age_restricted', 'region_restricted', 'unavailable', 'unsupported_extractor', 'po_token_missing')

function Compare-Version([string]$a, [string]$b) {
  $x = @($a -split '[^0-9]+' | Where-Object { $_ } | ForEach-Object { [int64]$_ }); $y = @($b -split '[^0-9]+' | Where-Object { $_ } | ForEach-Object { [int64]$_ })
  for ($i = 0; $i -lt [Math]::Max($x.Count, $y.Count); $i++) {
    $p = 0; $q = 0; if ($i -lt $x.Count) { $p = $x[$i] }; if ($i -lt $y.Count) { $q = $y[$i] }
    if ($p -lt $q) { return -1 }; if ($p -gt $q) { return 1 }
  }
  return 0
}

# -- the yt-dlp this fetcher really runs ------------------------------------------------------------------------------
function Get-Exe {
  if ($YtDlp) { return $YtDlp }
  if ($script:S.exe_override -and (Test-Path $script:S.exe_override)) { return $script:S.exe_override }
  $c = Get-Command yt-dlp -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($c) { return $c.Source }
  return ''
}
function Invoke-Tool([string]$exe, [string[]]$arguments) {
  $o = & $exe @arguments 2>&1 | ForEach-Object { $_.ToString() }
  return @{ code = $LASTEXITCODE; text = ($o -join "`n") }
}
function Get-ToolInfo {
  $exe = Get-Exe
  if (-not $exe) { return @{ exe = ''; version = ''; problem = 'yt-dlp is not installed' } }
  $v = (Invoke-Tool $exe @('--ignore-config', '--version')).text.Trim()
  $d = (Invoke-Tool $exe @('--ignore-config', '-v')).text
  $variant = ''; if ($d -match 'yt-dlp version [^\r\n]*\(([a-z_0-9]+)\)') { $variant = $Matches[1] }
  $js = ''; if ($d -match 'JS runtimes: ([^\r\n]+)') { $js = $Matches[1].Trim() }
  $plug = ''; if ($d -match 'Plugin directories: ([^\r\n]+)') { $plug = $Matches[1].Trim() }
  $real = $exe; try { $t = (Get-Item $exe).Target; if ($t) { $real = @($t)[0] } } catch { }
  $method = 'unknown'
  if ("$exe|$real" -match 'WinGet') { $method = 'winget' } elseif ($variant -eq 'pip') { $method = 'pip' } elseif ($variant -match 'exe|zip') { $method = 'self' }
  $all = @(Get-Command yt-dlp -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object { $_.Source } | Select-Object -Unique)
  return @{ exe = $exe; real_path = $real; version = $v; variant = $variant; method = $method; js_runtimes = $js; plugins = $plug
            js_ok = [bool]($js -and $js -ne 'none'); installations = $all; checked_at = (Iso (Now-Utc)) }
}
function Get-Latest {
  try {
    if ($ReleaseSource -notmatch '^https?://') { $j = Get-Content $ReleaseSource -Raw | ConvertFrom-Json }
    else {
      [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072
      $j = Invoke-RestMethod -Uri $ReleaseSource -TimeoutSec 30 -Headers @{ 'User-Agent' = 'clip-fetcher' }
    }
    return [string]$j.tag_name
  } catch { return '' }
}
function Test-Tool([string]$exe) {          # does this copy start, report a version and still know YouTube? (no request made)
  try {
    $v = Invoke-Tool $exe @('--ignore-config', '--version'); if ($v.code -ne 0 -or $v.text -notmatch '^\d{4}\.\d') { return $false }
    $x = Invoke-Tool $exe @('--ignore-config', '--list-extractors'); return ($x.code -eq 0 -and $x.text -match '(?m)^youtube\s*$')
  } catch { return $false }
}
function Invoke-Maintenance {
  $info = Get-ToolInfo; $latest = Get-Latest
  $r = @{ exe = $info.exe; method = $info.method; before = $info.version; latest = $latest; after = $info.version; result = '' }
  if (-not $info.exe) { $r.result = 'not_installed' }
  elseif (-not $latest) { $r.result = 'release_check_failed' }
  elseif ((Compare-Version $info.version $latest) -ge 0) { $r.result = 'up_to_date' }
  elseif ($info.method -eq 'unknown') { $r.result = 'update_available_unknown_install' }
  else {
    # a single-file copy can be kept and put back; a pip install is put back by its exact version
    $keep = ''
    if ($info.method -ne 'pip') { $keep = Join-Path $StateDir ('yt-dlp-' + $info.version + [IO.Path]::GetExtension($info.real_path)); Copy-Item -Force $info.exe $keep }
    if ($info.method -eq 'winget') { $u = Invoke-Tool 'winget' @('upgrade', '--id', 'yt-dlp.yt-dlp', '-e', '--silent', '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements') }
    elseif ($info.method -eq 'pip') { $py = Get-PipPython $info.exe; $u = Invoke-Tool $py @('-m', 'pip', 'install', '--upgrade', '--quiet', 'yt-dlp') }
    else { $u = Invoke-Tool $info.exe @('--ignore-config', '-U') }
    $new = Get-ToolInfo
    $r.after = $new.version
    if (-not (Test-Tool $new.exe)) {
      if ($info.method -eq 'pip') { $null = Invoke-Tool (Get-PipPython $info.exe) @('-m', 'pip', 'install', '--quiet', '--force-reinstall', '--no-deps', "yt-dlp==$($info.version)") }
      else { $script:S.exe_override = $keep }
      $back = Get-ToolInfo; $r.after = $back.version
      if (Test-Tool $back.exe) { $r.result = 'rolled_back' } else { $r.result = 'broken' }
      $script:S.skip_version = $latest
    }
    elseif ((Compare-Version $new.version $info.version) -gt 0) { $r.result = 'updated'; $script:S.exe_override = '' }
    else { $r.result = 'not_updated'; $r.detail = ($u.text -split "`n" | Select-Object -Last 2) -join ' ' }   # e.g. winget has not published it yet
  }
  $script:S.tool = Get-ToolInfo; $script:S.tool.latest = $latest; $script:S.tool.last_maintenance = $r.result
  $script:S.last_maintain = Iso (Now-Utc)
  Add-Record 'maintenance.jsonl' $r; Save-State
  return $r
}
function Get-PipPython([string]$exe) {      # the Python that this yt-dlp belongs to
  $dir = Split-Path -Parent $exe
  foreach ($n in 'python.exe', 'python3', 'python') { $p = Join-Path $dir $n; if (Test-Path $p) { return $p }; $p = Join-Path (Split-Path -Parent $dir) $n; if (Test-Path $p) { return $p } }
  return 'python'
}

# -- the queue ---------------------------------------------------------------------------------------------------------
function Get-VideoKey([string]$url) { if ($url -match '(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})') { return $Matches[1] }; return $url }
function Get-Queue {
  $q = Join-Path $Hq 'tvclips/queue.txt'; if (-not (Test-Path $q)) { return @() }
  return @(Get-Content $q | Where-Object { $_.Trim() -ne '' -and -not $_.Trim().StartsWith('#') } | ForEach-Object { $_.Trim() })
}
function Remove-Line([string]$line, [string]$to, [string]$note) {
  $q = Join-Path $Hq 'tvclips/queue.txt'
  if ($to) { [IO.File]::AppendAllText((Join-Path $Hq "tvclips/$to"), $line + $note + "`r`n", (New-Object Text.UTF8Encoding($false))) }
  $keep = @(Get-Content $q | Where-Object { $_.Trim() -ne $line })
  Write-Safe $q (($keep -join "`r`n") + "`r`n")
}
function Move-ToEnd([string]$line) {         # a refused video waits behind the others
  $q = Join-Path $Hq 'tvclips/queue.txt'
  $keep = @(Get-Content $q | Where-Object { $_.Trim() -ne $line -and $_.Trim() -ne '' }) + $line
  Write-Safe $q (($keep -join "`r`n") + "`r`n")
}
function Test-GivenUp($it) {                 # a bot check is about the connection, not the video, so it is not final at once
  if (-not $it) { return $false }
  if ($it.class -eq 'bot_verification') { return ([int]$it.refusals -ge $Cfg.max_refusals) }
  return [bool]$it.final
}
function Import-Added {                      # links left in add.txt, or by the owner's button in CreatorOS, join the queue once
  $files = @((Join-Path $PSScriptRoot 'add.txt')); if ($AddFile) { $files = @($AddFile) }
  $box = Join-Path (Split-Path -Parent $PSScriptRoot) 'clip-requests'; if ($RequestDir) { $box = $RequestDir }
  if (Test-Path $box) { $files += @(Get-ChildItem $box -Filter '*.txt' -File | Sort-Object Name | ForEach-Object { $_.FullName }) }
  foreach ($a in $files) {
    if (-not (Test-Path $a)) { continue }
    $first = (Split-Path -Leaf $a) -like 'first-*'          # a file named first-*.txt goes to the front, even if its links already wait
    $new = @(Get-Content $a | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^https?://' -and ($first -or @(Get-Queue) -notcontains $_) })
    Move-Item -Force $a "$a.taken"
    if ($new.Count) {
      $q = Join-Path $Hq 'tvclips/queue.txt'; $old = @(); if (Test-Path $q) { $old = @(Get-Content $q | Where-Object { $_.Trim() -ne '' }) }
      if ($first) { $all = $new + @($old | Where-Object { $new -notcontains $_.Trim() }) } else { $all = $old + $new }
      Write-Safe $q (($all -join "`r`n") + "`r`n")
    }
  }
}
function Import-History {                    # start from what already happened, so old refusals are not repeated
  if ($script:S.seeded) { return }
  $f = Join-Path $Hq 'tvclips/queue-failed.txt'; $l = Join-Path $Hq 'tvclips/fetcher-log.txt'
  $last = $null
  if (Test-Path $l) {
    foreach ($x in (Get-Content $l)) { if ($x -match '^(\S+) FAIL') { try { $last = [datetime]::Parse($Matches[1]).ToUniversalTime() } catch { } } }
  }
  $recent = 0
  if (Test-Path $f) {
    foreach ($x in (Get-Content $f)) {
      if ($x -notmatch '^\s*(https?://\S+)') { continue }
      $k = Get-VideoKey $Matches[1]; $c = Get-ErrorClass $x
      $script:S.items[$k] = @{ url = $Matches[1]; class = $c.class; error = $c.error; attempts = 1; final = ($Final -contains $c.class); from_history = $true }
      if ($c.class -eq 'bot_verification') { $recent++ } elseif ($c.class -notin @('private_video', 'deleted_video', 'unavailable', 'age_restricted')) { $recent = 0 }
    }
  }
  $script:S.seeded = $true
  if ($last -and $recent -gt 0) { $script:S.strikes = $recent; Set-Pause 'bot_verification' $last }
  Save-State
}
function Set-Pause([string]$class, [datetime]$from) {
  if ($class -eq 'rate_limited') { $h = $Cfg.rate_cooldown_hours; $why = 'YouTube said too many requests' }
  elseif ($script:S.strikes -ge $Cfg.breaker_after) { $h = $Cfg.breaker_hours; $script:S.breaker = 'open'; $why = "YouTube refused $($script:S.strikes) times in a row" }
  else { $h = $Cfg.bot_cooldown_hours; $why = 'YouTube asked for proof of not being a bot' }
  $until = $from.AddHours($h)
  if ($until -gt (From-Iso $script:S.cooldown_until)) { $script:S.cooldown_until = Iso $until; $script:S.cooldown_reason = $why }
}

function Write-Health([string]$doing) {
  $n = @{}; $ok = 0
  foreach ($i in $script:S.items.Values) { $c = $i.class; if ($c -eq 'ok') { $ok++ } else { $n[$c] = 1 + [int]$n[$c] } }
  $paused = (From-Iso $script:S.cooldown_until) -gt (Now-Utc)
  $h = @{ schema = 1; at = (Iso (Now-Utc)); doing = $doing; tool = $script:S.tool; queue = @(Get-Queue).Count; downloaded = $ok; failures = $n
          strikes = $script:S.strikes; breaker = $script:S.breaker; paused = $paused; paused_until = $script:S.cooldown_until
          pause_reason = $script:S.cooldown_reason; requests_today = $script:S.day_count; daily_limit = $Cfg.daily_limit
          last_request = $script:S.last_request }
  $t = $h | ConvertTo-Json -Depth 6
  Write-Safe (Join-Path $StateDir 'health.json') $t
  if ($HealthCopy) { New-Item -ItemType Directory -Force -Path $HealthCopy | Out-Null; Write-Safe (Join-Path $HealthCopy 'health.json') $t }
}

function Test-Download([string]$dir, [string]$key) {
  $f = Get-ChildItem -Path $dir -File -ErrorAction SilentlyContinue | Where-Object { $_.BaseName -eq $key -and $_.Extension -in '.mp4', '.mkv', '.webm' } | Select-Object -First 1
  if (-not $f) { return 'verification failed: no finished file' }
  if ($f.Length -lt 50000) { return 'verification failed: the file is nearly empty' }
  if (Get-Command ffprobe -ErrorAction SilentlyContinue) {
    $p = Invoke-Tool 'ffprobe' @('-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', $f.FullName)
    if ($p.code -ne 0 -or $p.text -notmatch '^\d') { return 'verification failed: the file does not play' }
  }
  return ''
}

function Invoke-Pass {                       # at most one request per call; returns what happened
  Import-Added
  $day = (Now-Utc).ToString('yyyy-MM-dd'); if ($script:S.day -ne $day) { $script:S.day = $day; $script:S.day_count = 0 }
  foreach ($line in (Get-Queue)) {
    $parts = $line.Split('|'); $url = $parts[0].Trim(); $key = Get-VideoKey $url
    $folder = 'tvclips/unsorted'; if ($parts.Count -gt 1 -and $parts[1].Trim()) { $folder = $parts[1].Trim() }
    if ($folder -match '\.\.|^[A-Za-z]:|^[\\/]') { Remove-Line $line 'queue-failed.txt' '  # bad folder'; continue }
    $dest = Join-Path $Hq $folder
    $it = $script:S.items[$key]
    if ((Test-Download $dest $key) -eq '') { Remove-Line $line 'queue-done.txt' '  # already here'; continue }
    if (Test-GivenUp $it) { Remove-Line $line 'queue-failed.txt' "  # $($it.class): not asked again"; Add-Record 'attempts.jsonl' @{ key = $key; class = $it.class; skipped = $true }; continue }
    if ((From-Iso $script:S.cooldown_until) -gt (Now-Utc)) { return 'paused' }
    if ($script:S.day_count -ge $Cfg.daily_limit) { return 'daily_limit' }
    if ($it -and (From-Iso $it.next_at) -gt (Now-Utc)) { continue }
    try { $free = (New-Object IO.DriveInfo([IO.Path]::GetPathRoot((Resolve-Path $Hq).Path))).AvailableFreeSpace / 1GB; if ($free -lt $Cfg.min_free_gb) { $script:S.cooldown_reason = 'disk nearly full'; return 'disk_full' } } catch { }
    $exe = Get-Exe; if (-not $exe) { return 'not_installed' }
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $script:S.day_count++; $script:S.last_request = Iso (Now-Utc); Save-State; Write-Health "fetching $key"
    # --ignore-config, no plug-ins, no cookies and a direct connection: a setting elsewhere cannot add a workaround
    $o = Invoke-Tool $exe @('--ignore-config', '--no-plugin-dirs', '--no-cookies', '--no-cookies-from-browser', '--proxy=', '--retries', '2', '--extractor-retries', '0',
      '-f', 'bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/b', '--merge-output-format', 'mp4', '-o', (Join-Path $dest '%(id)s.%(ext)s'), '--no-playlist', '--restrict-filenames', $url)
    $text = $o.text
    if ($o.code -eq 0) { $bad = Test-Download $dest $key; if ($bad) { $text += "`nERROR: $bad"; $o.code = 1 } }
    if (-not $it) { $it = @{ url = $url; attempts = 0 } }
    if ($o.code -eq 0 -or $text -notmatch 'confirm you.{1,8}re not a bot') { $it.attempts = 1 + [int]$it.attempts }
    if ($o.code -eq 0) {
      $it.class = 'ok'; $it.final = $true; $it.error = ''; $script:S.strikes = 0; $script:S.breaker = 'closed'; $script:S.cooldown_until = $null; $script:S.cooldown_reason = ''
      Remove-Line $line 'queue-done.txt' ''
    } else {
      $c = Get-ErrorClass $text $script:S.tool.version $script:S.tool.latest
      $it.class = $c.class; $it.error = $c.error; $it.signals = $c.signals
      $it.final = ($Final -contains $c.class) -or ($it.attempts -ge $Cfg.max_attempts)
      if ($c.class -eq 'bot_verification') {
        $it.refusals = 1 + [int]$it.refusals; $it.final = Test-GivenUp $it
        $script:S.strikes++; Set-Pause $c.class (Now-Utc)
      }
      elseif ($c.class -eq 'rate_limited') { Set-Pause $c.class (Now-Utc) }
      if ($it.final) { Remove-Line $line 'queue-failed.txt' "  # $($c.class): $($c.error)" }
      elseif ($c.class -eq 'bot_verification') { $it.next_at = $null; Move-ToEnd $line }
      else { $it.next_at = Iso ((Now-Utc).AddMinutes($Cfg.backoff_minutes * [Math]::Pow(2, $it.attempts - 1))) }
      if ($c.class -in @('outdated_yt_dlp', 'js_runtime')) { $script:S.last_maintain = $null }     # look at the tool before the next try
    }
    $script:S.items[$key] = $it
    Add-Record 'attempts.jsonl' @{ key = $key; class = $it.class; signals = $it.signals; error = $it.error; attempt = $it.attempts; version = $script:S.tool.version }
    Save-State
    return "asked:$($it.class)"
  }
  return 'idle'
}

# -- main ----------------------------------------------------------------------------------------------------------------
$script:S = Load-State
if ($Action -eq 'classify') { Get-ErrorClass (Get-Content $LogFile -Raw -Encoding UTF8) | ConvertTo-Json -Compress; exit 0 }
if ($Action -eq 'maintain') { $r = Invoke-Maintenance; if ($Hq) { Write-Health 'maintained' }; $r | ConvertTo-Json -Compress; exit 0 }
if (-not $Hq -or -not (Test-Path (Join-Path $Hq 'tvclips'))) { Write-Host 'The HQ folder was not found; set hq in config.json.'; exit 1 }
$mutex = New-Object Threading.Mutex($false, 'Local\ClipFetcherV2')     # never two at once
try { $mine = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $mine = $true }
if (-not $mine) { Write-Host 'The clip fetcher is already running.'; exit 0 }
try {
  Import-History
  if ($Action -eq 'health') { $script:S.tool = Get-ToolInfo; Save-State; Write-Health 'checked'; exit 0 }
  Write-Host 'Clip fetcher v2 is running. It looks after itself; you can minimise this window.'
  while ($true) {
    if ((Now-Utc) -gt (From-Iso $script:S.last_maintain).AddHours($Cfg.maintain_hours)) { $m = Invoke-Maintenance; Write-Host "$(Get-Date -Format s) yt-dlp $($m.after): $($m.result)" }
    $r = Invoke-Pass
    Write-Health $r; Save-State
    if ($r -like 'asked:*') { Write-Host "$(Get-Date -Format s) $r" }
    if ($Action -eq 'once') { Write-Output $r; break }
    if ($r -like 'asked:*') { Start-Sleep -Seconds $Cfg.spacing_seconds } else { Start-Sleep -Seconds $Cfg.poll_seconds }
  }
} finally { $mutex.ReleaseMutex() }
