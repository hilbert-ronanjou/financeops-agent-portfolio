param([ValidateSet('generate','verify','all')][string]$Stage='all',[ValidateSet('B0','B1','V1','V2')][string]$Variant)
$ErrorActionPreference='Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$phase2Args=@('-m','scripts.phase2','--stage',$Stage)
if ($Variant) { $phase2Args+=@('--variant',$Variant) }
& '.venv\Scripts\python.exe' @phase2Args
if ($LASTEXITCODE -ne 0) { throw "Phase 2 执行失败：$LASTEXITCODE" }
