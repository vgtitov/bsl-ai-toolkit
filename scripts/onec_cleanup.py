# /// script
# dependencies = []
# ///
"""Место на диске после прогонов 1С: кэши чистит сам раз в сутки, о папках прогонов напоминает.

Каждый пакетный запуск Конфигуратора и каждый смоук оставляют кэш конфигурации в
%LOCALAPPDATA%\\1C\\1cv8\\<GUID>, до нескольких ГБ на базу. На общем терминале так кончается диск у всех.

Удаляется БЕЗ вопроса только кэш: каталоги с именем-GUID в профиле СВОЕЙ учётки, которые не менялись
ONEC_CLEANUP_DAYS суток (по умолчанию 2). Платформа соберёт их заново. Занятый кэш не трогается:
каталог сначала переименовывается, а с открытыми файлами Windows этого не даст.
Папки прогонов (onec-work) сами НЕ удаляются — там бывают страховочные выгрузки: только список старых
и удаление по именам, которые назвал человек.

  python scripts/onec_cleanup.py report [--host АЛИАС]          # что занято, ничего не меняет
  python scripts/onec_cleanup.py clean  [--host АЛИАС]          # удалить старые кэши
  python scripts/onec_cleanup.py work --host АЛИАС --remove a,b # удалить названные папки прогонов
  python scripts/onec_cleanup.py install --host АЛИАС           # раз в сутки при старте сессии Claude Code
  python scripts/onec_cleanup.py uninstall

Без --host — эта машина (Windows). install с --host чистит и эту машину, и терминал.
Выключить, не удаляя хук: ONEC_CLEANUP=off.
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from discipline_gate import _load, _save, settings_path  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

MARK = "onec_cleanup.py"
STATE = Path.home() / ".onec_cleanup.json"
DAY = 86400
WORK_KEEP = "smoke", "point_sync"          # раннер и рабочий каталог инструментов: пересборка дорогая
WORK_DAYS = 7
LOW_GB = 10

# Один текст для этой машины и для терминала. Короткий намеренно: строка cmd.exe на том конце — до 8191 символа.
_PS = r"""$ErrorActionPreference='SilentlyContinue';$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false
$root='@ROOT@';if(!$root){$root=[Environment]::GetFolderPath('LocalApplicationData')+'\1C\1cv8'}
$work='@WORK@';if(!$work){$work=[Environment]::GetFolderPath('UserProfile')+'\onec-work'}
$g='^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}(\.del)?$'
function Info($d){$n=0;$t=$d.LastWriteTime;gci -LiteralPath $d.FullName -Recurse -File -Force|%{$n+=$_.Length;if($_.LastWriteTime -gt $t){$t=$_.LastWriteTime}};@{n=$d.Name;b=$n;d=[int]((Get-Date)-$t).TotalDays;h=((Get-Date)-$t).TotalHours}}
function Dirs($p){gci -LiteralPath $p -Directory -Force|?{!($_.Attributes -band [IO.FileAttributes]::ReparsePoint)}}
$r=@{all=0;old=0;freed=0;busy=0;work=@();removed=@()}
foreach($d in @(Dirs $root|?{$_.Name -match $g})){$i=Info $d;$r.all+=$i.b
if($i.h -lt @HOURS@ -and $d.Name -notlike '*.del'){continue};$r.old+=$i.b
if(!@DO@){continue}
$p=$d.FullName;if($p -notlike '*.del'){try{Rename-Item -LiteralPath $p ($d.Name+'.del') -ErrorAction Stop;$p+='.del'}catch{$r.busy++;continue}}
Remove-Item -LiteralPath $p -Recurse -Force;if(Test-Path -LiteralPath $p){$r.busy++}else{$r.freed+=$i.b}}
$rm=@(@REMOVE@);$keep=@(@KEEP@)
foreach($d in @(Dirs $work)){if($keep -contains $d.Name){continue}
if($rm -contains $d.Name){Remove-Item -LiteralPath $d.FullName -Recurse -Force;if(!(Test-Path -LiteralPath $d.FullName)){$r.removed+=$d.Name}}
else{$i=Info $d;if($i.d -ge @WDAYS@){$r.work+=@{n=$i.n;b=$i.b;d=$i.d}}}}
$r.free=(New-Object IO.DriveInfo ([IO.Path]::GetPathRoot([Environment]::GetFolderPath('UserProfile')))).AvailableFreeSpace
'@@'+(ConvertTo-Json $r -Compress -Depth 4)"""


def protected(name: str) -> bool:
    """Каталог из WORK_KEEP. Правило то же, что в _PS (-contains): регистр не важен; Windows ещё и отбрасывает
    точки и пробелы в конце имени."""
    return name.rstrip(" .").casefold() in {k.casefold() for k in WORK_KEEP}


def _quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def script(do: bool, remove=(), root="", work="") -> str:
    hours = max(1.0, float(os.environ.get("ONEC_CLEANUP_DAYS") or 2) * 24)
    out = _PS
    for key, value in {"@ROOT@": root.replace("'", "''"), "@WORK@": work.replace("'", "''"), "@HOURS@": f"{hours:g}",
                       "@DO@": "$true" if do else "$false", "@WDAYS@": str(WORK_DAYS),
                       "@REMOVE@": ",".join(map(_quote, remove)), "@KEEP@": ",".join(map(_quote, WORK_KEEP))}.items():
        out = out.replace(key, value)
    return out


def run(host: str, do: bool, remove=(), timeout: int = 900, **dirs) -> dict:
    """Выполнить на машине host ('' — здесь). Сбой любого рода — {'error': …}, не исключение."""
    ps = ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
          base64.b64encode(script(do, remove, **dirs).encode("utf-16-le")).decode()]
    if not host and os.name != "nt":
        return {"error": "локальная чистка — только Windows, для терминала укажи --host"}
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, " ".join(ps)] if host else ps
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": type(e).__name__}
    line = next((x for x in p.stdout.splitlines() if x.startswith("@@")), "")
    if not line:
        return {"error": f"нет ответа (код {p.returncode})"}
    r = json.loads(line[2:])
    r["work"] = sorted(r.get("work") or [], key=lambda x: -x["b"])
    return r


def gb(n) -> str:
    return f"{n / 2 ** 30:.1f} ГБ"


def describe(host: str, r: dict) -> str:
    where = host or "эта машина"
    if "error" in r:
        return f"{where}: {r['error']}"
    parts = [f"{where}: свободно {gb(r['free'])}, кэши 1С {gb(r['all'] - r['freed'])}"]
    if r["freed"]:
        parts.append(f"удалено старых кэшей {gb(r['freed'])}")
    elif r["old"]:
        parts.append(f"из них старых {gb(r['old'])}")
    if r["busy"]:
        parts.append(f"занято и пропущено: {r['busy']}")
    if r["removed"]:
        parts.append("удалены папки: " + ", ".join(r["removed"]))
    return ", ".join(parts)


def notice(results: dict) -> str:
    """Что сказать человеку: удалённое, мало места, старые папки прогонов. Нечего сказать — ''."""
    out = []
    for host, r in results.items():
        if "error" in r:
            continue
        old = sum(w["b"] for w in r["work"])
        if r["freed"] < 2 ** 27 and old < 2 ** 30 and r["free"] > LOW_GB * 2 ** 30:
            continue
        line = describe(host, r)
        if r["free"] <= LOW_GB * 2 ** 30:
            line += " — МАЛО МЕСТА"
        if old >= 2 ** 30:
            line += (f"; папки прогонов старше {WORK_DAYS} дней: {len(r['work'])} шт., {gb(old)} "
                     f"({', '.join(w['n'] for w in r['work'][:5])}{'…' if len(r['work']) > 5 else ''}) — покажи "
                     f"список (`onec_cleanup.py report{' --host ' + host if host else ''}`) и удаляй только названные человеком")
        out.append(line)
    return "[чистка 1С] Скажи человеку одной строкой. " + " | ".join(out) if out else ""


# ---------- раз в сутки при старте сессии ----------

def _write_state(state: dict) -> None:
    tmp = STATE.with_name(f"{STATE.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE)


def hook(hosts, now=None, spawn=None) -> str:
    """Отдать итог прошлой чистки и, если прошли сутки, запустить новую в фоне: старт сессии не ждёт."""
    if (os.environ.get("ONEC_CLEANUP") or "").lower() == "off":
        return ""
    now = now or time.time()
    state = _load(STATE)
    state = state if isinstance(state, dict) else {}
    text = state.pop("notice", "")
    stale = [h for h, t in (state.get("ok") or {}).items() if h in hosts and now - t > 3 * DAY]
    due = now - state.get("started", 0) > 20 * 3600
    if stale and due:
        text = (text + " " if text else "") + f"[чистка 1С] {', '.join(stale)}: нет связи больше 3 дней, кэши не чистятся"
    if due:
        state["started"] = now
        for h in hosts:
            state.setdefault("ok", {}).setdefault(h, now)
    if due or text:
        _write_state(state)
    if due:
        (spawn or _spawn)(hosts)
    return text


def _spawn(hosts) -> None:
    args = [sys.executable, str(Path(__file__).resolve()), "background"] + [x for h in hosts if h for x in ("--host", h)]
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} \
        if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)


def background(hosts) -> None:
    results = {h: run(h, do=True) for h in hosts}
    state = _load(STATE)
    state = state if isinstance(state, dict) else {}
    state["notice"] = notice(results)
    state["last"] = {h or "local": describe(h, r) for h, r in results.items()}
    state.setdefault("ok", {}).update({h: time.time() for h, r in results.items() if "error" not in r})
    _write_state(state)


def install(hosts, remove=False) -> int:
    path = settings_path()
    data = _load(path)
    if not isinstance(data, dict) or not isinstance(data.setdefault("hooks", {}), dict) \
            or not isinstance(data["hooks"].get("SessionStart", []), list):
        print(f"[!] {path}: неожиданная форма, не трогаю")
        return 1
    groups = []
    for g in data["hooks"].get("SessionStart", []):
        rest = [h for h in g.get("hooks") or [] if MARK not in str(h.get("command", ""))]
        if rest:
            groups.append(dict(g, hooks=rest))
    if not remove:
        args = "".join(f' --host "{h}"' for h in hosts if h)
        pick = "P=$(for c in python3 python; do \"$c\" -c '' >/dev/null 2>&1 && { echo \"$c\"; break; }; done); "
        command = (f'{pick}${{P:-uv run --quiet --no-project --python 3.12 python}} "{Path(__file__).resolve().as_posix()}" '
                   f"hook{args} 2>/dev/null || true")
        groups.append({"hooks": [{"type": "command", "command": command, "timeout": 20}]})
    data["hooks"]["SessionStart"] = groups
    if not groups:
        del data["hooks"]["SessionStart"]
    _save(path, data)
    print(f"[ok] ежедневная чистка {'убрана из' if remove else 'в'} {path}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="onec_cleanup", description="Кэши 1С и папки прогонов: отчёт и чистка своего")
    ap.add_argument("op", choices=["report", "clean", "work", "hook", "background", "install", "uninstall"])
    ap.add_argument("--host", action="append", default=[], help="алиас ssh терминала (можно несколько)")
    ap.add_argument("--remove", default="", help="work: имена папок в onec-work через запятую")
    a = ap.parse_args(argv)
    for h in a.host:
        if not re.fullmatch(r"\w[\w.@-]*", h):
            ap.error(f"недопустимый алиас: {h}")
    daily = ([""] if os.name == "nt" else []) + a.host
    if a.op == "hook":
        text = hook(daily)
        if text:
            print(text)
        return 0
    if a.op == "background":
        background(daily)
        return 0
    if a.op in ("install", "uninstall"):
        return install(daily, remove=a.op == "uninstall")
    names = [x.strip() for x in a.remove.split(",") if x.strip()]
    if (a.op == "work") != bool(names):
        ap.error("--remove нужен для work, и только для него")
    bad = [n for n in names if re.search(r'[\\/:*?"<>|]', n) or not n.strip(" .") or protected(n)]
    if bad:
        ap.error("не удаляю: " + ", ".join(bad))
    failed = False
    for host in a.host or [""]:
        r = run(host, do=a.op == "clean", remove=names)
        failed |= "error" in r or bool(set(names) - set(r["removed"]))
        print(describe(host, r))
        for w in r.get("work", []) if a.op == "report" else []:
            print(f"  {gb(w['b']):>9}  {w['d']:>3} дн.  {w['n']}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
