param([switch]$Undo)
$ErrorActionPreference = 'Stop'
$dir  = Join-Path $env:ProgramData 'ssh'
$keys = Join-Path $dir 'administrators_authorized_keys'
$conf = Join-Path $dir 'sshd_config'
$rule = 'CreatorOS MacBook link'
$mark = '# CreatorOS MacBook link'
$opts = 'restrict,port-forwarding,permitopen="127.0.0.1:8000",permitopen="127.0.0.1:1411",command="cmd /c exit"'
function WriteText($path, $lines) { [IO.File]::WriteAllText($path, (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false))) }
function OtherKeys { if (Test-Path $keys) { @(Get-Content $keys | Where-Object { $_.Trim() -and $_ -notmatch 'creatoros-macbook$' }) } else { @() } }

try {
  if ($Undo) {
    Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if (Test-Path $keys) { WriteText $keys (OtherKeys) }
    if (Get-Service sshd -ErrorAction SilentlyContinue) { Stop-Service sshd; Set-Service sshd -StartupType Disabled }
    Write-Host 'The MacBook link is off.' -ForegroundColor Green
    return
  }

  Write-Host 'Step 1 of 5: looking for Tailscale...'
  $ts = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
  if (-not (Test-Path $ts)) { throw 'Tailscale is not installed on this PC. Install it from tailscale.com/download and sign in, then run this again.' }
  $ip = (& $ts ip -4 | Select-Object -First 1)
  if (-not $ip) { throw 'Tailscale is installed but not signed in. Open it, sign in, then run this again.' }

  Write-Host 'Step 2 of 5: paste the line from your MacBook (it starts with ssh-ed25519) and press Enter.'
  $line = (Read-Host 'Key').Trim()
  if ($line -notmatch '^ssh-ed25519 ([A-Za-z0-9+/]{68})( |$)') { throw 'That is not the right line. It must start with ssh-ed25519. Nothing was changed.' }
  $key = $Matches[1]

  Write-Host 'Step 3 of 5: adding remote login to Windows (can take a few minutes)...'
  $already = [bool](Get-Service sshd -ErrorAction SilentlyContinue)
  if (-not $already) { Add-WindowsCapability -Online -Name 'OpenSSH.Server~~~~0.0.1.0' | Out-Null }
  # Close the door Windows opens by itself before the service ever starts; ours is narrower.
  Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP*' -ErrorAction SilentlyContinue | Disable-NetFirewallRule
  Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  New-NetFirewallRule -DisplayName $rule -Direction Inbound -Action Allow -Protocol TCP -LocalPort 22 -RemoteAddress '100.64.0.0/10' -LocalAddress '100.64.0.0/10' | Out-Null
  if (-not (Test-Path $conf)) { Start-Service sshd; Start-Sleep 3; Stop-Service sshd }

  Write-Host 'Step 4 of 5: allowing your MacBook only...'
  $c = @(Get-Content $conf)
  if ($c -notcontains $mark) { WriteText $conf (@($mark, 'PasswordAuthentication no', 'KbdInteractiveAuthentication no', 'PubkeyAuthentication yes') + $c) }
  WriteText $keys (@(OtherKeys) + "$opts ssh-ed25519 $key creatoros-macbook")
  & icacls $keys /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F' | Out-Null
  if ($LASTEXITCODE) { throw 'The key file could not be protected.' }

  Write-Host 'Step 5 of 5: starting it...'
  Set-Service sshd -StartupType Automatic
  Restart-Service sshd
  if ((Get-Service sshd).Status -ne 'Running') { throw 'Remote login did not start.' }
  Write-Host ''
  Write-Host 'Done. Your MacBook can now open CreatorOS.' -ForegroundColor Green
  Write-Host "On the MacBook, use:  $($env:USERNAME)@$ip"
  Write-Host 'Lock Windows when you leave. Do not sign out, shut down or let it sleep.'
} catch {
  Write-Host ''
  Write-Host "Stopped: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host 'Send Claude a photo of this window.'
}
