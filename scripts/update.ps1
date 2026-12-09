# Обновление рабочего места ПОСЛЕ первичного onboard: git pull + доставка только отсутствующих скиллов
# в ~/.claude/skills. Повторный onboard НЕ нужен — он для первой установки.
$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$SkillsDst = Join-Path $env:USERPROFILE '.claude\skills'

Write-Host "[1/3] git pull"
git -C $RepoRoot pull --ff-only
if ($LASTEXITCODE -ne 0) { throw "git pull не прошёл" }

Write-Host "[2/3] скиллы пакета -> ~/.claude/skills (только отсутствующие)"
function Add-MissingToolkitSkills([string]$Destination) {
  foreach ($path in @($Destination, (Split-Path -Parent $Destination))) {
    $entry = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
      Write-Warning "Связанный каталог навыков не изменён: $Destination"
      return
    }
  }
  New-Item -ItemType Directory -Force -Path $Destination | Out-Null
  $skillDirs = Get-ChildItem -Path (Join-Path $RepoRoot 'core\skills') -Directory -ErrorAction SilentlyContinue
  foreach ($d in $skillDirs) {
    $dst = Join-Path $Destination $d.Name
    if (Get-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue) {
      Write-Host "  [=] $($d.Name): пропущен — существующий путь не изменён" -ForegroundColor DarkGray
    } else {
      Copy-Item $d.FullName $dst -Recurse
      Write-Host "  [ok] добавлен скилл $($d.Name)" -ForegroundColor Green
    }
  }
}
Add-MissingToolkitSkills $SkillsDst

Write-Host "[3/3] проверка .env (новые переменные из .env.example)"
$envFile = Join-Path $RepoRoot '.env'
$example = Join-Path $RepoRoot '.env.example'
if (Test-Path $envFile) {
  $keys = { param($p) (Get-Content $p) | Where-Object { $_ -match '^[A-Z0-9_]+=' } |
            ForEach-Object { ($_ -split '=', 2)[0] } | Sort-Object -Unique }
  $missing = @(Compare-Object (& $keys $example) (& $keys $envFile) |
               Where-Object SideIndicator -eq '<=' | ForEach-Object InputObject)
  if ($missing.Count -gt 0) {
    Write-Host "  [!] в .env.example появились переменные, которых нет в твоём .env:" -ForegroundColor Yellow
    $missing | ForEach-Object { Write-Host "      $_" -ForegroundColor Yellow }
    Write-Host "      (описание — в .env.example; пустые значения тоже допустимы)"
  } else {
    Write-Host "  [ok] .env покрывает все переменные шаблона" -ForegroundColor Green
  }
} else {
  Write-Host "  [!] .env не найден — скопируй .env.example в .env и заполни" -ForegroundColor Yellow
}

function Invoke-Optional([string]$Label, [string]$Script, [string[]]$Arguments) {
  try {
    if (Get-Command uv -ErrorAction SilentlyContinue) { & uv run $Script @Arguments }
    else { & python $Script @Arguments }
    if ($LASTEXITCODE -ne 0) { Write-Warning "$Label не выполнен; повторите этот выбранный шаг явно" }
  } catch { Write-Warning "$Label не выполнен; повторите этот выбранный шаг явно" }
}

if ($env:AI_TOOLKIT_ENABLE_OPTIONAL -eq '1') {
  Write-Host "[+] Выбранные optional-инструменты (отключение: AI_TOOLKIT_NO_* )"
  if ($env:AI_TOOLKIT_NO_PONYTAIL -ne '1') { Invoke-Optional 'Ponytail' (Join-Path $RepoRoot 'scripts\ponytail_setup.py') @() }
  if ($env:AI_TOOLKIT_NO_DISCIPLINE -ne '1') { Invoke-Optional 'Дисциплина' (Join-Path $RepoRoot 'scripts\discipline_gate.py') @('install') }
  if ($env:AI_TOOLKIT_NO_CODEX -ne '1') { Invoke-Optional 'Codex' (Join-Path $RepoRoot 'scripts\codex_setup.py') @() }
  if ($env:AI_TOOLKIT_NO_COPILOT -ne '1') { Invoke-Optional 'M365 Copilot' (Join-Path $RepoRoot 'scripts\copilot_setup.py') @() }
}

if ($env:AI_TOOLKIT_WITH_MENTOR -eq '1') {
  Write-Host "[+] Наставник по работе с ИИ (явно выбран)"
  Invoke-Optional 'Наставник' (Join-Path $RepoRoot 'scripts\mentor.py') @('onboarding')
}

Write-Host "Готово. Перезапусти Claude Code, чтобы подхватились обновлённые скиллы."
