# Адаптеры под разные AI-агенты

Тонкие адаптеры поверх `core/` (единый источник истины). Claude Code — эталон, остальные — маппинг путей/ключей.
Генерация: `sh build.sh` (использует rulesync, если установлен; иначе минимальный фолбэк симлинками).

| Агент | Файл правил | MCP-конфиг (ключ) | Статус |
|---|---|---|---|
| **claude** | `CLAUDE.md` (`@AGENTS.md` + спец) | `.mcp.json` (`mcpServers`) | ✅ эталон (полный) |
| **codex** | `AGENTS.md` (нативно) | `~/.codex/config.toml` (TOML) | ✅ фолбэк (AGENTS.md) |
| **opencode** | `AGENTS.md` и `SKILL.md` | `.opencode/plugins/onec-toolkit.js` читает профиль MCP | Правила, навыки, MCP, хуки |
| **gemini** | `GEMINI.md` → AGENTS.md | `.gemini/settings.json` (`mcpServers`) | ✅ фолбэк (симлинк) |
| **cursor** | `.cursor/rules/*.mdc` | `.cursor/mcp.json` (`mcpServers`) | ⚙️ через rulesync |
| **copilot** | `.github/copilot-instructions.md` | `.vscode/mcp.json` (**`servers`**) | ⚙️ через rulesync |
| **cline** | `.clinerules/` | `cline_mcp_settings.json` | ⚙️ через rulesync |
| **windsurf** | `.windsurf/rules/*.md` | `~/.codeium/windsurf/mcp_config.json` | ⚙️ ручной адаптер |
| **aider** | `CONVENTIONS.md` + `.aider.conf.yml` (`read: AGENTS.md`) | — | ⚙️ ручной адаптер |
| **kiro** | Steering-доки (`.kiro/steering/*.md`) | MCP из коробки (`.kiro` / Preferences) | ⚙️ ручной адаптер (правила → steering) |
| **roo (Roo Code)** | Custom rules / `.roo` | MCP-настройки Roo | ⚙️ ручной адаптер |

Kiro (агентская IDE со встроенным Spec-Driven подходом) и Roo Code читают правила из своих rules/steering-файлов и
поддерживают MCP — значит наш `AGENTS.md` (как steering/правила) плюс профиль MCP подключаются к ним так же, как к
остальным. Любой агент, который умеет читать правила и MCP, работает с toolkit; Claude Code — эталон.

Три оси переносимости: **AGENTS.md** (правила) + **SKILL.md** (навыки) + **MCP** (инструменты).
Claude Code НЕ читает AGENTS.md нативно → связка через `@AGENTS.md` в `CLAUDE.md`.

## OpenCode

Поддерживается плагин API OpenCode 1.x, проверяемая версия CLI — 1.19.6. Собери `sh build.sh opencode`
или `.\build.ps1 opencode` и запусти `opencode` из клона Toolkit. Для отдельного каталога подключи адаптер
командой `bash onboard/onboard.sh --workdir <каталог> --opencode` или
`.\onboard\onboard.ps1 -WorkDir <каталог> -OpenCode`. Онборд копирует конфигурацию адаптера.
Установка CLI OpenCode выполняется отдельно, если ты решил им пользоваться.
Запускай из окружения с переменными профиля. `opencode debug skill` показывает навыки, `opencode mcp list`
показывает статус серверов. Выбор провайдера и вход выполняются средствами OpenCode.
Модель внешнего провайдера с обезличиванием запросов (OpenCode и Claude Code): [шлюз](../docs/LLM_GATEWAY.md).

Адаптер читает активный `.mcp.json`, а при его отсутствии — `core/mcp/servers.json`. Поддерживаются stdio, HTTP
и SSE, включая заголовки и шаблоны `${VAR}` / `${VAR:-default}`. Сервер с незаданной обязательной переменной
выключается. Явные параметры в `opencode.json(c)` имеют приоритет. Токены оставляй в окружении.
Для отдельного каталога заданный `ONEC_TOOLKIT_DIR` указывает на скрипты Toolkit.

Плагин показывает подсказки свежести и ментора, вызывает общий pre-tool guard для Bash/Read/Grep
и общий post-tool guard для правок BSL, EDT и прав. Git-хуки выполняются через Git во всех агентах.
Смоук установленного адаптера и матрицу запуска проверяй при изменениях в интерфейсах.
Claude Code UI-плагины, пользовательские Stop-хуки и их разрешения настраиваются отдельно в каждом агенте.

## Провайдеры LLM (важно для РФ / санкций)
Toolkit **agent-agnostic и provider-agnostic** — он не привязан к конкретной модели/провайдеру. Практика 2026:
- **Claude Code** (Anthropic, Sonnet 4.5 — лучший по BSL) и **Cursor** — основные агенты.
- Доступ из РФ ограничен (`unsupported_region`): подключение через **прокси-обёртку Anthropic API** / **RU-VDS с оплатой
  в рублях + свой прокси** / VPN на роутере (XRay/VLESS). Настройку прокси задаёшь на уровне окружения агента (env),
  toolkit её не диктует.
- Отечественные (**GigaChat**, **YandexGPT**) и китайские (DeepSeek/Qwen self-host) — как fallback; по кодингу BSL пока
  заметно слабее. Toolkit с ними работает, если агент/IDE их поддерживает.

Детали окружения и доступа — `docs/AI_INSTALL_GUIDE.md` и `docs/ACCESS_SETUP.md`.

## Как добавить нового агента
1. Убедись, что правила есть в `core/AGENTS.md`, навыки в `core/skills/`, инструменты в `core/mcp/servers.json`.
2. Добавь ветку в `build.sh` (маппинг файла правил + формата MCP-конфига) или запись в `.rulesync/`.
3. Положи агент-специфику (если есть) в `adapters/<agent>/`. Не форкай ядро — только маппинг.
4. Прогони `sh build.sh <agent>` и проверь, что агент видит правила/скиллы/MCP.
