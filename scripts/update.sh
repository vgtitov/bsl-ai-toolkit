#!/usr/bin/env bash
# Обновление рабочего места ПОСЛЕ первичного onboard: git pull + доставка только отсутствующих скиллов
# в ~/.claude/skills. Повторный onboard НЕ нужен — он для первой установки.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SKILLS_DST="$HOME/.claude/skills"

echo "[1/3] git pull"
git -C "$REPO_ROOT" pull --ff-only

echo "[2/3] скиллы пакета -> ~/.claude/skills (только отсутствующие)"
copy_missing_skills() {
  local target="$1" d s dst
  if [ -L "$target" ] || [ -L "$(dirname "$target")" ]; then
    echo "  [!] Связанный каталог навыков не изменён: $target" >&2
    return 0
  fi
  mkdir -p "$target"
  for d in "$REPO_ROOT"/core/skills/*/; do
    [ -d "$d" ] || continue
    s="$(basename "$d")"
    dst="$target/$s"
    if [ -e "$dst" ] || [ -L "$dst" ]; then
      echo "  [=] $s: пропущен — существующий путь не изменён"
    else
      cp -R "${d%/}" "$dst"
      echo "  [ok] добавлен скилл $s"
    fi
  done
}
copy_missing_skills "$SKILLS_DST"

echo "[3/3] проверка .env (новые переменные из .env.example)"
if [ -f "$REPO_ROOT/.env" ]; then
  missing=$(comm -23 \
    <(grep -oE '^[A-Z0-9_]+=' "$REPO_ROOT/.env.example" | sort -u) \
    <(grep -oE '^[A-Z0-9_]+=' "$REPO_ROOT/.env" | sort -u) | tr -d '=' || true)
  if [ -n "$missing" ]; then
    echo "  [!] в .env.example появились переменные, которых нет в твоём .env:"
    echo "$missing" | sed 's/^/      /'
    echo "      (описание — в .env.example; пустые значения тоже допустимы)"
  else
    echo "  [ok] .env покрывает все переменные шаблона"
  fi
else
  echo "  [!] .env не найден — скопируй .env.example в .env и заполни"
fi

run_optional() {
  local label="$1"; shift
  if command -v uv >/dev/null 2>&1; then
    if ! uv run "$@"; then echo "  [!] $label не выполнен; повторите этот выбранный шаг явно" >&2; fi
  elif ! python3 "$@"; then
    echo "  [!] $label не выполнен; повторите этот выбранный шаг явно" >&2
  fi
}

if [ "${AI_TOOLKIT_ENABLE_OPTIONAL:-}" = 1 ]; then
  echo "[+] Выбранные optional-инструменты (отключение: AI_TOOLKIT_NO_* )"
  [ "${AI_TOOLKIT_NO_PONYTAIL:-}" = 1 ] || run_optional "Ponytail" "$REPO_ROOT/scripts/ponytail_setup.py"
  [ "${AI_TOOLKIT_NO_DISCIPLINE:-}" = 1 ] || run_optional "Дисциплина" "$REPO_ROOT/scripts/discipline_gate.py" install
  [ "${AI_TOOLKIT_NO_CODEX:-}" = 1 ] || run_optional "Codex" "$REPO_ROOT/scripts/codex_setup.py"
  [ "${AI_TOOLKIT_NO_COPILOT:-}" = 1 ] || run_optional "M365 Copilot" "$REPO_ROOT/scripts/copilot_setup.py"
fi

if [ "${AI_TOOLKIT_WITH_MENTOR:-}" = 1 ]; then
  echo "[+] Наставник по работе с ИИ (явно выбран)"
  run_optional "Наставник" "$REPO_ROOT/scripts/mentor.py" onboarding
fi

echo "Готово. Перезапусти Claude Code, чтобы подхватились обновлённые скиллы."
