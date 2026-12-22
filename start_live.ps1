$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$UvicornExe    = Join-Path $Root ".venv\Scripts\uvicorn.exe"
$CloudflaredExe = Join-Path $Root ".venv\Scripts\cloudflared.exe"
$TunnelLog     = Join-Path $Root ".venv\cloudflared.log"

# Stop any existing uvicorn, cloudflared, or localhost.run ssh tunnel
Get-CimInstance Win32_Process -Filter "Name='uvicorn.exe' OR Name='python.exe' OR Name='ssh.exe' OR Name='cloudflared.exe'" |
  Where-Object { $_.CommandLine -match 'backend\.server:app|nokey@localhost\.run|trycloudflare|cloudflared' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Remove-Item $TunnelLog -Force -ErrorAction SilentlyContinue

$startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }

# Launch uvicorn directly (no cmd.exe wrapper) outside the caller's Job Object
$uvCmd = "`"$UvicornExe`" backend.server:app --host 127.0.0.1 --port 8000"
$uvRes = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine        = $uvCmd
  CurrentDirectory   = $Root
  ProcessStartupInformation = $startup
}
if ($uvRes.ReturnValue -ne 0) { throw "Failed to start uvicorn: $($uvRes.ReturnValue)" }

# Launch cloudflared directly (no cmd.exe wrapper) with --logfile
$cfCmd = "`"$CloudflaredExe`" tunnel --no-autoupdate --url http://127.0.0.1:8000 --logfile `"$TunnelLog`""
$cfRes = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine        = $cfCmd
  CurrentDirectory   = $Root
  ProcessStartupInformation = $startup
}
if ($cfRes.ReturnValue -ne 0) { throw "Failed to start cloudflared: $($cfRes.ReturnValue)" }

$publicUrl = $null
for ($i = 0; $i -lt 40; $i++) {
  Start-Sleep -Milliseconds 500
  if (Test-Path $TunnelLog) {
    $raw = Get-Content -Raw $TunnelLog -ErrorAction SilentlyContinue
    if ($raw -match 'https://[a-z0-9-]+\.trycloudflare\.com') {
      $publicUrl = $Matches[0]
      break
    }
  }
}

Write-Output "UVICORN_PID=$($uvRes.ProcessId)"
Write-Output "CLOUDFLARED_PID=$($cfRes.ProcessId)"
Write-Output "PUBLIC_URL=$publicUrl"
