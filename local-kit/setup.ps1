# Writes .env with fresh random secrets, your owner email and the Google client from the JSON file you
# downloaded. Nothing is sent anywhere; everything stays in this folder.
#   SETUP.cmd          first set-up (or repairs a broken .env from an earlier version of this script)
#   SIGNIN-CLIENT.cmd  adds the Pocket ID client once you have created it
param([switch]$SignIn)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Required = "PG_PASSWORD", "POCKET_ID_KEY", "CREATOROS_SESSION_SECRET", "CREATOROS_TOKEN_KEY", "CREATOROS_OWNER_EMAIL",
            "CREATOROS_GOOGLE_CLIENT_ID", "CREATOROS_GOOGLE_CLIENT_SECRET"

function Rand($n) { $b = New-Object byte[] $n; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b) }
function ReadEnv {
  $map = [ordered]@{}
  if (Test-Path .env) {
    foreach ($line in @(Get-Content .env)) {            # @() keeps a one-line file a list (the 18 Dec bug)
      $i = $line.IndexOf("=")
      if ($i -gt 0) { $map[$line.Substring(0, $i).Trim()] = $line.Substring($i + 1).Trim() }
    }
  }
  return $map
}
function WriteEnv($map) {
  $text = ($map.Keys | ForEach-Object { "$_=$($map[$_])" }) -join "`n"
  [IO.File]::WriteAllText((Join-Path $PSScriptRoot ".env"), $text + "`n", (New-Object Text.UTF8Encoding $false))
}
function Healthy($map) {
  foreach ($k in $Required) {
    if (-not $map.Contains($k) -or -not $map[$k] -or $map[$k] -match "\s") { return $false }
    foreach ($other in $Required) { if ($map[$k].Contains("$other=")) { return $false } }   # settings glued together
  }
  return $true
}

$envmap = ReadEnv
if ($SignIn) {
  if (-not (Healthy $envmap)) { Write-Host "Run SETUP.cmd first."; exit 1 }
  Write-Host "Paste the CreatorOS client from Pocket ID (it stays in this folder's .env file)."
  $envmap["CREATOROS_OIDC_CLIENT_ID"] = (Read-Host "Client ID").Trim()
  $sec = Read-Host "Client secret" -AsSecureString
  $envmap["CREATOROS_OIDC_CLIENT_SECRET"] = ([Runtime.InteropServices.Marshal]::PtrToStringAuto(
      [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))).Trim()
  WriteEnv $envmap
  cmd /c "docker compose up -d app >nul 2>&1"
  Write-Host "Saved. CreatorOS restarted. Open http://localhost:8000"
  exit 0
}

if ((Test-Path .env) -and (Healthy $envmap)) { Write-Host ".env is already set up and looks right; keeping it."; exit 0 }
if (Test-Path .env) {
  Write-Host "The .env from the first version of this script is broken (all settings ended up on one line)."
  Write-Host "Repairing: stopping CreatorOS and clearing its empty containers (nothing has been stored yet)."
  cmd /c "docker compose down -v >nul 2>&1"   # via cmd: Windows PowerShell 5.1 turns a native program's warnings into errors
  $oldEmail = $null
  if ((Get-Content .env -Raw) -match "CREATOROS_OWNER_EMAIL=([^\s=]+@[^\s=]+?\.[a-z]{2,})(CREATOROS_|\s|$)") { $oldEmail = $Matches[1] }
  Remove-Item .env
}
$json = Get-ChildItem -Filter "client_secret*.json" | Select-Object -First 1
if (-not $json) { Write-Host "Put the Google client JSON (client_secret_....json) in this folder first."; exit 1 }
$g = (Get-Content $json.FullName -Raw | ConvertFrom-Json).web
if (-not $g) { Write-Host "That JSON is not a Web application client. Create a Web application client."; exit 1 }
if ($g.redirect_uris -notcontains "http://localhost:8000/youtube/callback") {
  Write-Host "Warning: the Google client lacks the redirect URI http://localhost:8000/youtube/callback. Add it in Google Cloud." }
$prompt = "Your email (use the same one when you create your Pocket ID account)"
if ($oldEmail) { $prompt += " [Enter keeps $oldEmail]" }
$email = (Read-Host $prompt).Trim().ToLower()
if (-not $email -and $oldEmail) { $email = $oldEmail }
if ($email -notmatch "^[^@\s]+@[^@\s]+\.[^@\s]+$") { Write-Host "That does not look like an email address."; exit 1 }

$new = [ordered]@{
  PG_PASSWORD = ((Rand 24) -replace "[^A-Za-z0-9]", "")
  POCKET_ID_KEY = (Rand 32)
  CREATOROS_SESSION_SECRET = (Rand 48)
  CREATOROS_TOKEN_KEY = (Rand 32)
  CREATOROS_OWNER_EMAIL = $email
  CREATOROS_GOOGLE_CLIENT_ID = $g.client_id
  CREATOROS_GOOGLE_CLIENT_SECRET = $g.client_secret
}
WriteEnv $new
if (-not (Healthy (ReadEnv))) { Write-Host "Something went wrong writing .env. Tell Claude."; exit 1 }
Write-Host ".env written ($($new.Count) settings, one per line)."
Write-Host "Copy the CREATOROS_TOKEN_KEY line from .env into NordPass (replace any earlier copy)."
Write-Host "Then double-click START.cmd."
