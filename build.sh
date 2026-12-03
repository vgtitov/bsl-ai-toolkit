#!/bin/sh
# build.sh — сгенерировать конфиги под разные AI-агенты из ЕДИНОГО ИСТОЧНИКА core/.
# Три оси переносимости: AGENTS.md (правила) + SKILL.md (навыки) + MCP (инструменты).
#
# Стратегия: если установлен rulesync — используем его как движок (20+ агентов). Иначе — минимальный
# фолбэк копиями (не симлинками — на Windows git-символьные ссылки в репозитории ломаются при чекауте
# на Linux/Mac, см. историю GEMINI.md), которого достаточно для Claude Code + AGENTS.md-совместимых.
#
# Запуск:  sh build.sh            # собрать всё
#          sh build.sh claude     # только Claude Code
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
TARGET="${1:-all}"

build_claude() {
  echo "[claude] CLAUDE.md (@AGENTS.md) + .claude/skills + .claude/settings.json + .mcp.json"
  # AGENTS.md в корне — канон для AGENTS.md-нативных агентов (Codex/Cursor/Gemini/Jules...)
  cp -f core/AGENTS.md AGENTS.md
  # CLAUDE.md импортирует AGENTS.md (Claude Code не читает AGENTS.md нативно) + claude-специфика
  cp -f adapters/claude/CLAUDE.md CLAUDE.md
  # Скиллы
  rm -rf .claude/skills && mkdir -p .claude/skills
  cp -R core/skills/. .claude/skills/
  # Хуки (PostToolUse — BSL guard)
  mkdir -p .claude
  cp -f adapters/claude/settings.json .claude/settings.json
  # MCP-профиль (ключ mcpServers — как есть)
  cp -f core/mcp/servers.json .mcp.json
}

build_gemini()  { echo "[gemini] GEMINI.md → AGENTS.md";  cp -f core/AGENTS.md AGENTS.md; cp -f core/AGENTS.md GEMINI.md; }
# Скиллы для Codex (.agents/skills: папка проекта, которую читают Codex, Copilot в VS Code и Cursor). Claude Code её
# не читает, поэтому .claude/skills остаётся. Copilot и Cursor читают обе папки: им отдельная сборка не нужна.
build_agents()  { echo "[agents] .agents/skills (Codex)"; rm -rf .agents/skills && mkdir -p .agents/skills && cp -R core/skills/. .agents/skills/; }
build_codex()   { echo "[codex] AGENTS.md (канон, читается нативно)"; cp -f core/AGENTS.md AGENTS.md; }
build_opencode() { echo "[opencode] AGENTS.md + .agents/skills + .opencode/plugins/onec-toolkit.js"; cp -f core/AGENTS.md AGENTS.md; build_agents; }

build_rulesync() {
  if command -v rulesync >/dev/null 2>&1 || command -v npx >/dev/null 2>&1; then
    echo "[rulesync] генерация под Cursor/Copilot/Cline/Windsurf/… (правила+MCP)"
    RS="rulesync"; command -v rulesync >/dev/null 2>&1 || RS="npx -y rulesync"
    $RS generate --targets claudecode,cursor,copilot,cline,geminicli,codexcli 2>/dev/null \
      || echo "[rulesync] пропущено (нет конфига .rulesync/ или сети) — фолбэк уже собран"
  else
    echo "[rulesync] не установлен — фолбэк (Claude/Gemini/Codex) собран симлинками. Для остальных: npm i -g rulesync"
  fi
}

case "$TARGET" in
  claude) build_claude ;;
  gemini) build_gemini ;;
  codex)  build_codex; build_agents ;;
  opencode) build_opencode ;;
  agents) build_agents ;;
  all)    build_claude; build_gemini; build_opencode; build_rulesync ;;
  *) echo "usage: sh build.sh [all|claude|gemini|codex|opencode|agents]"; exit 1 ;;
esac
echo "[ok] build: $TARGET"
