# bsl-ai-toolkit — ИИ-агент пишет на 1С по реальному коду, а не по памяти

[![CI](https://github.com/vgtitov/bsl-ai-toolkit/actions/workflows/tests.yml/badge.svg)](https://github.com/vgtitov/bsl-ai-toolkit/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-00B9BF.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)

*AI agent toolkit for 1C:Enterprise 8.3 (BSL) development. MIT. Documentation is in Russian.*

Набор **правил, скиллов и MCP-серверов** для разработки на **1С:Предприятие 8.3 (BSL)** с ИИ-агентом. Агент ищет по
коду вашей конфигурации и расширений, получает диагностики BSL Language Server после каждой правки и меняет метаданные
(формы, СКД, реквизиты) детерминированным движком с проверкой в тестовой базе. Эталонная реализация — Claude Code;
OpenCode, Cursor, Copilot, Gemini CLI, Codex, Cline, Windsurf и Aider подключаются адаптерами из общего ядра. Лицензия MIT,
привязки к конкретной организации нет.

## Быстрый старт
```bash
git clone https://github.com/vgtitov/bsl-ai-toolkit && cd bsl-ai-toolkit
bash onboard/onboard.sh          # macOS/Linux; исходники 1С — из ONEC_SRC_DIR или --srcdir <путь>
```
```powershell
git clone https://github.com/vgtitov/bsl-ai-toolkit ; cd bsl-ai-toolkit
.\onboard\onboard.ps1            # Windows; исходники 1С — из ONEC_SRC_DIR или -SrcDir <путь>
```
**Понадобится:** `git`, `uv`, `java`, `rg`, Claude Code (или другой агент — `sh build.sh <agent>`, на Windows `build.ps1`,
см. `adapters/README.md`) и выгрузка вашей конфигурации в файлы (EDT или Конфигуратор-XML). onboard сам проверит
пререквизиты, разложит скиллы, профиль `.mcp.json` и правила, задаст env, поставит git-хуки и сделает самотест. Дальше
перезапусти агента и подтверди MCP-серверы; здоровье окружения — `python scripts/doctor.py`.

> **Безопасность.** Правки метаданных проверяются только в ТЕСТ-базе. Доступ к данным живой базы (`onec-data`) —
> read-only под исследуемым пользователем, с маскированием ПДн. Пути и креды — через переменные окружения: не в
> репозиторий и не в чат с агентом. Подробнее — [SECURITY.md](SECURITY.md).

> **Пусть настроит сам агент.** Можно не настраивать руками — дай ИИ-агенту готовый промпт из
> [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md), и он развернёт окружение сам (человеку — только склонировать свои
> 1С-исходники, ввести секреты и опубликовать тест-базу).

- **Установка инструментов ИИ (гайд + грабли)** — [docs/AI_INSTALL_GUIDE.md](docs/AI_INSTALL_GUIDE.md).
- **Версионирование и обновление** — [docs/AI_UPDATE.md](docs/AI_UPDATE.md) (ядро пинится semver-тегом; ИИ обновляется сам).

> **Три оси переносимости:** **AGENTS.md** (правила) + **SKILL.md** (навыки) + **MCP** (инструменты); остальные агенты
> подключаются минимальной адаптацией из общего ядра (`core/`) — см. `adapters/`. Не 1С-Битрикс (это CMS на PHP —
> [отдельный toolkit](https://github.com/vgtitov/bitrix-ai-toolkit)).

## Идея
Вся RU-сцена AI-разработки 1С («вайб-кодинг», агенты в EDT/Cursor) упирается в одно: **модель галлюцинирует детали 1С** —
выдумывает методы, путает фасады (менеджер/объект/выборка), не знает состав типовой и режим совместимости; а формы/СКД/
метаданные считаются «последним рубежом» генерации и обходятся вручную. Рычаг toolkit — **проверяемость через инструменты**:
- **`onec-code`** — поиск по реальному коду конфигурации и расширения (оба слоя контура), а не по памяти;
- **`bsl-ls`** — диагностики BSL Language Server после каждой правки;
- **`onec_metadata`** — детерминированная **byte-perfect** правка метаданных (Конфигуратор-XML + EDT `.mdo`/`.dcs`) с
  **round-trip verify** (загрузка в ТЕСТ-базу платформой + повторная выгрузка = ровно целевой дифф). Это закрывает тот самый
  «последний рубеж», который остальные обходят. Оформление управляемых форм (`1c-meta form set-style`, `form lint`) —
  в свойствах формы, порядок свойств выведен из корпуса реальных форм (`scripts/learn_*_form_*.py`). Объект целиком
  (`1c-meta object add|adopt|delete`) — по эталону, снятому у самого EDT (`scripts/learn_object_templates.py`);
- **`onec-ops`** — эксплуатация и производительность (ТЖ, план запроса, APDEX, Zabbix/Prometheus): agentic SWE, а не только кодинг;
- **`onec-data`** — доступ к данным живой ИБ read-only под исследуемым пользователем (честный RLS, маскирование ПДн).

Артефакты (ЧТЗ → тех-проект) превращаются в упорядоченные атомарные задачи и проверенный код. Ниша одной фразой:
**детерминированный, проверяемый и безопасный контур AI-разработки 1С поверх EDT/git — с byte-perfect метаданными и
эксплуатацией, agent-agnostic (в т.ч. под ограниченный доступ к LLM).**

## Что ещё ставит онбординг
Рядом с инструментами набор подключает четыре необязательных помощника. Каждый отключается флагом, подробности в [docs/WORKFLOW_GUARDS.md](docs/WORKFLOW_GUARDS.md).

| Помощник | Что делает | Отключить |
|---|---|---|
| Лестница «сначала проверь, что уже есть» ([Ponytail](https://github.com/DietrichGebert/ponytail), MIT) | агент ищет готовое в типовой, БСП и проекте до того, как писать код; документы не сокращает | `--no-ponytail` |
| Лестница решения для аналитика | сначала ответ без разработки, потом типовое, потом минимальная доработка | правило в скилле `1c-analyst` |
| Stop-хук дисциплины | не даёт закончить ход «на словах»: код без проверки, обещание без действия | `--no-discipline` |
| Второе мнение | ревью и проверку решений делает модель другого семейства (M365 Copilot по умолчанию, Codex для важного) | `--no-copilot`, `--no-codex` |

## Стандарты и жизненный цикл разработки

Toolkit поддерживает **SDLC (Software Development Life Cycle)** — жизненный цикл разработки ПО.
Постановка опирается на **SDD (Specification-Driven Development)**: сначала ЧТЗ (частное техническое задание)
с критериями, затем техпроект и проверка результата. Это набор практик и проверок для 1С, а не замена процессу
команды или заявление о сертификации.

В [карте методологий](docs/METHODOLOGY_MAP.md#6-сопоставление-с-руководствами-сбера-по-агентной-разработке)
показано, какие практики **Agentic Software Engineering** и руководств Сбера **AI-Disrupt PDLC**
(Product Development Lifecycle) и **AI PSLC** (Product Service Lifecycle) уже имеют инструменты в Toolkit,
а что требует отдельного процесса. Термины: **BSL** — Business Scripting Language (встроенный язык 1С),
**EDT** — Enterprise Development Tools, **MCP** — Model Context Protocol, **CI** — Continuous Integration
(непрерывная интеграция), **PR/MR** — Pull Request / Merge Request (запрос на слияние),
**SemVer** — Semantic Versioning (семантическое версионирование).

| Этап | Что есть в Toolkit | Что решает команда |
|---|---|---|
| Постановка | [Шаблоны issue](.github/ISSUE_TEMPLATE/) для запроса, дефекта и плана; [ЧТЗ с критериями приёмки](docs/METHODOLOGY_MAP.md) | Уточняет задачу, согласует критерии и приоритет |
| Проектирование | [Техпроект и сверка по реальному коду](core/skills/1c-dev/references/dev-workflow.md): контракты, повторное использование, декомпозиция | Принимает архитектурные решения и заполняет пробелы постановки |
| Реализация | [Рабочий цикл BSL/EDT](core/skills/1c-dev/references/dev-workflow.md), [карта поддерживаемых правок метаданных](onec_metadata/COVERAGE_MAP.md) и [хуки](docs/WORKFLOW_GUARDS.md) | Проверяет результат в IDE; правки вне карты покрытия делает вручную |
| Ревью и тесты | [Первый проход ревью](docs/MR_REVIEW.md), [CI репозитория](.github/workflows/tests.yml) и [лестница проверок 1С](docs/testing-ladder.md) | Ревьюер решает о слиянии; нативные проверки идут отдельно на тестовой базе, не в публичном CI |
| Выпуск и обновление | [Релиз по SemVer](docs/RELEASING.md): guard и повторная проверка в CI; [обновление по пину](docs/AI_UPDATE.md) | Подтверждает релиз и отправляет тег; потребитель отдельно принимает обновление |
| Обратная связь и исправление | [Регламент issue](docs/ISSUES_AND_PRS.md): воспроизведение тестом, отдельный PR и ссылка на выпущенную версию | Разбирает обратную связь и подтверждает закрытие по результату |

Для BSL в ядре есть [справочник разработки](core/skills/1c-dev/references/code-standards.md), опирающийся на
[стандарты фирмы «1С»](https://its.1c.ru/db/v8std), и выборочные проверки BSL LS и хуков. Официальное расширение
[1С:Стандарты разработки V8](https://github.com/1C-Company/v8-code-style) относится к EDT; Toolkit его не
заменяет, а прохождение своих проверок не доказывает соблюдение всех стандартов.

## Чем отличается от соседей
| | Что даёт | Наш акцент |
|---|---|---|
| `comol/ai_rules_1c`, `cursor_rules_1c` | правила/rules для LLM | у нас правила + **исполнение через MCP на реальном коде**, а не только текст-инструкции |
| `Nikolay-Shirokov/cc-1c-skills` | скиллы Claude Code для 1С | у нас скиллы **+ движок метаданных + эксплуатация + мульти-агент** |
| `1c-syntax/bsl-language-server` | синтаксис/диагностики | используем как инструмент (`bsl-ls`), добавляем контекст кода/данных |

Главное отличие: **byte-perfect правка метаданных с round-trip-проверкой в ТЕСТ-базе** (формы, СКД, реквизиты).
Сравнение сделано по описаниям проектов на 05.10.2026, а не по их коду.

## Состав
```
bsl-ai-toolkit/
├── core/                       # ЕДИНЫЙ ИСТОЧНИК ИСТИНЫ (общий для всех AI-агентов)
│   ├── AGENTS.md               # правила (спроси-инструмент, слои контура, гейт метаданных, производительность, безопасность)
│   ├── skills/                 # SKILL.md × 8: 1c-dev · 1c-analyst · 1c-metadata · 1c-admin-devops · 1c-dba · 1c-expert · 1c-tester · 1c-estimation
│   └── mcp/servers.json        # профиль MCP: onec-code · bsl-ls · onec-ops · onec-data (пути/креды через env)
├── adapters/                   # тонкие адаптеры под агентов (claude — эталон; codex/gemini — фолбэк; cursor/copilot/… — rulesync)
│   ├── claude/                 #   CLAUDE.md (@AGENTS.md) + settings.json (хуки bsl_guard, pretool_guard)
│   └── README.md               #   матрица «агент → файл правил → MCP-конфиг» + провайдеры LLM (РФ/санкции)
├── build.sh                    # генерация из core/: CLAUDE.md · AGENTS.md · GEMINI.md · .mcp.json · .claude/  (закоммичены)
├── onec_metadata/              # ОС-независимый движок правок метаданных (Конфигуратор-XML + EDT .mdo/.dcs), byte-perfect
│   └── formats/ · ops/ · apply/ · catalog.py    #  apply-слой (ssh/scp/tar или локально) + round-trip verify в ТЕСТ-базе
├── bin/1c-meta                 # headless CLI движка (detect/template/scd/attr/child/form/object)
├── mcp/                        # реализации MCP: onec_mcp.py · bsl_ls_mcp.py · onec_ops_mcp.py · onec_data_mcp.py
├── extensions/ai_debug/        # расширение 1С для onec-data: HTTP-сервис (read-only под пользователем, privileged за гейтом)
├── config/                     # layers.example.toml (слои/scope) · contours.example.md (карта баз для 1c-analyst)
├── server/                     # серверная часть (центральный onec-code по HTTP за auth — для команды)
├── scripts/                    # bsl_guard.py (детектор «запрос в цикле») · git-hooks · switch_source · detect_tools · doctor
├── onboard/                    # идемпотентный bootstrap (onboard.sh/.ps1/.cmd)
├── tests/                      # pytest (движок метаданных, guard, onec-data, smoke) — 500+ тестов
└── docs/                       # AI_INSTALL_GUIDE · AI_UPDATE · data-access-architecture · testing-ladder · connect · …
```
Сгенерированные из `core/` файлы (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.mcp.json`, `.claude/`) закоммичены, чтобы
репозиторий работал сразу после клона. Правь `core/` → пересобирай `sh build.sh` (не редактируй сгенерированное вручную).

## Версии платформы 1С и форматы форм

Основная проверенная линия — **8.3.27**. Нативная проверка означает запуск той же сборки платформы
в файловой тестовой базе, а не только прохождение Python-тестов на выгрузке.

| Платформа / формат | Что подтверждено и где граница |
|---|---|
| **8.3.27.1606 и 8.3.27.2214** | На одной синтетической конфигурации пройдены загрузка исходников, обновление тестовой базы, `CheckConfig` и обратная выгрузка. Это не сертификат для всех конфигураций, сборок и режимов совместимости. |
| **8.3.24.1467, обычная форма** | Отдельный стенд: один обычный бинарный `Form.bin` загрузился и выгрузился без изменения байтов, `CheckConfig` прошёл. Визуальный запуск обычного клиента не подтверждён. Редактор модуля и макета обычной формы в основной ветке не поставляется. |
| **8.3.10 / .12 / .14 / .16 / .17 / .18 / .21; 8.5; 1С:Фреш** | Нативная поддержка Toolkit на этих линиях и в сервисе не подтверждена. Для 1С:Фреш нужны точные сборка, режим совместимости и отдельная проверка целевого контура. |
| **Управляемые формы, Конфигуратор** | Текстовый `Form.xml`. CLI (Command Line Interface) редактирует реквизиты, поля, оформление и поддержанную структуру. Границы: [карта операций](onec_metadata/COVERAGE_MAP.md#формы-все-объекты-у-кого-есть-формы--блок-p4). |
| **Управляемые формы, 1C:EDT** | `.form` для форм, `.mdo` для метаданных, `.dcs` для СКД (системы компоновки данных). CLI поддерживает реквизиты, поля, оформление и проверки форм; для части структурных операций нужен [опциональный EDT MCP](docs/EDT_SETUP.md). Это не полное равенство с CLI Конфигуратора. |
| **Обычные формы, Конфигуратор** | Бинарный `Form.bin` не является управляемым `Form.xml`. Создание и визуальная правка выполняются в штатном редакторе Конфигуратора; команды текстового движка не дают такой поддержки. |

Версию платформы и режим совместимости фиксируйте отдельно (`onec_metadata/version_info.py`).
Выгружайте и загружайте на целевой сборке: совместимость форматов между версиями не предполагается.

## Кросс-платформенность (реально проверено)
Переносимость — по обеим осям: **любой AI-агент** и **любая ОС разработчика**.

| Компонент | macOS | Linux | Windows |
|---|---|---|---|
| Движок метаданных `onec_metadata`, MCP, `scripts/*` | ✅ Python | ✅ Python | ✅ Python |
| Сборка конфигов | `sh build.sh` | `sh build.sh` | `build.ps1` (нативно) или `sh build.sh` (Git Bash) |
| Онбординг | `onboard/onboard.sh` | `onboard/onboard.sh` | `onboard/onboard.ps1` (+ `.cmd`) |
| Apply-слой (правки в тест-базу) | `ssh`/`scp`/`tar` или локальный runner | то же | то же (ssh/tar есть в Win10+) или локальный runner |
| Git-хуки (`commit-msg`, `pre-commit`) | ✅ | ✅ | ✅ (Git for Windows) |

Движок — **чистый Python** (без ОС-зависимостей); apply-слой использует `ssh`/`scp`/`tar` (есть во всех трёх ОС) или
**локальный runner** без SSH (если платформа на своей машине). Генерируемые агент-конфиги (`CLAUDE.md`, `AGENTS.md`,
`GEMINI.md`, `.claude/`) закоммичены → на любой ОС репозиторий работает сразу после клона. Единственная Windows-специфика —
сам СЕРВЕР 1С, к которому идёт удалённое применение; на машине разработчика ОС значения не имеет.

## Ключевые принципы (методология)
- **Спроси инструмент, не угадывай** — сигнатуры/поведение только по коду (`onec-code`) и справке платформы/БСП, не по
  памяти. После правки — `bsl-ls`. Механизм без сверки помечать `[проверить]`, не «верно».
- **Слои контура** — конфигурация (типовая, read-only) + расширение; искать в ОБОИХ, править в расширение.
- **Гейт метаданных** — структурные правки только через `onec_metadata` под round-trip + scope-границей; каскадный
  деструктив (переименование/удаление) — человек в 1C:EDT.
- **Рабочий цикл (6 шагов):** понять и сверить → атомарные задачи [Разработчик/IDE]|[AI/код] → инструкции по не-коду →
  код (reuse-first БСП, производительно, по стандартам `v8-code-style`) → проверки/тесты → передача пакетом.
- **Безопасность/комплаенс** — секреты и ПДн в модель не передаются; данные ИБ — read-only под пользователем с маскированием.

## Поддерживаемые агенты и провайдеры
Toolkit **agent-agnostic и provider-agnostic**. Основные агенты — **Claude Code** (Sonnet 4.5 — лучший по BSL) и **Cursor**;
плюс **OpenCode, Codex, Gemini CLI, Copilot, Cline, Windsurf, Aider, Kiro, Roo Code** через `adapters/` + `build.sh`.
[Подключение OpenCode](adapters/README.md#opencode). Правило простое:
любой агент, который читает правила (в стиле AGENTS.md / steering) и поддерживает MCP, работает с toolkit. Доступ к LLM из РФ ограничен
(`unsupported_region`) — подключение через прокси-обёртку API / RU-VDS + свой прокси / VPN на роутере; отечественные
(GigaChat, YandexGPT) и self-host китайских — как fallback. Toolkit не диктует провайдера — настройку доступа задаёшь на
уровне окружения агента. Подробнее — `adapters/README.md`, `docs/ACCESS_SETUP.md`.

## С чем работает — среды, форматы, хранение
Toolkit не привязан к одной среде разработки или способу хранения кода. Он работает с тем, как у вас уже устроено.

| Среда / формат | Поддержка |
|---|---|
| **1C:EDT** | да, основной формат исходников (`.mdo`/`.dcs`), правки метаданных и код прямо в проекте EDT; опционально — MCP-плагин для живого доступа к рабочему пространству EDT (см. `docs/EDT_SETUP.md`) |
| **Конфигуратор** | да, формат выгрузки в XML; пакетный режим Конфигуратора используется для загрузки, проверки и сборки |
| **Хранилище конфигураций** | да, через выгрузку в файлы: выгружаете конфигурацию в исходники, работаете, загружаете обратно |
| **Основная (типовая) конфигурация** | да, только для чтения, поиск ведётся по ней и по расширению одновременно |
| **Расширения** | да, это основной слой правок; сборка и разбор расширения как `.cfe` |
| **Внешние обработки и отчёты** | да, `.epf`/`.erf` в обе стороны: исходники ↔ бинарник |
| **git** | да, исходники EDT в git, работа по веткам, ревью через запрос на слияние |
| **Файловая база** | да, в том числе без публикации на веб-сервере — через автономный сервер (см. `docs/TOOLS.md`) |

Правки метаданных работают в обоих форматах (Конфигуратор-XML и EDT), byte-perfect, с проверкой в тестовой базе.
Способ хранения (git, Хранилище) на это не влияет: движок работает с файлами исходников, а как они попали на диск, ему
не важно.

## Интеграции и коннекторы (уже в комплекте)
Toolkit — не только про код: смежные системы SDLC/эксплуатации уже подключаемы, агент работает с ними напрямую.

| Система | Что даёт | Как |
|---|---|---|
| **Jira** | чтение задач, поиск по JQL, комментарии | `scripts/atlassian.py jira issue/search` (токен read-only) |
| **Confluence** | чтение страниц/дерева, поиск, **публикация** `md → страница` | `scripts/atlassian.py conf page/tree/search/publish` |
| **Zabbix** | APDEX → trapper-items (`1c.apdex[...]`), метрики/проблемы/дашборды, perf-отчёт и diff | `scripts/apdex_to_zabbix.py`, `scripts/zabbix_perf.py`, MCP `onec-ops` (Zabbix API) |
| **Kafka / Schema Registry** | версии схемы топика и что менялось; одно сообщение (байты или запись AKHQ) против схемы записи и схемы потребителя: прочтёт верно / упадёт / молча исказит | `scripts/kafka_msg.py schemas/check/fetch` |
| **Prometheus** | запрос метрик 1С/кластера (PromQL) | MCP `onec-ops` (`prometheus_query`) |
| **Технологический журнал / ЖР** | разбор ТЖ (TTIMEOUT/TLOCK/EXCP…), журнал регистрации, APDEX по операциям | MCP `onec-ops` (`tech_journal_parse`, `event_log_parse`, `apdex_by_operation`) |
| **BSL Language Server** | батч-диагностики после правки (`bsl-ls`) + (≥1.0, JDK 21+) навигация по коду и типам одного файла: `hover`, `definition`, `find_references`, `call_hierarchy`, `document_symbols`, `analyze_file`, `type_at_position`, `type_info`, `global_member_info`, `global_member_search` (`bsl-ls-native`) | MCP `bsl-ls` + `bsl-ls-native` (в комплекте) + авто-скачивание `scripts/detect_tools.py` |
| **Данные живой ИБ** | OData + отладочный сервис `ai_debug` (read-only, RLS, маскирование ПДн) | MCP `onec-data` (10 инструментов) |
| **Центральный onec-code** | общий на команду поиск по коду 1С по HTTP за auth (Caddy) | `server/` (docker-compose) + `scripts/switch_source.py` / `set_token.*` |

Принцип единый: **источник истины — реальный инструмент и измерение** (`rac`, ТЖ, `pg_stat_*`, счётчики), а не память
модели. Добавить свой коннектор — тонкий скрипт в `scripts/` или инструмент в MCP `onec-ops`; секреты — только через env.

## Адаптация под свою организацию
Локализация — это **конфиги и отдельный слой поверх**, не правка ядра:
1. Версии проекта (платформа, режим совместимости, конфигурация, библиотеки) — в `core/skills/1c-dev/references/conventions-template.md`.
2. `config/layers.example.toml` → свой файл (`ONEC_LAYERS_CONFIG`): слои/контуры (что базовая конфигурация, что расширения),
   ярлыки, scope-группы, профили. Без файла — чистое auto-discovery. **Код MCP менять не нужно.**
3. `config/contours.example.md` → свой файл: карта контуров/баз для `1c-analyst`.
4. `core/mcp/servers.json` → пути к своим инструментам (через env) → `sh build.sh`.

Ядро методологии, стандарты и движок MCP остаются как есть.

## Документация
- [docs/CONCEPT.md](docs/CONCEPT.md) — идея, методология, работа с артефактами (ЧТЗ, тех-проект), связь с курсами и реальными процессами.
- [docs/METHODOLOGY_MAP.md](docs/METHODOLOGY_MAP.md) — карта: подходы с курсов (SDD, Memory Bank, Kiro, субагенты, Shotgun) → наши документы и процесс.
- [docs/WORKFLOW_GUARDS.md](docs/WORKFLOW_GUARDS.md) — Ponytail, лестница решения, Stop-хук дисциплины, второе мнение.
- [docs/ISSUES_AND_PRS.md](docs/ISSUES_AND_PRS.md) — порядок работы с issue и PR: сроки ответа, метки, milestone, связь с CHANGELOG и релизами, граница публичного содержимого, `scripts/public_check.py`.
- [docs/MR_REVIEW.md](docs/MR_REVIEW.md) — ревью merge request на 1С: чек-лист, размер MR, первый проход, ворота в CI, вторая модель, метрики пропущенных дефектов. Там же `scripts/review_inbox.py` (очередь ревью на вас в GitLab и GitHub), порядок ревью агентом `core/skills/1c-dev/references/mr-review-agent.md`, шаблон описания `docs/templates/merge_request_description.md`.
- [docs/SERVICEDESK.md](docs/SERVICEDESK.md) — коннектор ManageEngine ServiceDesk Plus API v3: чтение заявок, создание по шаблону с подтверждением, подключение.
- Администратору БД: `core/skills/1c-dba/references/` — [параметры PostgreSQL под 1С и источники](core/skills/1c-dba/references/postgres-tuning.md), [диагностика по порядку](core/skills/1c-dba/references/postgres-troubleshooting.md), [сайт рядом с 1С](core/skills/1c-dba/references/postgres-site-workloads.md), [режим инцидента](core/skills/1c-dba/references/incident-response.md).
- [docs/AGENT_EVAL.md](docs/AGENT_EVAL.md) — оценочный стенд агента: задачи с эталонными признаками, прогон, сводка по темам.
- [docs/TOOLS.md](docs/TOOLS.md) — каталог инструментов: что внутри, что делает, как пользоваться.
- [docs/sonarqube-bsl-agent.md](docs/sonarqube-bsl-agent.md) — SonarQube с анализатором BSL: как агенту читать замечания, отличать ложные срабатывания от дефектов и чем их гасить.
- [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md) — как поручить настройку самому ИИ-агенту (готовый промпт).
- [docs/EDT_SETUP.md](docs/EDT_SETUP.md) — интеграция с 1C:EDT (опциональный MCP-плагин: живой доступ к рабочему пространству).
- [docs/setup-actions-required.md](docs/setup-actions-required.md) — что должен сделать человек (публикация базы, флаг защиты, платформа).
- [docs/AI_INSTALL_GUIDE.md](docs/AI_INSTALL_GUIDE.md) · [docs/AI_UPDATE.md](docs/AI_UPDATE.md) — установка и обновление.
- [docs/example.md](docs/example.md) — пример: как ИИ ведёт задачу от тех-проекта до передачи кода.
- [docs/data-access-architecture.md](docs/data-access-architecture.md) — доступ к данным живой базы (лестница уровней).
- [config/depersonalize.default.json](config/depersonalize.default.json) — маска ПДн и секретов `onec-data` по умолчанию (токены имён полей и шаблоны значений).
- [docs/data-access-verification-runbook.md](docs/data-access-verification-runbook.md) — воспроизводимая проверка OData/HTTP-сервиса расширения на новой машине: автономный сервер, деплой через SSH, диагностика по коду ответа.
- [docs/testing-ladder.md](docs/testing-ladder.md) — как доказываем поведение (лестница тестирования).
- [docs/ops-tools-catalog.md](docs/ops-tools-catalog.md) · [docs/zabbix-1c-monitoring-guide.md](docs/zabbix-1c-monitoring-guide.md) — эксплуатация и мониторинг.
- [docs/mcp-deploy-and-use.md](docs/mcp-deploy-and-use.md) · [docs/deploy-center.md](docs/deploy-center.md) — общий сервер на команду.
- [docs/RELEASING.md](docs/RELEASING.md) — как выпускать релизы (версии, сборка расширения, решение по Git LFS).

## Лицензия и оговорки
MIT (см. `LICENSE`). Самостоятельный обезличенный продукт — внутренних данных организаций в репозитории нет и быть не должно.
Правовые оговорки (товарные знаки 1С, БСП как справочный материал, независимость проекта) — `NOTICE.md`; сторонние
компоненты и лицензии — `THIRD_PARTY.md`.

## Вклад
PR и issue приветствуются — и от людей, и от AI-агентов. См. [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md),
[SECURITY.md](SECURITY.md). Читай `AGENTS.md` перед правками: правь `core/`, добавляй тест на каждую проверку, факты — по коду/справке 1С.
