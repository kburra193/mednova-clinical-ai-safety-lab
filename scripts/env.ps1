# Point this project's caches and temp files at D:. Affects only the current PowerShell session.
# Usage:  . .\scripts\env.ps1
$cacheRoot = 'D:\AI\cache'
foreach ($name in 'pip', 'npm', 'huggingface', 'tmp') {
    New-Item -ItemType Directory -Force (Join-Path $cacheRoot $name) | Out-Null
}
$env:PIP_CACHE_DIR = "$cacheRoot\pip"
$env:npm_config_cache = "$cacheRoot\npm"
$env:HF_HOME = "$cacheRoot\huggingface"
$env:TEMP = "$cacheRoot\tmp"
$env:TMP = "$cacheRoot\tmp"
