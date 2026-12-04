#!/usr/bin/env bash
# Bootstrap окружения Claude Code для разработки 1С. Идемпотентный. Org-agnostic. macOS/Linux.
# Запуск:  bash onboard/onboard.sh   [--srcdir <путь>]
#          bash onboard/onboard.sh --ponytail-mode full   # режим Ponytail явно; без флага — по ONEC_ACTIVE_PROFILE:
#                                                         # analyst → off, остальные и без профиля → lite
#          bash onboard/onboard.sh --no-ponytail          # без плагина Ponytail (правило в AGENTS.md остаётся)
#          bash onboard/onboard.sh --no-discipline        # без хука дисциплины (иначе ставится, режим warn)
#          bash onboard/onboard.sh --no-codex             # без Codex (плагин и CLI для второго мнения)
#          bash onboard/onboard.sh --no-copilot           # без M365 Copilot (второе мнение по умолчанию)
#          bash onboard/onboard.sh --opencode             # подключить адаптер для уже установленного OpenCode
set -euo pipefail
WORKDIR="$(pwd)"; SRC_DIR="${ONEC_SRC_DIR:-$HOME/erp-src}"; WITH_PONYTAIL=1; PONYTAIL_MODE=""; WITH_DISCIPLINE=1; WITH_CODEX=1; WITH_COPILOT=1; WITH_OPENCODE=0
while [ $# -gt 0 ]; do case "$1" in
  --srcdir) SRC_DIR="$2"; shift 2;;
  --workdir) WORKDIR="$2"; shift 2;;
  --no-ponytail) WITH_PONYTAIL=0; shift;;
  --no-discipline) WITH_DISCIPLINE=0; shift;;
  --no-codex) WITH_CODEX=0; shift;;
  --no-copilot) WITH_COPILOT=0; shift;;
  --opencode) WITH_OPENCODE=1; shift;;
  --ponytail-mode) PONYTAIL_MODE="${2:?--ponytail-mode: нужен off|lite|full|ultra}"; shift 2;;
  *) echo "неизвестный аргумент: $1"; exit 1;;
esac; done
[ "$WITH_PONYTAIL" = 0 ] && [ -n "$PONYTAIL_MODE" ] && { echo "--no-ponytail и --ponytail-mode вместе не имеют смысла"; exit 1; }
case "$PONYTAIL_MODE" in ""|off|lite|full|ultra) ;; *) echo "--ponytail-mode: нужен off|lite|full|ultra"; exit 1;; esac

say(){ printf '\n== %s ==\n' "$1"; }
ok(){ printf '  [ok] %s\n' "$1"; }
warn(){ printf '  [!] %s\n' "$1"; }

TEAM_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SKILLS_DST="$HOME/.claude/skills"

say "1/6 Пререквизиты"
for c in git uv java claude rg; do
  if command -v "$c" >/dev/null 2>&1; then ok "$c"; else warn "$c не найден (доустанови)"; fi
done

say "2/6 Скиллы -> ~/.claude/skills"
mkdir -p "$SKILLS_DST"
# generic: доедет всё, что лежит в skills/ (1c-dev, 1c-analyst, 1c-metadata, будущие).
# Скилл перекладывается ЦЕЛИКОМ (удалённые upstream файлы не остаются), но references/local/
# — слой ЛОКАЛИЗАЦИИ (docs/SKILL_LOCALIZATION.md) — сохраняется.
found=0
for d in "$TEAM_DIR"/core/skills/*/; do
  [ -d "$d" ] || continue
  name="$(basename "$d")"
  dst="$SKILLS_DST/$name"
  if [ -d "$dst/references/local" ]; then
    keep="$(mktemp -d)"; cp -R "$dst/references/local" "$keep/"
    rm -rf "$dst"; cp -R "${d%/}" "$SKILLS_DST/"
    mkdir -p "$dst/references"; cp -R "$keep/local" "$dst/references/"; rm -rf "$keep"
  else
    rm -rf "$dst"; cp -R "${d%/}" "$SKILLS_DST/"
  fi
  ok "скилл $name"; found=1
done
[ "$found" = 1 ] || warn "в $TEAM_DIR/core/skills/ нет скиллов"

say "3/6 Каталог исходников 1С: $SRC_DIR"
mkdir -p "$SRC_DIR"
warn "Склонируй СВОИ репозитории конфигураций/расширений в $SRC_DIR (MCP подхватит их авто)."

say "4/6 Деплой MCP чтения кода"
cp "$TEAM_DIR/mcp/onec_mcp.py" "$SRC_DIR/onec_mcp.py"; ok "onec_mcp.py -> $SRC_DIR"
if [ -f "$SRC_DIR/erp_mcp.py" ]; then rm -f "$SRC_DIR/erp_mcp.py"; ok "удалён легаси erp_mcp.py"; fi

say "5/7 Сборка конфигов из core/ + профиль .mcp.json, CLAUDE.md, AGENTS.md -> $WORKDIR"
sh "$TEAM_DIR/build.sh" claude >/dev/null 2>&1 || warn "build.sh пропущен (проверь вручную)"
for file in .mcp.json CLAUDE.md AGENTS.md; do
  if [ ! "$TEAM_DIR/$file" -ef "$WORKDIR/$file" ]; then
    cp "$TEAM_DIR/$file" "$WORKDIR/$file"
  fi
done
if [ "$WITH_OPENCODE" = 1 ]; then
  opencode_plugin=".opencode/plugins/onec-toolkit.js"
  if [ ! "$TEAM_DIR/$opencode_plugin" -ef "$WORKDIR/$opencode_plugin" ]; then
    mkdir -p "$WORKDIR/.opencode/plugins"
    cp "$TEAM_DIR/adapters/opencode/onec-toolkit.js" "$WORKDIR/$opencode_plugin"
  fi
fi
ok "профиль + правила (AGENTS.md + CLAUDE.md, сгенерированы из core/)"
# Источник onec-code: local по умолчанию; central — если задан ONEC_MCP_URL и центр доступен (подключение — set_token, ниже).
if command -v uv >/dev/null 2>&1; then
  uv run "$TEAM_DIR/scripts/switch_source.py" --mode "${ONEC_MCP_MODE:-auto}" --workdir "$WORKDIR" && ok "switch_source (${ONEC_MCP_MODE:-auto})" || warn "switch_source пропущен"
else warn "uv не найден — switch_source пропущен (onec-code останется локальным)"; fi

say "6/8 Переменные окружения"
warn "Добавь в ~/.zshrc (или ~/.bashrc): export ONEC_SRC_DIR=\"$SRC_DIR\""
if [ "$WITH_OPENCODE" = 1 ]; then
  warn "Для хуков OpenCode из отдельного рабочего каталога: export ONEC_TOOLKIT_DIR=\"$TEAM_DIR\""
fi
warn "Все переменные и их назначение — в .env.example (скопируй в .env и заполни под контур). Полная таблица: docs/mcp-deploy-and-use.md."
warn "Для onec-metadata (bin/1c-meta, правки метаданных по SSH): опц. ONEC_1CV8_BIN и ONEC_REMOTE_WORKDIR; нужны ssh/scp/tar на машине."
warn "Центральный onec-code (если развёрнут в команде) — подключение одной командой (токен у тимлида): bash scripts/set_token.sh"

say "7/8 Платформа 1С и BSL-инструменты (поиск + скачивание свободных jar'ов)"
if command -v uv >/dev/null 2>&1; then
  uv run "$TEAM_DIR/scripts/detect_tools.py" --install && ok "detect_tools: платформа/BSL найдены/скачаны, env прописаны (мост BSL_LS_MCP — из mcp/bsl_ls_mcp.py)" || warn "detect_tools пропущен — запусти: uv run scripts/detect_tools.py --install"
else warn "uv не найден — позже: python scripts/detect_tools.py --install"; fi

say "8/8 Git: коммиты без соавторства Claude (commit-msg хук)"
if command -v uv >/dev/null 2>&1; then
  uv run "$TEAM_DIR/scripts/install_git_hooks.py" && ok "commit-msg хук поставлен" || warn "install_git_hooks пропущен — вручную: uv run scripts/install_git_hooks.py"
else warn "uv не найден — поставь хук вручную: python scripts/install_git_hooks.py"; fi

if [ "$WITH_PONYTAIL" = 1 ]; then
  say "Ponytail (режим ${PONYTAIL_MODE:-по профилю ${ONEC_ACTIVE_PROFILE:-нет, lite}}; только код, документы не сокращает; отключить: --no-ponytail)"
  if command -v uv >/dev/null 2>&1; then PY=(uv run); else PY=(python3); fi
  PT_ARGS=(--project "$WORKDIR"); [ -n "$PONYTAIL_MODE" ] && PT_ARGS+=(--mode "$PONYTAIL_MODE")
  "${PY[@]}" "$TEAM_DIR/scripts/ponytail_setup.py" "${PT_ARGS[@]}" || warn "ponytail_setup с ошибкой (не критично)"
fi

if command -v uv >/dev/null 2>&1; then PY=(uv run); else PY=(python3); fi
if [ "$WITH_DISCIPLINE" = 1 ]; then
  say "Дисциплина: не дать сказать «готово» без проверки (режим warn; AI_TOOLKIT_DISCIPLINE=off|warn|enforce; не ставить: --no-discipline; убрать: discipline_gate.py uninstall)"
  "${PY[@]}" "$TEAM_DIR/scripts/discipline_gate.py" install || warn "discipline_gate с ошибкой (не критично)"
fi

if [ "$WITH_CODEX" = 1 ]; then
  say "Codex для второго мнения (плагин + CLI; из РФ, РБ и других стран без OpenAI нужен VPN; не ставить: --no-codex)"
  "${PY[@]}" "$TEAM_DIR/scripts/codex_setup.py" || warn "codex_setup с ошибкой (не критично)"
fi
if [ "$WITH_COPILOT" = 1 ]; then
  say "M365 Copilot: второе мнение по умолчанию (браузер для адаптера; вход один раз; не ставить: --no-copilot)"
  "${PY[@]}" "$TEAM_DIR/scripts/copilot_setup.py" || warn "copilot_setup с ошибкой (не критично)"
fi

if [ "$(cd "$WORKDIR" && pwd -P)" = "$(cd "$TEAM_DIR" && pwd -P)" ]; then
  say "Наставник по работе с ИИ (один вопрос, по умолчанию выключен)"
  "${PY[@]}" "$TEAM_DIR/scripts/mentor.py" onboarding || true
else  # хук наставника лежит в папке набора; в чужой workdir он не попадает
  warn "Наставник по работе с ИИ работает в папке набора ($TEAM_DIR); включить там: /ai-mentor on"
fi

say "Готово. Ручные шаги"
cat <<EOF
[ ] Проставь версии под свою конфигурацию в core/skills/1c-dev/references/conventions-template.md (общие правила — в core/AGENTS.md).
[ ] Заполни core/skills/1c-dev/references/conventions-template.md под свой проект.
[ ] BSL-инструменты: detect_tools уже нашёл/скачал платформу/jar'ы и прописал env. Что [нет] — доложи и повтори uv run scripts/detect_tools.py (мост BSL_LS_MCP — из репо mcp/bsl_ls_mcp.py).
[ ] Git-идентичность площадки и токен push — см. docs/git.md.
[ ] Перезапусти Claude Code в $WORKDIR -> подтверди MCP.
[ ] Второе мнение (ревью другой моделью): python scripts/second_opinion.py status — покажет, что настроено и как получить недостающее (docs/WORKFLOW_GUARDS.md).
[ ] Self-test: спроси onec-code (find_object) — ответ по коду из $SRC_DIR (или из центра, если подключён).
EOF
