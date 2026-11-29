# Usage: .\scripts\run_local.ps1 [-Peers 4]
param([int]$Peers = 4)

$repo = (Resolve-Path "$PSScriptRoot\..").Path
$py = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

for ($i = 1; $i -le $Peers; $i++) {
    $port = 5000 + $i
    $args = "--id $i --port $port --name peer$i --loss 0.05"
    if ($i -gt 1) { $args += " --bootstrap 127.0.0.1:5001" }
    $cmd = "`$env:PYTHONPATH='src'; Set-Location '$repo'; & '$py' -m p2p.cli $args"
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $cmd
    if ($i -eq 1) { Start-Sleep -Seconds 8 }   # peer 1 finishes discovery first
    else { Start-Sleep -Seconds 2 }
}