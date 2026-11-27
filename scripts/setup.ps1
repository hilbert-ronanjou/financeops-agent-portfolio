param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
function Check-Exit { if ($LASTEXITCODE -ne 0) { throw "命令失败，退出码 $LASTEXITCODE" } }
& $Python -m venv --without-pip .venv
Check-Exit
# --python also works with the bundled runtime, whose ensurepip is unavailable.
& $Python -m pip --python '.venv\Scripts\python.exe' install -r requirements.lock.txt
Check-Exit
npm.cmd --prefix frontend ci --no-audit --no-fund
Check-Exit
npm.cmd --prefix frontend run build
Check-Exit
& '.venv\Scripts\python.exe' -m backend.data.seed
Check-Exit
Write-Host '安装完成。执行 .\scripts\start.ps1，然后打开 http://127.0.0.1:8000'
