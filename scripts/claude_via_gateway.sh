#!/bin/sh
# Claude Code in this shell only, through the local LLM gateway (scripts/llm_gateway.py) to an external model.
# Other shells and Claude Desktop keep their usual provider; settings files are not touched.
# Usage: GATEWAY_MODEL=<model> sh scripts/claude_via_gateway.sh [claude args]
#   GATEWAY_MODEL       model name allowed by LLM_GATEWAY_MODELS (required)
#   GATEWAY_URL         gateway address, default http://127.0.0.1:8787
#   GATEWAY_CONTEXT     model window in tokens (input + output), default 128000
#   GATEWAY_MAX_OUTPUT  max output tokens, default 16000
#   GATEWAY_TOKEN       client token if the gateway requires one (LLM_GATEWAY_TOKEN), default "local"
set -eu
url="${GATEWAY_URL:-http://127.0.0.1:8787}"
url="${url%/}"
if [ -z "${GATEWAY_MODEL:-}" ]; then
  echo "Set GATEWAY_MODEL to a model allowed by the gateway (LLM_GATEWAY_MODELS)." >&2
  exit 2
fi
if ! curl -fsS --max-time 3 "$url/health" >/dev/null 2>&1; then
  echo "Gateway is not answering at $url. Start it first: python3 scripts/llm_gateway.py --env-file <file>" >&2
  exit 1
fi
ctx="${GATEWAY_CONTEXT:-128000}"
out="${GATEWAY_MAX_OUTPUT:-16000}"
m="$GATEWAY_MODEL"
unset ANTHROPIC_API_KEY
export ANTHROPIC_BASE_URL="$url"
export ANTHROPIC_AUTH_TOKEN="${GATEWAY_TOKEN:-local}"
export ANTHROPIC_MODEL="$m" ANTHROPIC_DEFAULT_OPUS_MODEL="$m" ANTHROPIC_DEFAULT_SONNET_MODEL="$m" ANTHROPIC_DEFAULT_HAIKU_MODEL="$m"
export CLAUDE_CODE_MAX_CONTEXT_TOKENS="$ctx"
export CLAUDE_CODE_MAX_OUTPUT_TOKENS="$out"
# compact before the window runs out: room for the answer plus a margin
export CLAUDE_CODE_AUTO_COMPACT_WINDOW="$(( (ctx - out) * 7 / 8 ))"
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
# account connectors (claude.ai MCP) talk to the vendor directly, bypassing the gateway
export ENABLE_CLAUDEAI_MCP_SERVERS=false
echo "Claude Code -> $m via $url" >&2
exec claude "$@"
