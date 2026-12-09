#!/usr/bin/env bash
# Bootstrap окружения Claude Code для разработки 1С. Идемпотентный. Org-agnostic. macOS/Linux.
# Запуск:  bash onboard/onboard.sh   [--srcdir <путь>]
# Необязательно: --enable <central|data|ops|java-use|java-install|bsl-install|codex-review|copilot|ponytail|discipline|edt|git-hooks>
# --agent claude|codex — отчёт о выбранном клиенте; по умолчанию оба.
# Неинтерактивный запуск не спрашивает; --non-interactive также выключает меню в терминале.
# --probe-central разрешает TCP-проверку только при явном --enable central.
set -euo pipefail
WORKDIR="$(pwd)"; SRC_DIR="${ONEC_SRC_DIR:-$HOME/erp-src}"; PONYTAIL_MODE=""; WITH_DISCIPLINE=0; WITH_OPENCODE=0
WITH_PONYTAIL=0; WITH_CODEX=0; WITH_COPILOT=0; WITH_BSL_INSTALL=0; WITH_MENTOR=0; WITH_GIT_HOOKS=0
AGENT=auto; NO_PONYTAIL=0; NO_CODEX=0; NO_COPILOT=0; NO_DISCIPLINE=0; MENU=1; NON_INTERACTIVE=0; PROBE=0; SELECTED=(); DECLINED=()
while [ $# -gt 0 ]; do case "$1" in
  --srcdir) SRC_DIR="$2"; shift 2;;
  --workdir) WORKDIR="$2"; shift 2;;
  --agent) AGENT="${2:?--agent: нужен claude|codex|auto}"; shift 2;;
  --enable) SELECTED+=("${2:?--enable: нужна опция}"); MENU=0; shift 2;;
  --decline) DECLINED+=("${2:?--decline: нужна группа}"); MENU=0; shift 2;;
  --non-interactive) NON_INTERACTIVE=1; MENU=0; shift;;
  --probe-central) PROBE=1; MENU=0; shift;;
  --no-ponytail) NO_PONYTAIL=1; MENU=0; shift;;
  --no-discipline) NO_DISCIPLINE=1; shift;;
  --no-codex) NO_CODEX=1; MENU=0; shift;;
  --no-copilot) NO_COPILOT=1; MENU=0; shift;;
  --opencode) WITH_OPENCODE=1; shift;;
  --with-mentor) WITH_MENTOR=1; shift;;
  --ponytail-mode) PONYTAIL_MODE="${2:?--ponytail-mode: нужен off|lite|full|ultra}"; MENU=0; shift 2;;
  *) echo "неизвестный аргумент: $1"; exit 1;;
esac; done
[ "$NO_PONYTAIL" = 1 ] && [ -n "$PONYTAIL_MODE" ] && { echo "--no-ponytail и --ponytail-mode вместе не имеют смысла"; exit 1; }
case "$AGENT" in auto|claude|codex) ;; *) echo "--agent: нужен claude|codex|auto"; exit 1;; esac
case "$PONYTAIL_MODE" in ""|off|lite|full|ultra) ;; *) echo "--ponytail-mode: нужен off|lite|full|ultra"; exit 1;; esac
[ -z "$PONYTAIL_MODE" ] || WITH_PONYTAIL=1

say(){ printf '\n== %s ==\n' "$1"; }
ok(){ printf '  [ok] %s\n' "$1"; }
warn(){ printf '  [!] %s\n' "$1"; }

TEAM_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SKILLS_DST="$HOME/.claude/skills"

if command -v python3 >/dev/null 2>&1; then PYTHON=python3
elif command -v python >/dev/null 2>&1; then PYTHON=python
else warn "Python не найден; сначала установи Python ≥ 3.11"; exit 1; fi
if [ "$MENU" = 1 ] && [ -t 0 ] && [ -t 2 ]; then
  while IFS= read -r item; do SELECTED+=("$item"); done < <("$PYTHON" "$TEAM_DIR/scripts/onboard_integrations.py" --workdir "$WORKDIR" --menu-only)
fi
PROFILE_ARGS=(--workdir "$WORKDIR")
for item in ${SELECTED[@]+"${SELECTED[@]}"}; do
  PROFILE_ARGS+=(--enable "$item")
  case "$item" in
    ponytail) WITH_PONYTAIL=1;; codex-review) WITH_CODEX=1;; copilot) WITH_COPILOT=1;; bsl-install) WITH_BSL_INSTALL=1;; discipline) WITH_DISCIPLINE=1;; git-hooks) WITH_GIT_HOOKS=1;;
  esac
done
for item in ${DECLINED[@]+"${DECLINED[@]}"}; do PROFILE_ARGS+=(--decline "$item"); done
[ "$PROBE" = 0 ] || PROFILE_ARGS+=(--probe-central)
[ "$NO_PONYTAIL" = 0 ] || WITH_PONYTAIL=0
[ "$NO_CODEX" = 0 ] || WITH_CODEX=0
[ "$NO_COPILOT" = 0 ] || WITH_COPILOT=0
[ "$NO_DISCIPLINE" = 0 ] || WITH_DISCIPLINE=0
say "Локальные инструменты и дополнительные подключения"
ONEC_SRC_DIR="$SRC_DIR" "$PYTHON" "$TEAM_DIR/scripts/onboard_integrations.py" "${PROFILE_ARGS[@]}"

copy_missing_skills() {
  local target="$1" d name dst
  if [ -L "$target" ] || [ -L "$(dirname "$target")" ]; then
    warn "Связанный каталог навыков не изменён"
    return 0
  fi
  mkdir -p "$target"
  for d in "$TEAM_DIR"/core/skills/*/; do
    [ -d "$d" ] || continue
    name="$(basename "$d")"
    dst="$target/$name"
    if [ ! -e "$dst" ] && [ ! -L "$dst" ]; then
      cp -R "${d%/}" "$dst"
      ok "добавлен скилл $name"
    fi
  done
}

say "Навыки: установка только отсутствующих, существующее сохраняется"
copy_missing_skills "$SKILLS_DST"
if command -v codex >/dev/null 2>&1; then
  copy_missing_skills "$WORKDIR/.agents/skills"
fi

say "Каталог исходников 1С: $SRC_DIR"
mkdir -p "$SRC_DIR"
ok "Выгрузки для локального поиска можно положить сюда, когда они понадобятся."

say "4/6 Деплой MCP чтения кода"
if [ ! -e "$SRC_DIR/onec_mcp.py" ] && [ ! -L "$SRC_DIR/onec_mcp.py" ]; then
  cp "$TEAM_DIR/mcp/onec_mcp.py" "$SRC_DIR/onec_mcp.py"; ok "onec_mcp.py -> $SRC_DIR"
else
  ok "существующий onec_mcp.py оставлен без изменений"
fi

say "Правила для Claude и Codex -> $WORKDIR"
if [ ! -e "$WORKDIR/AGENTS.md" ] && [ ! -L "$WORKDIR/AGENTS.md" ]; then
  cp "$TEAM_DIR/core/AGENTS.md" "$WORKDIR/AGENTS.md"
fi
if [ ! -e "$WORKDIR/CLAUDE.md" ] && [ ! -L "$WORKDIR/CLAUDE.md" ]; then
  cp "$TEAM_DIR/CLAUDE.md" "$WORKDIR/CLAUDE.md"
fi
if [ "$WITH_OPENCODE" = 1 ]; then
  opencode_plugin=".opencode/plugins/onec-toolkit.js"
  if [ ! "$TEAM_DIR/$opencode_plugin" -ef "$WORKDIR/$opencode_plugin" ]; then
    mkdir -p "$WORKDIR/.opencode/plugins"
    cp "$TEAM_DIR/adapters/opencode/onec-toolkit.js" "$WORKDIR/$opencode_plugin"
  fi
fi
say "6/8 Переменные окружения"
warn "Добавь в ~/.zshrc (или ~/.bashrc): export ONEC_SRC_DIR=\"$SRC_DIR\""
warn "Для хуков из отдельного рабочего каталога: export ONEC_TOOLKIT_DIR=\"$TEAM_DIR\""
warn "Все переменные и их назначение — в .env.example (скопируй в .env и заполни под контур). Полная таблица: docs/mcp-deploy-and-use.md."
warn "Для onec-metadata (bin/1c-meta, правки метаданных по SSH): опц. ONEC_1CV8_BIN и ONEC_REMOTE_WORKDIR; нужны ssh/scp/tar на машине."
if [ "$WITH_BSL_INSTALL" = 1 ]; then
  say "Загрузка выбранных свободных инструментов BSL"
  "$PYTHON" "$TEAM_DIR/scripts/detect_tools.py" --install || warn "detect_tools завершился с ошибкой"
fi

if [ "$WITH_GIT_HOOKS" = 1 ]; then
  say "Установка выбранных глобальных Git-хуков"
  "$PYTHON" "$TEAM_DIR/scripts/install_git_hooks.py" || warn "install_git_hooks завершился с ошибкой"
fi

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

# The mentor preference is personal, not tied to the integration menu or a workdir.
if [ "$NON_INTERACTIVE" = 0 ] && { [ -t 0 ] || [ "$WITH_MENTOR" = 1 ]; }; then
  "$PYTHON" "$TEAM_DIR/scripts/mentor.py" onboarding || warn "Не удалось показать вопрос о наставнике"
fi

say "Готовность целевого каталога (не запуск клиентов)"
READINESS_ARGS=(--readiness --workdir "$WORKDIR" --agent "$AGENT")
[ "$WITH_GIT_HOOKS" = 0 ] || READINESS_ARGS+=(--expect git-hooks)
[ "$WITH_DISCIPLINE" = 0 ] || READINESS_ARGS+=(--expect discipline)
[ "$WITH_CODEX" = 0 ] || READINESS_ARGS+=(--expect codex-review)
"$PYTHON" "$TEAM_DIR/scripts/doctor.py" "${READINESS_ARGS[@]}" || warn "Статический отчёт не получен; установка не доказывает готовность клиента."

say "Ручные шаги"
cat <<EOF
[ ] Проставь версии под свою конфигурацию в core/skills/1c-dev/references/conventions-template.md (общие правила — в core/AGENTS.md).
[ ] Перезапусти свой агент в $WORKDIR. В Claude подтверди профиль MCP; в Codex проверь правила, а MCP подключай отдельно.
[ ] Проверь find_object по локальным исходникам. Сетевой MCP проверяй только после согласия.
EOF

if [ "$WITH_CODEX" = 1 ] || [ "$WITH_COPILOT" = 1 ]; then
  ok "Выбранное второе мнение: python scripts/second_opinion.py status"
fi
