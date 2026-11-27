$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
if (!(Test-Path '.venv\Scripts\python.exe')) { throw '请先按 README 安装后端依赖。' }
if (!(Test-Path 'frontend\dist\index.html')) { throw '请先在 frontend 执行 npm run build。' }
& '.venv\Scripts\python.exe' -m backend.data.seed
& '.venv\Scripts\python.exe' -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8000
