# 单进程启动企业问答服务。仅为本次命令设置缓存与导入路径。
$ErrorActionPreference = "Stop"
$names = @("PYTHONUTF8", "HF_HOME", "TORCH_HOME", "TEMP", "TMP", "PYTHONPATH")
$previous = @{}
foreach ($name in $names) { $previous[$name] = [Environment]::GetEnvironmentVariable($name) }
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $env:PYTHONUTF8 = "1"
    $env:HF_HOME = "$PWD/artifacts/models/cache"
    $env:TORCH_HOME = "$PWD/artifacts/models/torch"
    $env:TEMP = "$PWD/artifacts"
    $env:TMP = $env:TEMP
    $env:PYTHONPATH = "$PWD/src;$PWD/.venv/Lib/site-packages"
    & ../.venv-reportweave-cuda/Scripts/python.exe -m uvicorn reportweave.interfaces.api.app:app --host 127.0.0.1 --port 8000 --workers 1
    $code = $LASTEXITCODE
} finally {
    foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $previous[$name]) }
    Pop-Location
}
exit $code
