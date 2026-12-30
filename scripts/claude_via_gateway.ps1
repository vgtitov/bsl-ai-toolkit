# Claude Code in this window only, through the local LLM gateway (scripts/llm_gateway.py) to an external model.
# Other windows and Claude Desktop keep their usual provider; settings files are not touched.
# Usage: powershell -File scripts\claude_via_gateway.ps1 [claude args]
#   GATEWAY_MODEL       model name allowed by LLM_GATEWAY_MODELS (required)
#   GATEWAY_URL         gateway address, default http://127.0.0.1:8787
#   GATEWAY_CONTEXT     model window in tokens (input + output), default 128000
#   GATEWAY_MAX_OUTPUT  max output tokens, default 16000
#   GATEWAY_TOKEN       client token if the gateway requires one (LLM_GATEWAY_TOKEN), default "local"
$url = if ($env:GATEWAY_URL) { $env:GATEWAY_URL.TrimEnd("/") } else { "http://127.0.0.1:8787" }
if (-not $env:GATEWAY_MODEL) {
    Write-Host "Set GATEWAY_MODEL to a model allowed by the gateway (LLM_GATEWAY_MODELS)." -ForegroundColor Red
    exit 2
}
$ok = $false
try { $ok = (Invoke-WebRequest "$url/health" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 } catch { $ok = $false }
if (-not $ok) {
    Write-Host "Gateway is not answering at $url. Start it first: python scripts/llm_gateway.py --env-file <file>" -ForegroundColor Red
    exit 1
}
$ctx = if ($env:GATEWAY_CONTEXT) { [int]$env:GATEWAY_CONTEXT } else { 128000 }
$out = if ($env:GATEWAY_MAX_OUTPUT) { [int]$env:GATEWAY_MAX_OUTPUT } else { 16000 }
$m = $env:GATEWAY_MODEL
$env:ANTHROPIC_BASE_URL = $url
$env:ANTHROPIC_AUTH_TOKEN = if ($env:GATEWAY_TOKEN) { $env:GATEWAY_TOKEN } else { "local" }
Remove-Item Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue
$env:ANTHROPIC_MODEL = $m
$env:ANTHROPIC_DEFAULT_OPUS_MODEL = $m
$env:ANTHROPIC_DEFAULT_SONNET_MODEL = $m
$env:ANTHROPIC_DEFAULT_HAIKU_MODEL = $m
$env:CLAUDE_CODE_MAX_CONTEXT_TOKENS = "$ctx"
$env:CLAUDE_CODE_MAX_OUTPUT_TOKENS = "$out"
# compact before the window runs out: room for the answer plus a margin
$env:CLAUDE_CODE_AUTO_COMPACT_WINDOW = "$([int](($ctx - $out) * 0.875))"
$env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = "1"
# account connectors (claude.ai MCP) talk to the vendor directly, bypassing the gateway
$env:ENABLE_CLAUDEAI_MCP_SERVERS = "false"
Write-Host "Claude Code -> $m via $url" -ForegroundColor Green
& claude @args
exit $LASTEXITCODE
