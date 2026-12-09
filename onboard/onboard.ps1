<#
.SYNOPSIS
  Bootstrap окружения Claude Code для разработки 1С. Идемпотентный. Org-agnostic.
.EXAMPLE
  .\onboard.ps1
  .\onboard.ps1 -SrcDir C:\1c-src
.EXAMPLE
  .\onboard.ps1 -PonytailMode full     # режим Ponytail явно; без него — по ONEC_ACTIVE_PROFILE: analyst → off, иначе lite
  .\onboard.ps1 -NoPonytail            # без плагина Ponytail (правило в AGENTS.md остаётся)
  .\onboard.ps1 -NoDiscipline          # без хука дисциплины (при выборе discipline, режим warn)
  .\onboard.ps1 -NoCodex               # без Codex (плагин и CLI для второго мнения)
  .\onboard.ps1 -NoCopilot             # без M365 Copilot для второго мнения
  .\onboard.ps1 -OpenCode              # подключить адаптер для уже установленного OpenCode
#>
param(
  [string]$WorkDir = (Get-Location).Path,
  [string]$SrcDir  = $(if ($env:ONEC_SRC_DIR) { $env:ONEC_SRC_DIR } else { "$env:USERPROFILE\erp-src" }),
  [ValidateSet('auto','claude','codex')][string]$Agent = 'auto',
  [switch]$NoPonytail,
  [switch]$NoDiscipline,
  [switch]$NoCodex,
  [switch]$NoCopilot,
  [switch]$OpenCode,
  [switch]$WithMentor,
  [switch]$PersistEnvironment,
  [switch]$NonInteractive,
  [switch]$ProbeCentral,
  [ValidateSet('central','data','ops','java-use','java-install','bsl-install','codex-review','copilot','ponytail','edt','discipline','git-hooks')][string[]]$Enable,
  [ValidateSet('central','data','ops')][string[]]$Decline,
  [ValidateSet('off','lite','full','ultra')][string]$PonytailMode
)
$ErrorActionPreference = 'Stop'
function Say($m){ Write-Host "`n== $m ==" -ForegroundColor Cyan }
function Ok($m){ Write-Host "  [ok] $m" -ForegroundColor Green }
function Warn($m){ Write-Host "  [!] $m" -ForegroundColor Yellow }

if ($NoPonytail -and $PonytailMode) { throw "-NoPonytail и -PonytailMode вместе не имеют смысла" }
$TeamDir   = Split-Path -Parent $PSScriptRoot
$SkillsDst = Join-Path $env:USERPROFILE '.claude\skills'

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command python3 -ErrorAction SilentlyContinue }
if (-not $python) { throw 'Python не найден; сначала установи Python ≥ 3.11' }
$integration = Join-Path $TeamDir 'scripts\onboard_integrations.py'
if (-not $NonInteractive -and -not $Enable -and -not $Decline -and -not $ProbeCentral -and
    -not $NoCodex -and -not $NoCopilot -and -not $NoPonytail -and -not $PonytailMode -and
    -not [Console]::IsInputRedirected -and -not [Console]::IsErrorRedirected) {
  $Enable = @(& $python.Source $integration --workdir $WorkDir --menu-only)
}
$profileArgs = @('--workdir', $WorkDir)
foreach ($item in $Enable) { $profileArgs += @('--enable', $item) }
foreach ($item in $Decline) { $profileArgs += @('--decline', $item) }
if ($ProbeCentral) { $profileArgs += '--probe-central' }
Say "Локальные инструменты и дополнительные подключения"
$oldSrc = $env:ONEC_SRC_DIR
try {
  $env:ONEC_SRC_DIR = $SrcDir
  & $python.Source $integration @profileArgs
  if ($LASTEXITCODE -ne 0) { throw "Не удалось подготовить профиль MCP ($LASTEXITCODE)" }
} finally { $env:ONEC_SRC_DIR = $oldSrc }

function Add-MissingToolkitSkills([string]$Destination) {
  foreach ($path in @($Destination, (Split-Path -Parent $Destination))) {
    $entry = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
      Warn "Связанный каталог навыков не изменён"
      return
    }
  }
  New-Item -ItemType Directory -Force -Path $Destination | Out-Null
  $skillDirs = Get-ChildItem -Path (Join-Path $TeamDir 'core\skills') -Directory -ErrorAction SilentlyContinue
  foreach ($d in $skillDirs) {
    $dst = Join-Path $Destination $d.Name
    if (-not (Get-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue)) {
      Copy-Item $d.FullName $dst -Recurse
      Ok "добавлен скилл $($d.Name)"
    }
  }
}

Say "Навыки: установка только отсутствующих, существующее сохраняется"
Add-MissingToolkitSkills $SkillsDst
if (Get-Command codex -ErrorAction SilentlyContinue) {
  Add-MissingToolkitSkills (Join-Path $WorkDir '.agents\skills')
}

Say "Каталог исходников 1С: $SrcDir"
New-Item -ItemType Directory -Force -Path $SrcDir | Out-Null
Ok "Выгрузки для локального поиска можно положить сюда, когда они понадобятся."

Say "4/6 Деплой MCP чтения кода"
$localEngine = Join-Path $SrcDir 'onec_mcp.py'
if (-not (Get-Item -LiteralPath $localEngine -Force -ErrorAction SilentlyContinue)) {
  Copy-Item (Join-Path $TeamDir 'mcp\onec_mcp.py') $localEngine
  Ok "onec_mcp.py -> $SrcDir"
} else { Ok "существующий onec_mcp.py оставлен без изменений" }

Say "Правила для Claude и Codex -> $WorkDir"
$agentRules = Join-Path $WorkDir 'AGENTS.md'
if (-not (Get-Item -LiteralPath $agentRules -Force -ErrorAction SilentlyContinue)) {
  Copy-Item (Join-Path $TeamDir 'core\AGENTS.md') $agentRules
}
if ((Resolve-Path $WorkDir).Path -ne (Resolve-Path $TeamDir).Path) {
  $claudeRules = Join-Path $WorkDir 'CLAUDE.md'
  if (-not (Get-Item -LiteralPath $claudeRules -Force -ErrorAction SilentlyContinue)) {
    Copy-Item (Join-Path $TeamDir 'CLAUDE.md') $claudeRules
  }
  if ($OpenCode) {
    New-Item -ItemType Directory -Force -Path (Join-Path $WorkDir '.opencode\plugins') | Out-Null
    Copy-Item (Join-Path $TeamDir 'adapters\opencode\onec-toolkit.js') (Join-Path $WorkDir '.opencode\plugins') -Force
  }
}

Say "Переменные окружения"
if ($PersistEnvironment) {
  [Environment]::SetEnvironmentVariable('ONEC_SRC_DIR', $SrcDir, 'User')
  [Environment]::SetEnvironmentVariable('ONEC_TOOLKIT_DIR', $TeamDir, 'User')
  Ok "ONEC_SRC_DIR и ONEC_TOOLKIT_DIR записаны в профиль Windows по явному выбору"
} else {
  Warn 'Профиль Windows не изменён. Для внешних хуков укажи ONEC_TOOLKIT_DIR или повтори с -PersistEnvironment.'
}
Warn "Все переменные — в .env.example (скопируй в .env и заполни). Полная таблица: docs/mcp-deploy-and-use.md."
Warn "Для onec-metadata (bin\1c-meta, правки метаданных по SSH): опц. ONEC_1CV8_BIN, ONEC_REMOTE_WORKDIR; нужны ssh/scp/tar (Windows 10+ — из коробки)."
if ($Enable -contains 'bsl-install') {
  Say "Загрузка выбранных свободных инструментов BSL"
  & $python.Source (Join-Path $TeamDir 'scripts\detect_tools.py') --install
  if ($LASTEXITCODE -ne 0) { Warn "detect_tools завершился с ошибкой" }
}

if ($Enable -contains 'git-hooks') {
  Say "Установка выбранных глобальных Git-хуков"
  & $python.Source (Join-Path $TeamDir 'scripts\install_git_hooks.py')
  if ($LASTEXITCODE -ne 0) { Warn "install_git_hooks завершился с ошибкой" }
}

if (-not $NoPonytail -and ($PonytailMode -or $Enable -contains 'ponytail')) {
  Say "Ponytail (режим $(if ($PonytailMode) { $PonytailMode } else { 'по профилю' }); только код, документы не сокращает; отключить: -NoPonytail)"
  $pt = Join-Path $TeamDir 'scripts\ponytail_setup.py'
  try {
    $ptArgs = @('--project', $WorkDir) + $(if ($PonytailMode) { @('--mode', $PonytailMode) } else { @() })
    if (Get-Command uv -ErrorAction SilentlyContinue) { uv run $pt @ptArgs }
    else { python $pt @ptArgs }
  } catch { Warn "ponytail_setup с ошибкой (не критично)" }
}

$dg = Join-Path $TeamDir 'scripts\discipline_gate.py'
if (-not $NoDiscipline -and $Enable -contains 'discipline') {
  Say "Дисциплина: не дать сказать «готово» без проверки (режим warn; AI_TOOLKIT_DISCIPLINE=off|warn|enforce; не ставить: -NoDiscipline; убрать: discipline_gate.py uninstall)"
  try { if (Get-Command uv -ErrorAction SilentlyContinue) { uv run $dg install } else { python $dg install } }
  catch { Warn "discipline_gate с ошибкой (не критично)" }
}

if (-not $NoCodex -and $Enable -contains 'codex-review') {
  Say "Codex для второго мнения (плагин + CLI; из РФ, РБ и других стран без OpenAI нужен VPN; не ставить: -NoCodex)"
  $cx = Join-Path $TeamDir 'scripts\codex_setup.py'
  try { if (Get-Command uv -ErrorAction SilentlyContinue) { uv run $cx } else { python $cx } }
  catch { Warn "codex_setup с ошибкой (не критично)" }
}
if (-not $NoCopilot -and $Enable -contains 'copilot') {
  Say "M365 Copilot: второе мнение по умолчанию (браузер для адаптера; вход один раз; не ставить: -NoCopilot)"
  $cp = Join-Path $TeamDir 'scripts\copilot_setup.py'
  try { if (Get-Command uv -ErrorAction SilentlyContinue) { uv run $cp } else { python $cp } }
  catch { Warn "copilot_setup с ошибкой (не критично)" }
}

# Personal preference; offer it independently of the integration menu and workdir.
if (-not $NonInteractive -and ($WithMentor -or -not [Console]::IsInputRedirected)) {
  $mn = Join-Path $TeamDir 'scripts\mentor.py'
  try {
    & $python.Source $mn onboarding
    if ($LASTEXITCODE -ne 0) { Warn "Не удалось показать вопрос о наставнике" }
  } catch { Warn "Не удалось показать вопрос о наставнике" }
}

Say "Готовность целевого каталога (не запуск клиентов)"
$readyArgs = @('--readiness', '--workdir', $WorkDir, '--agent', $Agent)
if ($Enable -contains 'git-hooks') { $readyArgs += @('--expect', 'git-hooks') }
if (-not $NoDiscipline -and $Enable -contains 'discipline') { $readyArgs += @('--expect', 'discipline') }
if (-not $NoCodex -and $Enable -contains 'codex-review') { $readyArgs += @('--expect', 'codex-review') }
& $python.Source (Join-Path $TeamDir 'scripts\doctor.py') @readyArgs
if ($LASTEXITCODE -ne 0) { Warn "Статический отчёт не получен; установка не доказывает готовность клиента." }

Say "Ручные шаги"
@"
[ ] Проставь версии под свою конфигурацию в core/skills/1c-dev/references/conventions-template.md (общие правила — в core/AGENTS.md).
[ ] Перезапусти свой агент в $WorkDir. В Claude подтверди профиль MCP; в Codex проверь правила, а MCP подключай отдельно.
[ ] Проверь find_object по локальным исходникам. Сетевой MCP проверяй только после согласия.
"@ | Write-Host

if ((-not $NoCodex -and $Enable -contains 'codex-review') -or (-not $NoCopilot -and $Enable -contains 'copilot')) {
  Ok "Выбранное второе мнение: python scripts/second_opinion.py status"
}
