# Stores your ElevenLabs API key for the CreatorOS worker on this PC only (elevenlabs.env in this folder).
# The key is typed here, hidden, and never shown, logged or sent anywhere except to ElevenLabs.
# Only the worker container reads it; the web app and the database never see it.
# The worker voices a line only if your plan's already-paid characters cover it (500 kept spare) and the
# account shows no overage, so this cannot create a new charge.
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
Write-Host "Paste your ElevenLabs API key (elevenlabs.io > Developers > API keys). Typing is hidden."
$sec = Read-Host "ElevenLabs API key" -AsSecureString
$key = ([Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))).Trim()
if ($key.Length -lt 20) { Write-Host "That does not look like an API key. Nothing was saved."; exit 1 }
$lines = @("CREATOROS_ELEVENLABS_PREPAID=1", "CREATOROS_ELEVENLABS_API_KEY=$key")
[IO.File]::WriteAllLines((Join-Path $PSScriptRoot "elevenlabs.env"), $lines, (New-Object Text.UTF8Encoding $false))
$key = $null
cmd /c "docker compose up -d worker >nul 2>&1"
Write-Host "Saved for the worker only. To stop CreatorOS using ElevenLabs, delete elevenlabs.env and run START.cmd."
