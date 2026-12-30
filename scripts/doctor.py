# /// script
# dependencies = []
# ///
"""doctor — единый health-check рабочего окружения Claude Code для 1С: пререквизиты, каждый MCP-сервер из
`.mcp.json` рабочего каталога и доступы. По каждому пункту — ЗЕЛЁНЫЙ/жёлтый/КРАСНЫЙ с причиной и подсказкой.
Один вызов «проверь всё» вместо ручных проверок (собрано по разбору установочной встречи).

Запуск (из рабочего каталога, где .mcp.json):  uv run "$ONEC_TOOLKIT_DIR/scripts/doctor.py"
                                                uv run ".../doctor.py" --config <путь к .mcp.json>
Только стандартная библиотека, кросс-платформенно. Секреты не печатает (только «задан/не задан», длина).
Код возврата: 0 если нет КРАСНЫХ, иначе 1.
"""
import argparse
import configparser
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import urllib.request
from urllib.error import HTTPError
from pathlib import Path
from urllib.parse import urlparse

_VAR = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}')


def resolve_env(value: str, env: dict) -> str:
    """Подстановка ${VAR} и ${VAR:-default} из env (пусто/не задано → default или '')."""
    def repl(m):
        v = env.get(m.group(1))
        if v is None or v == "":
            return m.group(2) if m.group(2) is not None else ""
        return v
    return _VAR.sub(repl, value)


def env_refs(value: str):
    """Имена переменных окружения, на которые ссылается строка."""
    return [m.group(1) for m in _VAR.finditer(value or "")]


def plan_for_server(name: str, spec: dict, env: dict) -> dict:
    """План проверки MCP-сервера по типу: http/sse (проба URL), stdio (команда+файл)."""
    t = spec.get("type", "stdio")
    if t in ("http", "sse"):
        needs = list(env_refs(spec.get("url", "")))
        headers = {}
        for k, h in (spec.get("headers") or {}).items():
            needs += env_refs(h)
            headers[k] = resolve_env(h, env)          # заголовки (в т.ч. Authorization) для пробы /health
        return {"name": name, "type": t, "kind": t,
                "target": resolve_env(spec.get("url", ""), env),
                "headers": headers,
                "needs_env": sorted(set(needs))}
    args = spec.get("args", []) or []
    file = None
    if "-jar" in args:
        i = args.index("-jar")
        if i + 1 < len(args):
            file = resolve_env(args[i + 1], env)
    else:
        for a in args:                     # uv run --quiet ${SCRIPT} → файл = последний arg с переменной
            if env_refs(a) or (not a.startswith("-") and a.lower().endswith(".py")):
                file = resolve_env(a, env)
    needs = list(env_refs(spec.get("command", "")))
    for a in args:
        needs += env_refs(a)
    for v in (spec.get("env") or {}).values():
        needs += env_refs(v)
    return {"name": name, "type": t, "kind": "stdio",
            "command": resolve_env(spec.get("command", ""), env),
            "file": file, "needs_env": sorted(set(needs))}


# ---------- живые проверки ----------

OK, WARN, BAD = "OK", "WARN", "BAD"


def _http_ok(url: str, headers=None, timeout=6):
    """GET <host:port>/health (для MCP-сервера) с заголовками из .mcp.json (в т.ч. Authorization); True/деталь.
    Сервер считается ЖИВЫМ, если он ОТВЕТИЛ по HTTP — даже 404/405: у MCP-сервера маршрута /health может
    не быть, но сам ответ доказывает, что сервер слушает и авторизация прошла. 401/403 — авторизация НЕ
    прошла (реальная проблема: проверь токен в заголовке). Отказ соединения/таймаут — сервер не запущен.
    localhost — МИМО прокси (иначе HTTP(S)_PROXY роутит 127.0.0.1 через прокси и даёт ложную ошибку)."""
    p = urlparse(url)
    health = f"{p.scheme}://{p.netloc}/health"
    local = (p.hostname or "") in ("127.0.0.1", "localhost", "::1")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if local \
        else urllib.request.build_opener()
    req = urllib.request.Request(health, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as r:
            body = r.read(400).decode("utf-8", "replace")
            return True, f"HTTP {getattr(r, 'status', 200)} {body[:120]}"
    except HTTPError as e:
        # сервер ответил HTTP-статусом → он ЖИВ
        if e.code in (401, 403):
            return False, (
                f"HTTP {e.code}: авторизация не прошла — сервер жив, но токен не принят. "
                "Если в Claude Code канал при этом работает, то токен устарел именно в ЭТОЙ "
                "консоли: set_token пишет в пользовательские переменные, их видят только "
                "новые процессы — перезапусти консоль или прогони set_token заново "
                "(docs/setup-actions-required.md §4). Маршрут /health тут ни при чём: его "
                "отсутствие доктор считает нормой")
        if 400 <= e.code < 500:
            return True, f"HTTP {e.code}: сервер отвечает (/health не реализован — норма для MCP)"
        return False, f"HTTP {e.code}: сервер вернул ошибку"
    except Exception as e:
        # запасной вариант — просто достучаться до порта
        try:
            host = p.hostname or "127.0.0.1"; port = p.port or 80
            with socket.create_connection((host, port), timeout=3):
                return False, f"порт {host}:{port} открыт, но HTTP не ответил ({type(e).__name__})"
        except Exception:
            return False, f"недоступно ({type(e).__name__}): сервер не запущен?"


def check_unsafe_action_protection(base: str | None = None):
    """Защита от опасных действий: с ней батч-прогоны ступени 2 ВИСНУТ на модальном окне.

    ПОДКЛЮЧЕНИЙ НЕ ДЕЛАЕТ — только читает маски `conf.cfg`. Опрашивать сеансом каждую базу
    контура (их бывают десятки, по VPN — минуты на базу) дороже, чем ловимая проблема,
    поэтому проверка конкретной базы ленивая: она делается в момент обращения к ней
    (`apply.smoke`), а здесь — по желанию, через `--base`.

    Снят ли флаг у конкретного ПОЛЬЗОВАТЕЛЯ ИБ, снаружи базы не видно, поэтому вердикт
    мягкий: WARN с инструкцией, а не КРАСНЫЙ."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        import detect_tools
        from onec_metadata.apply import protection
        root = detect_tools.find_platform()
    except Exception as e:
        return [(WARN, "1С: защита от опасных действий", f"не смог проверить ({type(e).__name__})")]
    if not root:
        return []                       # платформы нет — ступени 1–2 тут и не запускают

    name = "1С: защита от опасных действий"
    hint = ("батч-прогоны (ступень 2) повиснут на модальном окне, если у пользователя ИБ "
            "не снят флаг. Способы — docs/setup-actions-required.md §1")
    cfg = protection.conf_cfg_path(root)
    res = []
    try:
        masks = protection.masks_from_conf(cfg)
    except protection.ConfEncodingError as e:
        # «Файл не читается» и «масок нет» — разные диагнозы; первый нельзя прятать за вторым.
        return [(WARN, name, f"conf.cfg не читается (кодировка без BOM / не UTF): {e}. "
                             "Маски не проверены; править файл только в его кодировке")]
    bad = protection.invalid_masks(masks)
    if bad:
        # Маска, которая не является регулярным выражением, платформой молча игнорируется:
        # человек считает, что защита снята, а окно всё равно ждёт его. Это хуже, чем
        # отсутствие маски, потому и говорим отдельно.
        res.append((WARN, name,
                    f"маски в {cfg} не являются регулярными выражениями и не действуют: "
                    f"{'; '.join(bad)}. Нужен вид .*Test.*, а не *Test*"))
    elif masks:
        res.append((OK, name, f"маски в {cfg}: {'; '.join(masks)}"))
    else:
        res.append((WARN, name, f"масок в conf.cfg нет — {hint}"))
    if base:
        status = protection.status_for_base(base, root)
        if status == protection.OFF_BY_MASK:
            res.append((OK, f"{name}: база {base}",
                        "под маской в conf.cfg этой машины — окна не будет"))
        elif status == protection.LOCAL_ONLY:
            # Зелёный тут был бы обманом: для клиент-серверной базы решение принимает сервер,
            # а его conf.cfg отсюда не виден.
            res.append((WARN, f"{name}: база {base}",
                        "локально маска покрывает, но база клиент-серверная: открытие внешней "
                        "обработки проверяет СЕРВЕР 1С, и решает его conf.cfg — проверьте маску "
                        "там либо флаг у пользователя ИБ"))
        else:
            res.append((WARN, f"{name}: база {base}", f"маска не покрывает — {hint}"))
    return res


def check_com_connector():
    """V83.COMConnector — резервный механизм доступа к данным живой ИБ (см. docs/data-access-architecture.md,
    строка «COM» в сравнительной матрице): расходует клиентскую лицензию, только Windows, но иногда — единственный
    вариант со стороны Windows-узла. Регистрация COM-класса (regsvr32) может завершиться НЕПОЛНОЙ: сам класс
    зарегистрирован (CLSID есть), но библиотека типов (TypeLib) — нет; тогда позднее связывание (PowerShell,
    .NET, большинство скриптовых языков) падает с TYPE_E_LIBNOTREGISTERED, а ранее связанный код может работать.
    Только Windows; ничего не проверяет, если коннектор не зарегистрирован вовсе (он не всем нужен)."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    name = "COM V83.COMConnector"
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"V83.COMConnector\CLSID") as k:
            clsid = winreg.QueryValueEx(k, None)[0]
    except FileNotFoundError:
        return []                          # не зарегистрирован — резервный механизм, не всем нужен
    except OSError as e:
        return [(WARN, name, f"не смог прочитать реестр ({type(e).__name__})")]
    dll = None
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, fr"CLSID\{clsid}\InprocServer32") as k:
            dll = winreg.QueryValueEx(k, None)[0]
    except OSError:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, fr"CLSID\{clsid}\TypeLib") as k:
            libid = winreg.QueryValueEx(k, None)[0]
    except FileNotFoundError:
        return [(WARN, name, f"CLSID {clsid} зарегистрирован, но без ключа TypeLib — "
                              f"перерегистрируй: regsvr32 \"{dll or '<comcntr.dll платформы>'}\"")]
    except OSError as e:
        return [(WARN, name, f"не смог прочитать ключ TypeLib для CLSID {clsid} ({type(e).__name__})")]
    try:
        winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, fr"TypeLib\{libid}").Close()
    except FileNotFoundError:
        return [(WARN, name, f"библиотека типов {libid} НЕ зарегистрирована (TYPE_E_LIBNOTREGISTERED "
                              "у позднего связывания — PowerShell/.NET упадёт, хотя CLSID на месте): "
                              f"перерегистрируй от администратора — regsvr32 \"{dll or '<comcntr.dll платформы>'}\"")]
    except OSError as e:
        return [(WARN, name, f"не смог прочитать TypeLib\\{libid} в реестре ({type(e).__name__})")]
    return [(OK, name, f"CLSID и TypeLib зарегистрированы ({dll or clsid})")]


EDT_BAD_JVM_FLAG = "-XX:+UseStringDeduplication"


def check_edt_jvm_flags(products: str | Path | None = None) -> list[tuple[str, str, str]]:
    """Флаг JVM в аргументах EDT, из-за которого EDT падает: баг HotSpot JDK-8333356 в таблице G1 String
    Deduplication («aux_index does not match even or odd indices», hs_err_pid*.log), для JDK 17 исправления
    нет. После краша бьётся кэш OSGi, и EDT не стартует с «протокол null» — лечится запуском с `-clean`.
    Аргументы продукта лаунчер 1cedtstart держит в products.json, а не в 1cedt.ini."""
    if products is None:
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            return []
        products = Path(base) / "1C" / "1cedtstart" / "products.json"
    try:
        data = json.loads(Path(products).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []                                   # лаунчера EDT нет — нечего проверять
    except (OSError, ValueError) as e:
        return [(WARN, "EDT: аргументы JVM", f"не смог прочитать {products} ({type(e).__name__})")]
    items = data.get("data") if isinstance(data, dict) else None
    invalid = (WARN, "EDT: аргументы JVM", f"структура {products} не такая, как ожидалось (data — список продуктов, "
                                         f"args — список): проверь флаг {EDT_BAD_JVM_FLAG} вручную")
    if not isinstance(items, list):
        return [invalid]
    bad = []
    malformed = False
    for product in items:
        args = product.get("args") if isinstance(product, dict) else None
        if not isinstance(args, list):
            malformed = True
            continue
        if EDT_BAD_JVM_FLAG in args:
            bad.append(str(product.get("name") or "?"))
    findings = [invalid] if malformed else []
    if bad:
        findings.append((WARN, "EDT: аргументы JVM",
                         f"{EDT_BAD_JVM_FLAG} у {', '.join(bad)} — с ним EDT периодически падает (JDK-8333356, "
                         f"для JDK 17 исправления нет) и после краша не стартует до запуска с -clean. Убери флаг "
                         f"из args в {products} при закрытом EDT"))
    return findings or [(OK, "EDT: аргументы JVM", f"без {EDT_BAD_JVM_FLAG}")]


STUCK_SHELL_HOURS = 2


def stuck_git_shells(procs, git_root, ancestors=(), hours=STUCK_SHELL_HOURS):
    """[(pid, часов)] — bash.exe/sh.exe из каталога установки Git, живущие дольше `hours`,
    без дочерних процессов и без CPU за время замера. Предки текущего процесса (своя сессия
    Claude Code, терминал) не считаются. procs: [{"Id", "Path", "Age", "Children", "CpuDelta"}]."""
    root = str(git_root or "").replace("/", "\\").rstrip("\\").lower()
    if not root:
        return []
    out = []
    for p in procs or []:
        path = (p.get("Path") or "").replace("/", "\\").lower()
        if (path.startswith(root + "\\") and (p.get("Age") or 0) >= hours
                and p.get("Id") not in ancestors and not p.get("Children")
                and (p.get("CpuDelta") or 0) < 0.05):
            out.append((p.get("Id"), round(p["Age"], 1)))
    return out


def _ancestors(parents: dict, pid: int) -> set:
    seen = set()
    while pid and pid not in seen:
        seen.add(pid)
        pid = parents.get(pid)
    return seen


def _git_root():
    """Каталог установки Git: ближайший предок git.exe из PATH, где есть usr/bin/sh.exe
    (git.exe лежит и в Git/cmd, и в Git/mingw64/bin)."""
    git = shutil.which("git")
    if not git:
        return None
    for d in Path(git).resolve().parents:
        if (d / "usr" / "bin" / "sh.exe").is_file():
            return d
    return None


_STUCK_PS = (
    "$all = @(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId);"
    "$sh = @(Get-Process bash,sh -ErrorAction SilentlyContinue | Where-Object { $_.Path });"
    "$c1 = @{}; foreach ($p in $sh) { $c1[$p.Id] = $p.TotalProcessorTime.TotalSeconds };"
    "Start-Sleep -Seconds 2;"
    "$procs = @(foreach ($p in $sh) { $q = Get-Process -Id $p.Id -ErrorAction SilentlyContinue;"
    " if (-not $q) { continue };"
    " [pscustomobject]@{ Id = $p.Id; Path = $p.Path; Age = ((Get-Date) - $p.StartTime).TotalHours;"
    " CpuDelta = $q.TotalProcessorTime.TotalSeconds - $c1[$p.Id];"
    " Children = @($all | Where-Object { $_.ParentProcessId -eq $p.Id }).Count } });"
    "[pscustomobject]@{ procs = $procs;"
    " parents = @($all | ForEach-Object { ,@($_.ProcessId, $_.ParentProcessId) }) }"
    " | ConvertTo-Json -Compress -Depth 4")


def check_stuck_git_shells():
    """Зависшие bash.exe Git держат общую память MSYS: любой sh/bash Git падает
    «add_item (...) failed, errno 1», git-хуки не запускаются. Только Windows; командные строки
    не читаем и не печатаем (в них бывают пароли), процессы не завершаем и команду завершения
    не подсказываем: долгоживущий bash бывает и открытым терминалом."""
    if os.name != "nt":
        return []
    name = "Git: зависшие bash.exe"
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", _STUCK_PS],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        data = json.loads(out) if out else {}
        procs = data.get("procs") or []
        procs = [procs] if isinstance(procs, dict) else procs
        parents = {int(a): int(b) for a, b in (data.get("parents") or []) if a is not None}
    except Exception as e:
        return [(WARN, name, f"не смог проверить ({type(e).__name__})")]
    stuck = stuck_git_shells(procs, _git_root(), _ancestors(parents, os.getpid()))
    if not stuck:
        return [(OK, name, f"нет простаивающих bash/sh Git старше {STUCK_SHELL_HOURS} ч")]
    pids = ", ".join(f"{pid} ({age} ч)" for pid, age in stuck)
    return [(WARN, name, f"простаивают дольше {STUCK_SHELL_HOURS} ч (без дочерних, без CPU): {pids}. "
                         "Если MSYS-команды и git-хуки падают «add_item ... errno 1» — закрой окна Git Bash "
                         "и терминалы, которым эти PID принадлежат, или заверши процессы в диспетчере "
                         "задач, сверив, что это не рабочий терминал. Проверка: "
                         "& 'C:\\Program Files\\Git\\usr\\bin\\sh.exe' -c 'echo ok'")]


def check_prereqs(needs_java=True):
    """java — BAD только если её требует сервер из .mcp.json (у профиля analyst bsl-platform нет);
    claude CLI — всегда WARN: десктоп-приложению он не нужен, только работе из терминала."""
    res = []
    for c, hint, required in [
            ("git", "winget install Git.Git", True), ("uv", "https://astral.sh/uv", True),
            ("java", "нужен JRE/JDK (EDT его ставит)", needs_java),
            ("claude", "Claude Code CLI — нужен только для работы из терминала, приложению не нужен", False),
            ("rg", "ripgrep: winget install BurntSushi.ripgrep.MSVC", True)]:
        if shutil.which(c):
            res.append((OK, f"prereq {c}", "найден"))
        elif required:
            res.append((BAD, f"prereq {c}", f"НЕ найден — {hint}"))
        else:
            why = "" if c == "claude" else " (текущему .mcp.json не нужна)"
            res.append((WARN, f"prereq {c}", f"не найден{why} — {hint}"))
    # git-lfs — нужен НЕ всем: только репозиториям с LFS (filter=lfs в .gitattributes). Глобальный
    # pre-push (scripts/git-hooks/pre-push) в таком репозитории остановит push без git-lfs, иначе
    # уехали бы указатели вместо файлов. Поэтому WARN, а не BAD: на машине без LFS-репозиториев
    # отсутствие git-lfs ничему не мешает.
    if shutil.which("git-lfs"):
        res.append((OK, "prereq git-lfs", "найден"))
    else:
        res.append((WARN, "prereq git-lfs", "НЕ найден — нужен только репозиториям с LFS "
                                            "(winget install GitHub.GitLFS, затем git lfs install); "
                                            "в них push будет остановлен глобальным pre-push"))
    if os.name == "nt":
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "$PSVersionTable.PSVersion.Major"], capture_output=True, text=True, timeout=15)
            major = (out.stdout or "").strip()
            res.append((OK if major.isdigit() and int(major) >= 5 else WARN,
                        "PowerShell", f"версия major={major or '?'} (нужно ≥5)"))
        except Exception as e:
            res.append((WARN, "PowerShell", f"не смог определить ({type(e).__name__})"))
    return res


def check_server(plan: dict, env: dict):
    name = plan["name"]
    missing = [v for v in plan["needs_env"] if not env.get(v)]
    if plan["kind"] in ("http", "sse"):
        if missing:
            return (BAD, f"mcp {name} ({plan['kind']})", f"не задан env: {', '.join(missing)}")
        if not plan["target"]:
            return (BAD, f"mcp {name}", "пустой URL")
        ok, detail = _http_ok(plan["target"], plan.get("headers"))
        return (OK if ok else BAD, f"mcp {name} ({plan['kind']})", f"{plan['target']}: {detail}")
    # stdio
    if plan["command"] and not shutil.which(plan["command"]) and not Path(plan["command"]).exists():
        return (BAD, f"mcp {name} (stdio)", f"команда '{plan['command']}' не найдена")
    if plan["file"] and not Path(plan["file"]).exists():
        return (BAD, f"mcp {name} (stdio)", f"файл не найден: {plan['file']}"
                + (" — задай env" if missing else ""))
    if missing:
        return (WARN, f"mcp {name} (stdio)", f"не задан env: {', '.join(missing)}")
    return (OK, f"mcp {name} (stdio)", "команда и файл на месте")


def _workspace_root(path):
    """Match a worktree (.git can be a file) without invoking Git or reading its configs."""
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return candidate
    return path


def _is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _regular_local_file(path):
    if str(path).startswith(("//", "\\")):
        raise ValueError("network path")
    for parent in reversed(path.parents):
        if _is_link(parent.lstat()):
            raise ValueError("linked directory")
    info = path.lstat()
    if _is_link(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular local file")
    return True


def _small_text(path):
    _regular_local_file(path)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, encoding="utf-8-sig") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("not a regular local file")
        text = file.read(1024 * 1024 + 1)
    if len(text) > 1024 * 1024:
        raise ValueError("configuration too large")
    return text


def _local_file_present(path):
    try:
        return _regular_local_file(path)
    except (OSError, ValueError):
        return False


def _workspace_config(path):
    try:
        if path.suffix == ".toml":
            import tomllib
            data = tomllib.loads(_small_text(path))
        else:
            data = json.loads(_small_text(path))
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError):
        return None


def _workspace_rules(base, target, agent):
    files = ("AGENTS.md", "CLAUDE.md") if agent == "claude" else ("AGENTS.md",)
    missing, different = [], []
    try:
        for name in files:
            try:
                if _small_text(target / name) != _small_text(base / name):
                    different.append(name)
            except FileNotFoundError:
                missing.append(name)
    except (OSError, UnicodeError, ValueError):
        return {"status": "not_checked", "action": "Проверь, читаются ли файлы правил проекта."}
    if missing:
        return {"status": "not_connected", "missing": missing,
                "action": "Проверь вывод onboard с этим рабочим каталогом; не заменяй существующие правила."}
    if different:
        return {"status": "custom_unchecked", "custom": different,
                "action": "Сохрани правила проекта; в клиенте проверь, что они подключают нужные правила Toolkit."}
    return {"status": "artifact_unchecked",
            "action": "В клиенте открой этот каталог и проверь, что правила прочитаны в новой сессии."}


def _workspace_skills(base, target, agent):
    source = base / "core" / "skills"
    roots = [target / (".claude" if agent == "claude" else ".agents") / "skills"]
    if agent == "claude":
        roots.append(Path.home() / ".claude" / "skills")
    required = {p.parent.name for p in source.glob("*/SKILL.md")}
    if not required:
        return {"status": "not_checked", "action": "Не найден каталог навыков исходного Toolkit."}
    paths = {name: [root / name / "SKILL.md" for root in roots] for name in required}
    project = {name for name, entries in paths.items() if _local_file_present(entries[0])}
    visible = {name for name, entries in paths.items() if any(_local_file_present(p) for p in entries)}
    missing = sorted(required - visible)
    different, unreadable = set(), set()
    for name in sorted(visible):
        try:
            expected = _small_text(source / name / "SKILL.md")
            for installed in paths[name]:
                if _local_file_present(installed) and _small_text(installed) != expected:
                    different.add(name)
        except (OSError, UnicodeError, ValueError):
            unreadable.add(name)
    if missing:
        state, action = ("not_connected",
                         "Повтори onboard в целевом каталоге: он добавит отсутствующие навыки без замены существующих.")
    elif unreadable:
        state, action = ("not_checked", "Не все файлы навыков читаются; проверь их локально.")
    elif different:
        state, action = ("custom_unchecked",
                         "Часть SKILL.md отличается от текущего Toolkit. Сохрани локальные правки и проверь нужный навык в клиенте.")
    else:
        state, action = ("artifact_unchecked",
                         "В новой сессии проверь доступность нужного навыка; файлы не доказывают его загрузку.")
    return {"status": state, "project_count": len(project), "available_count": len(visible),
            "expected_count": len(required), "missing": missing,
            "different_count": len(different), "unreadable_count": len(unreadable), "action": action}


def _workspace_mcp(target, agent):
    path = target / ".mcp.json" if agent == "claude" else target / ".codex" / "config.toml"
    cfg = _workspace_config(path)
    if cfg is None:
        return {"status": "not_checked", "action": "Проверь формат " + str(path.relative_to(target)) + "."}
    servers = cfg.get("mcpServers" if agent == "claude" else "mcp_servers", {})
    server = servers.get("onec-code") if isinstance(servers, dict) else None
    if isinstance(server, dict) and server.get("enabled") is False:
        return {"status": "not_connected", "action": "onec-code отключён в настройках этого проекта."}
    if isinstance(server, dict) and (server.get("url") or server.get("command")):
        return {"status": "configured_unchecked",
                "action": "В выбранном клиенте проверь список MCP; внешний адрес не опрашивался."}
    return {"status": "not_connected",
            "action": ("Проверь MCP в Codex: .mcp.json относится к Claude, а не к конфигурации Codex."
                       if agent == "codex" else "Проверь проектный .mcp.json и подтверждение MCP в Claude.")}


def _workspace_git_hooks(target):
    """Static hook location; do not start Git, source includes or inspect worktree pointers."""
    git_dir = target / ".git"
    if not git_dir.is_dir() or git_dir.is_symlink() or any(
        name.startswith("GIT_CONFIG") or name in {"GIT_DIR", "GIT_WORK_TREE"} for name in os.environ
    ):
        return None
    home = Path.home()
    global_xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "git" / "config"
    system = (Path(os.environ.get("PROGRAMDATA") or "C:/ProgramData") / "Git" / "config"
              if os.name == "nt" else Path("/private/etc/gitconfig" if sys.platform == "darwin" else "/etc/gitconfig"))
    location = None
    for path in (system, global_xdg, home / ".gitconfig", git_dir / "config"):
        try:
            cfg = configparser.RawConfigParser(strict=False)
            cfg.read_string(_small_text(path))
            if any(section.lower().startswith("include") for section in cfg.sections()):
                return None
            by_name = {section.casefold(): section for section in cfg.sections()}
            if cfg.getboolean(by_name.get("extensions", "extensions"), "worktreeconfig", fallback=False):
                return None
            setting = cfg.get(by_name.get("core", "core"), "hookspath", fallback=None)
            if setting is not None:
                location = setting.strip().strip('"')
        except FileNotFoundError:
            continue
        except (OSError, ValueError, UnicodeError, configparser.Error):
            return None
    if location is None:
        return git_dir / "hooks"
    if not location or location.startswith(("//", "\\")):
        return None
    return target / Path(location).expanduser()


def _workspace_optional(target, agents, expected):
    result = {k: {"status": "not_selected"} for k in ("git-hooks", "codex-review", "discipline")}
    if "git-hooks" in expected:
        hooks = _workspace_git_hooks(target)
        if hooks is None:
            result["git-hooks"] = {"status": "not_checked", "action": "Укажи Git-корень и проверь core.hooksPath."}
        else:
            try:
                files = ("commit-msg", "pre-commit", "pre-push")
                present = [name for name in files if _local_file_present(hooks / name)
                           and "claude-no-coauthor" in _small_text(hooks / name)[:1024]]
            except (OSError, ValueError, UnicodeError):
                present = []
            result["git-hooks"] = {
                "status": "artifact_unchecked" if len(present) == len(files) else "not_connected",
                "present": present, "action": "Проверь выбранные хуки на отдельном тестовом коммите; проверка их не запускала.",
            }
    if {"codex-review", "discipline"} & expected and "claude" not in agents:
        for name in sorted({"codex-review", "discipline"} & expected):
            result[name] = {"status": "not_checked", "action": "Эта проверка относится к профилю Claude."}
        return result
    if {"codex-review", "discipline"} & expected:
        home = Path.home() / ".claude"
        project = target / ".claude"
        settings = [_workspace_config(p) for p in
                    (home / "settings.json", project / "settings.json", project / "settings.local.json")]
        if "codex-review" in expected:
            plugin = "codex@openai-codex"
            enabled = None
            for cfg in settings:
                plugins = cfg.get("enabledPlugins") if cfg else None
                if isinstance(plugins, dict) and plugin in plugins:
                    enabled = plugins[plugin]
            registry = _workspace_config(home / "plugins" / "installed_plugins.json")
            installed = registry.get("plugins", {}) if registry else {}
            result["codex-review"] = {
                "status": ("not_checked" if registry is None or any(c is None for c in settings)
                           else "configured_unchecked" if enabled is True and isinstance(installed, dict)
                           and bool(installed.get(plugin)) else "not_connected"),
                "action": "Проверь плагин в открытом Claude. Вход, сеть и второе мнение не проверялись.",
            }
        if "discipline" in expected:
            def commands(cfg):
                hooks = cfg.get("hooks", {}) if cfg else {}
                entries = hooks.get("Stop", []) if isinstance(hooks, dict) else []
                for item in entries if isinstance(entries, list) else []:
                    if isinstance(item, dict) and isinstance(item.get("hooks"), list):
                        yield from (h.get("command", "") for h in item["hooks"] if isinstance(h, dict))
            found = any("discipline_gate.py" in c for cfg in settings for c in commands(cfg) if isinstance(c, str))
            result["discipline"] = {
                "status": "not_checked" if any(c is None for c in settings) else "configured_unchecked" if found else "not_connected",
                "action": "Проверь выбранный Stop-хук в новой сессии Claude; он не запускался.",
            }
    return result


def workspace_readiness(workdir, agent, expected, session_root=None):
    if any(str(path).startswith(("//", "\\")) for path in (workdir, session_root) if path):
        raise ValueError("readiness requires local paths")
    target = workdir.resolve(strict=True)
    if not target.is_dir():
        raise ValueError("target is not a directory")
    shell = (session_root or Path.cwd()).resolve(strict=True)
    if not shell.is_dir():
        raise ValueError("session root is not a directory")
    actual_target = _workspace_root(target)
    current = shell if session_root else _workspace_root(shell)
    base = Path(__file__).resolve().parents[1]
    agents = (agent,) if agent != "auto" else ("claude", "codex")
    state = ("target_under_project_root" if actual_target != target else
             "different_root" if current != target and shell != target else "matching_root_unchecked")
    return {
        "workspace": {"target": str(target), "root_hint": str(actual_target), "opened_hint": str(current),
                      "status": state, "session_verified": False,
                      "action": "Открой корень нужного проекта в выбранном клиенте. Путь терминала не доказывает, что сессия открыта там."},
        "agents": {a: {"rules": _workspace_rules(base, target, a), "skills": _workspace_skills(base, target, a),
                       "mcp": _workspace_mcp(target, a)} for a in agents},
        "optional": _workspace_optional(target, agents, expected),
    }


def _print_readiness(report):
    labels = {
        "different_root": "указан другой открытый каталог", "target_under_project_root": "цель внутри Git-проекта, проверь выбор корня",
        "matching_root_unchecked": "путь совпадает, загрузка в клиенте не проверена",
        "artifact_unchecked": "файлы найдены, загрузка не проверена",
        "configured_unchecked": "настроено, запуск не проверен",
        "custom_unchecked": "локальная настройка, её подключение не проверено",
        "not_connected": "не подключено", "not_selected": "не выбрано", "not_checked": "не проверено",
    }
    location = report["workspace"]
    print(f"Цель: {location['target']}; открытый/текущий каталог: {location['opened_hint']}")
    if location["root_hint"] != location["target"]:
        print(f"Корень проекта: {location['root_hint']}")
    print(f"Рабочий каталог: {labels[location['status']]}. {location['action']}")
    for agent, rows in report["agents"].items():
        for key, label in (("rules", "правила"), ("skills", "навыки"), ("mcp", "MCP")):
            row = rows[key]
            count = (f" ({row['project_count']} в проекте, {row['available_count']}/{row['expected_count']} всего, "
                     f"отличается: {row['different_count']}, не прочитано: {row['unreadable_count']})"
                     if key == "skills" and "expected_count" in row else "")
            print(f"{agent} {label}: {labels[row['status']]}{count}. {row['action']}")
    for name, row in report["optional"].items():
        print(f"{name}: {labels[row['status']]}. {row.get('action', '')}".rstrip())


def main():
    # Windows-консоль нередко в cp1251 → печать '≥'/кириллицы падала UnicodeEncodeError. Форсим UTF-8.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser(description="health-check окружения Claude Code для 1С")
    ap.add_argument("--local-only", action="store_true", help="сверить локальные инструменты, не проверять сетевые MCP")
    ap.add_argument("--config", help="путь к .mcp.json (по умолчанию ./.mcp.json)")
    ap.add_argument("--base", help="строка соединения КОНКРЕТНОЙ базы — проверить её маску "
                                   "защиты от опасных действий (подключение не выполняется; "
                                   "по всем базам контура доктор не ходит намеренно)")
    ap.add_argument("--readiness", action="store_true", help="проверить рабочий каталог и статические настройки, не запускать MCP")
    ap.add_argument("--workdir", type=Path, help="целевой корень проекта для --readiness")
    ap.add_argument("--session-root", type=Path, help="путь открытого клиентом каталога, если известен")
    ap.add_argument("--agent", choices=("auto", "claude", "codex"), default="auto")
    ap.add_argument("--expect", choices=("git-hooks", "codex-review", "discipline"), action="append", default=[])
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ns = ap.parse_args()
    if ns.readiness:
        if ns.config or ns.base:
            ap.error("--readiness проверяет конфиги целевого проекта; --config и --base недоступны")
        try:
            report = workspace_readiness(ns.workdir or Path.cwd(), ns.agent, set(ns.expect), ns.session_root)
        except (OSError, ValueError):
            print("Рабочий каталог не проверен: укажи существующий локальный путь.", file=sys.stderr)
            sys.exit(2)
        if ns.format == "json":
            print(json.dumps(report, ensure_ascii=False))
        else:
            _print_readiness(report)
        sys.exit(0)
    if ns.workdir or ns.session_root or ns.agent != "auto" or ns.expect or ns.format != "text":
        ap.error("параметры рабочего каталога и клиента требуют --readiness")
    if ns.local_only and ns.base:
        ap.error("--base не используется с --local-only")
    env = dict(os.environ)
    results = []

    cfg = Path(ns.config) if ns.config else Path.cwd() / ".mcp.json"
    servers, cfg_err = {}, None
    if cfg.exists():
        try:
            servers = json.loads(cfg.read_text(encoding="utf-8")).get("mcpServers", {})
            if not isinstance(servers, dict) or not all(isinstance(v, dict) for v in servers.values()):
                raise ValueError("mcpServers должен быть объектом {имя: {command, args, env}}")
        except Exception as e:
            servers, cfg_err = {}, e
    java_commands = [str(server.get("command", "")) for server in servers.values()
                     if Path(str(server.get("command", ""))).stem.lower() == "java"]
    # In local-only mode explicit Java binaries are checked with their MCP block, not against PATH.
    needs_java = any(not Path(command).is_absolute() for command in java_commands) if ns.local_only else bool(java_commands)
    prereqs = check_prereqs(needs_java)
    if ns.local_only and java_commands and not needs_java:
        prereqs = [row for row in prereqs if row[1] != "prereq java"]
    results += prereqs
    if not ns.local_only:
        results += check_unsafe_action_protection(ns.base)
    results += check_com_connector()
    results += check_edt_jvm_flags()
    results += check_stuck_git_shells()

    if not cfg.exists():
        results.append((BAD, ".mcp.json", f"не найден в {cfg} — запусти onboard или перейди в рабочий каталог"))
    elif cfg_err is not None:
        results.append((BAD, ".mcp.json", f"не разобран: {cfg_err}"))
    else:
        try:
            for nm, spec in servers.items():
                if ns.local_only and spec.get("type") in ("http", "sse"):
                    results.append((WARN, f"mcp {nm}", "добавлен ранее, связь не проверена"))
                else:
                    plan = plan_for_server(nm, spec, env)
                    if ns.local_only and any(
                        str(plan.get(key) or "").startswith(("//", "\\"))
                        for key in ("command", "file")
                    ):
                        results.append((WARN, f"mcp {nm}", "сетевой путь, связь не проверена"))
                    else:
                        results.append(check_server(plan, env))
            results.append((OK, ".mcp.json", f"{len(servers)} серверов: {', '.join(servers)}"))
        except Exception as e:
            results.append((BAD, ".mcp.json", f"не разобран: {e}"))

    src_dir = env.get("ONEC_SRC_DIR")
    if src_dir and ns.local_only and src_dir.startswith(("//", "\\")):
        results.append((WARN, "env ONEC_SRC_DIR", "сетевой путь, связь не проверена"))
    elif src_dir:
        ok = Path(src_dir).exists()
        results.append((OK if ok else WARN, "env ONEC_SRC_DIR",
                        env["ONEC_SRC_DIR"] + ("" if ok else " — каталог не существует")))

    mark = {OK: "[ OK ]", WARN: "[ !  ]", BAD: "[FAIL]"}
    print("=== doctor: окружение Claude Code для 1С ===")
    for status, name, detail in results:
        print(f"{mark[status]} {name}: {detail}")
    bad = sum(1 for s, _, _ in results if s == BAD)
    warn = sum(1 for s, _, _ in results if s == WARN)
    print(f"--- итог: {len(results)-bad-warn} ok, {warn} предупреждений, {bad} проблем ---")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
