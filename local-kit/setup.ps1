# Writes .env with fresh random secrets, your owner email and the Google client from the JSON file you
# downloaded. Run once. Nothing is sent anywhere; everything stays in this folder.
param([switch]$SignIn)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
function Rand($n) { $b = New-Object byte[] $n; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b) }
function SetLine($name, $value) {
  $lines = @(); if (Test-Path .env) { $lines = Get-Content .env | Where-Object { $_ -notmatch "^$name=" } }
  ($lines + "$name=$value") | Set-Content .env -Encoding ascii
}
if ($SignIn) {
  Write-Host "Paste the CreatorOS client from Pocket ID (it stays in this folder's .env file)."
  SetLine "CREATOROS_OIDC_CLIENT_ID" (Read-Host "Client ID").Trim()
  $sec = Read-Host "Client secret" -AsSecureString
  SetLine "CREATOROS_OIDC_CLIENT_SECRET" ([Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))).Trim()
  docker compose up -d app | Out-Null
  Write-Host "Saved. CreatorOS restarted. Open http://localhost:8000"
  exit 0
}
if (Test-Path .env) { Write-Host ".env already exists; keeping it. Delete it first to start over."; exit 0 }
$json = Get-ChildItem -Filter "client_secret*.json" | Select-Object -First 1
if (-not $json) { Write-Host "Put the Google client JSON (client_secret_....json) in this folder first."; exit 1 }
$g = (Get-Content $json.FullName -Raw | ConvertFrom-Json).web
if (-not $g) { Write-Host "That JSON is not a Web application client. Create a Web application client."; exit 1 }
if ($g.redirect_uris -notcontains "http://localhost:8000/youtube/callback") {
  Write-Host "Warning: the Google client lacks the redirect URI http://localhost:8000/youtube/callback. Add it in Google Cloud." }
$email = (Read-Host "Your email (use the same one when you create your Pocket ID account)").Trim().ToLower()
SetLine "PG_PASSWORD" ((Rand 24) -replace '[^A-Za-z0-9]', '')
SetLine "POCKET_ID_KEY" (Rand 32)
SetLine "CREATOROS_SESSION_SECRET" (Rand 48)
SetLine "CREATOROS_TOKEN_KEY" (Rand 32)
SetLine "CREATOROS_OWNER_EMAIL" $email
SetLine "CREATOROS_GOOGLE_CLIENT_ID" $g.client_id
SetLine "CREATOROS_GOOGLE_CLIENT_SECRET" $g.client_secret
Write-Host ".env written. Copy the CREATOROS_TOKEN_KEY line into your password manager: without it, saved channel connections cannot be opened."
