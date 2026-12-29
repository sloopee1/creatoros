# Run once by "Set up Claude chat.cmd" in 0 START HERE. Installs Claude Code the official way if it is not there, and opens the official
# sign-in. Hamdan signs in on Anthropic's own page; nothing here sees, asks for or keeps his password or any key.
param([switch]$NoHelper)
. (Join-Path $PSScriptRoot 'common.ps1')
$ErrorActionPreference = 'Continue'
$phase0 = Split-Path (Split-Path $PSScriptRoot)
$dir = Get-ConfigDir
New-Item -ItemType Directory -Force -Path $dir | Out-Null

function Wait-Key([string]$what) {
  Write-Host ''
  Write-Host "  $what" -ForegroundColor Yellow
  Write-Host '  To stop instead, close this window. Nothing more happens then.'
  $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
  Write-Host ''
}
function Stop-Here([string]$why) { Write-Host ''; Write-Host "  NOT DONE. $why" -ForegroundColor Red; Write-Host ''; exit 1 }

Write-Host ''
Write-Host '  SET UP CLAUDE CHAT' -ForegroundColor Cyan
Write-Host '  This lets the "Talk to Claude" page in CreatorOS use your own Claude plan. You do it once.'
Write-Host '  1. Check that Claude Code (Anthropic''s own program) is on this PC, and install it if not.'
Write-Host '  2. Open Anthropic''s sign-in page for you.'
Write-Host '  3. Start the small hidden helper that connects the page to it.'

$exe = Find-Claude
if (-not $exe) {
  Write-Host ''
  Write-Host '  Claude Code is not on this PC yet.'
  Write-Host '  It will be installed with Anthropic''s official command:'
  Write-Host '      irm https://claude.ai/install.ps1 | iex' -ForegroundColor White
  Write-Host '  It goes into your own user folder (.local\bin), needs no administrator rights and costs nothing. It shows nothing while it downloads.'
  Wait-Key 'Press any key to install Claude Code.'
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command 'irm https://claude.ai/install.ps1 | iex'
  $exe = Find-Claude
  if (-not $exe) { Stop-Here 'The installer finished but Claude Code is not there. Check the internet connection, then run this again. If it fails twice, tell Claude what is written above.' }
} else { Write-Host ''; Write-Host "  Claude Code is on this PC: $exe" }

if (-not (Test-Official $exe)) { Stop-Here "The file $exe does not carry Anthropic's signature, so it will not be used. Tell Claude." }
$s = Get-ClaudeState $exe $true $phase0
if ($s.state -eq 'old') {
  Write-Host "  It is version $($s.version), which is too old for this."
  Wait-Key 'Press any key to update it (official command: claude update).'
  & $exe update
  $s = Get-ClaudeState $exe $true $phase0
  if ($s.state -eq 'old') { Stop-Here 'It could not be updated. Tell Claude.' }
}
if ($s.state -eq 'broken') { Stop-Here 'Claude Code does not start properly. Tell Claude.' }
if ($s.state -ne 'ok') {
  if ($s.state -eq 'other_login') { Write-Host '  It is signed in with something other than your Claude plan. The chat only uses your plan, so sign in again.' }
  Write-Host ''
  Write-Host '  Next, your browser opens Anthropic''s own sign-in page (claude.ai or claude.com).'
  Write-Host '  Sign in with the account that has your Claude plan and press Authorize. Type your password only on that page, never here.'
  Write-Host '  If the page shows a code, paste it into this window.'
  Wait-Key 'Press any key to open the sign-in page.'
  foreach ($k in @([Environment]::GetEnvironmentVariables().Keys)) { if ($k -match '^(ANTHROPIC|CLAUDE)') { [Environment]::SetEnvironmentVariable($k, $null) } }
  $env:CLAUDE_CONFIG_DIR = $dir                      # a sign-in for this chat alone, in your Windows profile
  & $exe auth login --claudeai
  $s = Get-ClaudeState $exe $true $phase0
}
if ($s.state -ne 'ok') { Stop-Here 'You are not signed in yet. Run this again and finish the sign-in in the browser.' }
Write-Host '  Signed in with your Claude plan.' -ForegroundColor Green
if (-not $NoHelper) {
  & (Join-Path $PSScriptRoot 'start.ps1')
  [IO.File]::WriteAllText((Join-Path (Get-Places $phase0).state 'recheck'), 'now')
}
Write-Host ''
Write-Host '  DONE.' -ForegroundColor Green
Write-Host '  Open CreatorOS and press "Talk to Claude" at the top right. If the button is not there, run "Update CreatorOS" first.'
Write-Host '  So it can never cost extra: in claude.ai, Settings, Usage, leave "usage credits" switched off.'
Write-Host ''
exit 0
