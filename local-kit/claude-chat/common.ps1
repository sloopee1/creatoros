# Shared by the chat helper's scripts. Works in Windows PowerShell 5.1 and in PowerShell 7 (used by the tests).
$ErrorActionPreference = 'Stop'
$script:Win = ($env:OS -eq 'Windows_NT')
$script:Utf8 = New-Object Text.UTF8Encoding($false)
$script:MinVersion = [version]'2.1.300'          # older versions lack the switches used here

function Get-Folder([string]$Path) { [IO.Path]::GetFullPath($Path).TrimEnd('\', '/') }       # one spelling, so one lock

function Get-Shell { (Get-Process -Id $PID).Path }

function Get-Places([string]$Phase0) {
  $c = Join-Path $Phase0 'claude-chat'
  @{ phase0 = $Phase0; chat = $c; in = (Join-Path $c 'in'); out = (Join-Path $c 'out'); desk = (Join-Path $c 'desk'); state = (Join-Path $c '_helper')
     now = (Join-Path $c 'desk/now'); notes = (Join-Path $c 'desk/notes'); docs = (Join-Path $c 'desk/docs') }
}

# Where Claude Code keeps this chat's own sign-in and conversations: in the Windows user profile, never in phase0.
function Get-ConfigDir { if ($script:Win) { Join-Path $env:LOCALAPPDATA 'CreatorOS-chat' } else { Join-Path $env:HOME '.creatoros-chat' } }

function Write-Whole([string]$Path, [string]$Text) {
  # In one step: whoever reads it sees the old file or the new one, never half of one.
  $t = "$Path.$PID.part"
  [IO.File]::WriteAllText($t, $Text, $script:Utf8)
  for ($n = 0; $n -lt 8; $n++) {
    try { if ([IO.File]::Exists($Path)) { [IO.File]::Replace($t, $Path, [NullString]::Value) } else { [IO.File]::Move($t, $Path) }; return }
    catch { if ($n -eq 7) { throw }; Start-Sleep -Milliseconds (60 * ($n + 1)) }
  }
}

function Read-Json([string]$Path) { try { [IO.File]::ReadAllText($Path, $script:Utf8) | ConvertFrom-Json } catch { $null } }

function Write-Log([string]$State, [string]$Text) {
  # What the helper did. Never what was said in the chat.
  try {
    $f = Join-Path $State 'log.txt'
    if ([IO.File]::Exists($f) -and (Get-Item $f).Length -gt 500KB) { Copy-Item $f "$f.old" -Force; [IO.File]::WriteAllText($f, '') }
    [IO.File]::AppendAllText($f, ((Get-Date).ToString('yyyy-MM-dd HH:mm:ss') + ' ' + $Text + "`r`n"), $script:Utf8)
  } catch { }
}

function Get-MutexName([string]$Phase0, [string]$What) {
  $h = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($Phase0.ToLowerInvariant()))
  'Global\CreatorOS-chat-' + $What + '-' + (($h[0..7] | ForEach-Object { $_.ToString('x2') }) -join '')
}

# The first of these that exists. Only the real program, a .exe: never a script that calls it, never the copy inside another app.
function Find-Claude {
  if ($script:Win) {
    $c = @((Join-Path $env:USERPROFILE '.local\bin\claude.exe'), (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links\claude.exe'))
    foreach ($x in $c) { if ([IO.File]::Exists($x)) { return $x } }
  }
  return $null
}

function Test-Official([string]$Exe) {
  # Windows checks the signature on the file: it must be Anthropic's own and unchanged.
  try {
    $t = $Exe; $i = Get-Item $Exe
    if ($i.LinkType -and $i.Target) { $t = @($i.Target)[0]; if (-not [IO.Path]::IsPathRooted($t)) { $t = Join-Path (Split-Path $Exe) $t } }
    $s = Get-AuthenticodeSignature -FilePath $t
    return ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match '(^|, )O="?Anthropic, PBC"?(,|$)')
  } catch { return $false }
}

# A start with no key, token or other provider in its environment: only the person's own plan sign-in can be used.
function New-ClaudeStart([string]$Exe, [string]$Arguments, [string]$Dir) {
  $i = New-Object Diagnostics.ProcessStartInfo
  $i.FileName = $Exe; $i.Arguments = $Arguments; $i.WorkingDirectory = $Dir
  $i.UseShellExecute = $false; $i.CreateNoWindow = $true
  $i.RedirectStandardInput = $true; $i.RedirectStandardOutput = $true; $i.RedirectStandardError = $true
  $i.StandardOutputEncoding = $script:Utf8; $i.StandardErrorEncoding = $script:Utf8
  Set-CleanEnvironment $i.EnvironmentVariables
  return $i
}

function Set-CleanEnvironment($Vars) {
  foreach ($k in @($Vars.Keys)) {
    if ($k -match '^(ANTHROPIC|CLAUDE|CCR|AWS|GOOGLE|GCLOUD|AZURE|VERTEX|CLOUD_ML|ELEVEN|OPENAI|DOCKER|GITHUB|GH|YOUTUBE)' -or $k -match '(API_?KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)') { $Vars.Remove($k) }
  }
  $Vars['CLAUDE_CONFIG_DIR'] = Get-ConfigDir
  $Vars['ENABLE_CLAUDEAI_MCP_SERVERS'] = 'false'          # none of his connected apps
  $Vars['CLAUDE_CODE_DISABLE_ATTACHMENTS'] = '1'          # "@file" in a message stays plain text
  $Vars['CLAUDE_CODE_DISABLE_FILE_MENTIONS'] = '1'
  $Vars['CLAUDE_CODE_DISABLE_ARTIFACT'] = '1'
  $Vars['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] = '1'
  $Vars['CLAUDE_CODE_DISABLE_CLAUDE_MDS'] = '1'
  $Vars['CLAUDE_CODE_DISABLE_BACKGROUND_TASKS'] = '1'
}

function Invoke-Claude([string]$Exe, [string]$Arguments, [string]$Dir, [int]$Seconds = 40) {
  # A short question to the program itself (version, signed in or not). Never sends anything to Claude.
  $p = [Diagnostics.Process]::Start((New-ClaudeStart $Exe $Arguments $Dir))
  $p.StandardInput.BaseStream.Close()
  $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()
  if (-not $p.WaitForExit($Seconds * 1000)) { Stop-Tree $p; return @{ code = -1; out = ''; err = 'no answer' } }
  @{ code = $p.ExitCode; out = $o.Result; err = $e.Result }
}

function Stop-Tree($p) {
  # taskkill writes to its error stream when a child is already gone; in Windows PowerShell that must not end this half way
  $ErrorActionPreference = 'Continue'
  try { if ($script:Win) { $null = & taskkill.exe /PID $p.Id /T /F 2>&1 } else { $p.Kill($true) } } catch { }
  try { $null = $p.WaitForExit(4000); if (-not $p.HasExited) { $p.Kill(); $null = $p.WaitForExit(4000) } } catch { }
}

# ok, missing, not_official, old, signed_out, other_login (a key or something else instead of the plan), broken
function Get-ClaudeState([string]$Exe, [bool]$Checked, [string]$Dir) {
  if (-not $Exe) { return @{ state = 'missing' } }
  if (-not $Checked -and -not (Test-Official $Exe)) { return @{ state = 'not_official' } }
  $v = Invoke-Claude $Exe '--version' $Dir
  $m = [regex]::Match($v.out, '\d+\.\d+\.\d+')
  if (-not $m.Success) { return @{ state = 'broken' } }
  if ([version]$m.Value -lt $script:MinVersion) { return @{ state = 'old'; version = $m.Value } }
  $a = Invoke-Claude $Exe 'auth status --json' $Dir
  try { $j = $a.out | ConvertFrom-Json } catch { return @{ state = 'broken'; version = $m.Value } }
  if (-not $j.loggedIn) { return @{ state = 'signed_out'; version = $m.Value } }
  if ($j.authMethod -ne 'claude.ai') { return @{ state = 'other_login'; version = $m.Value } }
  return @{ state = 'ok'; version = $m.Value; ends = $j.loginExpiresAt }
}
