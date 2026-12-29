# A second lock in front of every file the chat reads. Claude Code asks this script before each read or search and goes on only when
# it says yes. It works apart from Claude Code's own rules: if one is ever wrong, the other still holds. Any fault here means no.
param([Parameter(Mandatory = $true)][string]$Roots)
$ErrorActionPreference = 'Stop'
function No([string]$why) { [Console]::Error.WriteLine("CreatorOS refused this: $why. Do not try another way. Tell him it is off limits for this chat."); exit 2 }
try {
  $in = New-Object IO.StreamReader([Console]::OpenStandardInput(), (New-Object Text.UTF8Encoding($false)))
  $q = $in.ReadToEnd() | ConvertFrom-Json
  $rules = [IO.File]::ReadAllText($Roots) | ConvertFrom-Json
  $win = ($env:OS -eq 'Windows_NT')
  if (@('Read', 'Grep', 'Glob') -cnotcontains $q.tool_name) { No 'only reading and searching files is allowed' }
  $t = $q.tool_input
  foreach ($n in 'file_path', 'path', 'pattern', 'glob') { $v = $t.$n; if ($null -ne $v -and $v -isnot [string]) { No 'that kind of address is not allowed' } }
  $p = if ($q.tool_name -eq 'Read') { [string]$t.file_path } else { [string]$t.path }
  if ($q.tool_name -eq 'Read' -and -not $p) { No 'no file was named' }
  if ($q.tool_name -eq 'Glob') {
    $g = [string]$t.pattern
    if ($g -match '\.\.' -or $g -match '^\s*[~/\\]' -or $g -match ':') { No 'a search has to start inside an allowed folder' }
  }
  if ($p -and $p -cne $p.Trim().Trim([char]0xFEFF, [char]0x200B, [char]0xA0)) { No 'an address may not begin or end with a space' }
  if (-not $p) { $p = [string]$rules.desk }
  if ($p -match '^\s*~' -or $p -match '^(\\\\|//)' -or $p -match '[\x00-\x1f%]' -or $p -match '^file:') { No 'that kind of address is not allowed' }
  if ($win) {
    if ($p -match '^/([a-zA-Z])(/|$)') { $p = $Matches[1] + ':' + $p.Substring(2) }
    if ($p -match '(^|[\\/])[^\\/]*~\d') { No 'shortened names are not allowed' }
  }
  if (-not [IO.Path]::IsPathRooted($p)) { $p = Join-Path ([string]$rules.desk) $p }
  $full = [IO.Path]::GetFullPath($p)
  if ($win -and ($full -notmatch '^[a-zA-Z]:\\' -or $full.Substring(2).Contains(':'))) { No 'that kind of address is not allowed' }
  $sep = [IO.Path]::DirectorySeparatorChar
  $cmp = if ($win) { [StringComparison]::OrdinalIgnoreCase } else { [StringComparison]::Ordinal }
  $root = $null
  foreach ($r in $rules.roots) { $r = ([string]$r).TrimEnd('\', '/'); if ($full.TrimEnd('\', '/').Equals($r, $cmp) -or $full.StartsWith($r + $sep, $cmp)) { $root = $r } }
  if (-not $root) { No 'it is outside the folders this chat may read' }
  $rel = $full.Substring([Math]::Min($full.Length, $root.Length))
  foreach ($part in ($rel -split '[\\/]')) { if ($part -match $rules.secret) { No 'keys, passwords and sign-ins are never read here' } }
  $at = $full.TrimEnd('\', '/')
  while ($at -and $at.Length -ge $root.Length) {                          # a link inside an allowed folder may point anywhere
    $i = Get-Item -LiteralPath $at -Force -ErrorAction SilentlyContinue
    if ($i -and ($i.Attributes -band [IO.FileAttributes]::ReparsePoint)) { No 'links to other places are not followed' }
    $at = Split-Path $at
  }
  exit 0
} catch { No ('the check itself failed (' + $_.Exception.GetType().Name + ')') }
