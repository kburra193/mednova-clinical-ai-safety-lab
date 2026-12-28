# Check Ollama settings and models, for example after a reboot.  Usage:  .\scripts\verify-ollama.ps1
$expected = 'D:\AI\ollama\models'
$failed = 0
function Test-Item2($label, $ok) {
    if ($ok) { "PASS  $label" } else { "FAIL  $label"; $script:failed++ }
}

Test-Item2 'user variable OLLAMA_MODELS' ([Environment]::GetEnvironmentVariable('OLLAMA_MODELS', 'User') -eq $expected)
Test-Item2 'user variable OLLAMA_NO_CLOUD' ([Environment]::GetEnvironmentVariable('OLLAMA_NO_CLOUD', 'User') -eq '1')

try { $tags = (Invoke-RestMethod http://127.0.0.1:11434/api/tags -TimeoutSec 5).models.name } catch { $tags = @() }
Test-Item2 'server answers on 127.0.0.1' ($tags.Count -gt 0)

$config = (Get-Content "$env:LOCALAPPDATA\Ollama\server.log" | Select-String 'server config' | Select-Object -Last 1).Line
Test-Item2 'running server uses D: models' ($config -match 'OLLAMA_MODELS:D:\\+AI\\+ollama\\+models')
Test-Item2 'running server has cloud disabled' ($config -match 'OLLAMA_NO_CLOUD:true')

foreach ($name in 'qwen2.5:1.5b', 'all-minilm:latest', 'qwen3.5:2b-q4_K_M', 'medgemma1.5:4b') {
    Test-Item2 "model listed: $name" ($tags -contains $name)
}

try {
    $body = '{"model":"all-minilm","input":["synthetic test"],"keep_alive":0}'
    $vector = (Invoke-RestMethod http://127.0.0.1:11434/api/embed -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 60).embeddings[0]
} catch { $vector = @() }
Test-Item2 'all-minilm returns an embedding' ($vector.Count -eq 384)

try {
    $body = '{"model":"qwen2.5:1.5b","prompt":"Say OK.","stream":false,"keep_alive":0,"options":{"num_predict":8}}'
    $reply = (Invoke-RestMethod http://127.0.0.1:11434/api/generate -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 180).response
} catch { $reply = '' }
Test-Item2 'qwen2.5:1.5b generates text' ([bool]$reply.Trim())

"$failed check(s) failed"
exit $failed
