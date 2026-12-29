"""Чистка кэшей 1С: что удаляется, что нет, и хук раз в сутки."""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location("onec_cleanup", ROOT / "scripts" / "onec_cleanup.py")
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)

OLD = "11111111-2222-3333-4444-555555555551"
FRESH = "11111111-2222-3333-4444-555555555552"
BUSY = "11111111-2222-3333-4444-555555555553"
GB = 2 ** 30


def _dir(root, name, days):
    d = root / name / "Config"
    d.mkdir(parents=True)
    f = d / "data.bin"
    f.write_bytes(b"x" * 1000)
    t = time.time() - days * 86400
    for p in (f, d, d.parent):
        os.utime(p, (t, t))
    return f


@pytest.mark.skipif(os.name != "nt", reason="PowerShell и блокировка файлов Windows")
def test_only_own_idle_cache_is_removed(tmp_path):
    root, work = tmp_path / "кэш 1cv8", tmp_path / "onec-work"
    _dir(root, OLD, 5), _dir(root, FRESH, 0), _dir(root, "conf", 50)
    _dir(work, "старый прогон", 30), _dir(work, "smoke", 30), _dir(work, "свежий", 1)
    busy = _dir(root, BUSY, 5)
    dirs = {"root": str(root), "work": str(work)}

    r = m.run("", do=False, **dirs)
    assert (r["all"], r["old"], r["freed"]) == (3000, 2000, 0)
    assert [w["n"] for w in r["work"]] == ["старый прогон"]
    with open(busy, "rb"):
        r = m.run("", do=True, **dirs)
    assert (r["freed"], r["busy"]) == (1000, 1)
    assert sorted(p.name for p in root.iterdir()) == sorted([FRESH, BUSY, "conf"])
    assert (work / "старый прогон").exists()                       # папки прогонов — только по имени
    r = m.run("", do=False, remove=["старый прогон"], **dirs)
    assert r["removed"] == ["старый прогон"] and sorted(p.name for p in work.iterdir()) == ["smoke", "свежий"]


def test_remote_command_fits_cmd_line():
    import base64
    assert len(base64.b64encode(m.script(True, ["x" * 100]).encode("utf-16-le"))) < 8000


def _result(**kw):
    return {"free": 50 * GB, "all": 0, "old": 0, "freed": 0, "busy": 0, "work": [], "removed": [], **kw}


def test_notice_only_when_there_is_something_to_say():
    assert m.notice({"h": _result(), "g": {"error": "нет ответа"}}) == ""
    assert "удалено старых кэшей 5.0 ГБ" in m.notice({"h": _result(freed=5 * GB, all=6 * GB)})
    assert "МАЛО МЕСТА" in m.notice({"h": _result(free=GB)})
    assert "run1" in m.notice({"h": _result(work=[{"n": "run1", "b": 2 * GB, "d": 9}])})


def test_hook_runs_once_a_day_and_shows_result_once(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "STATE", tmp_path / "state.json")
    monkeypatch.delenv("ONEC_CLEANUP", raising=False)
    calls, t = [], 1_000_000_000
    assert m.hook(["", "h"], now=t, spawn=calls.append) == "" and calls == [["", "h"]]
    monkeypatch.setattr(m, "run", lambda h, do: _result(freed=GB))
    m.background(["", "h"])
    assert "удалено" in m.hook(["", "h"], now=t + 60, spawn=calls.append)
    assert m.hook(["", "h"], now=t + 120, spawn=calls.append) == "" and len(calls) == 1
    m.hook(["", "h"], now=t + 21 * 3600, spawn=calls.append)
    assert len(calls) == 2
    monkeypatch.setenv("ONEC_CLEANUP", "off")
    assert m.hook(["h"], now=t + 90 * 86400, spawn=calls.append) == "" and len(calls) == 2


def test_hook_reports_host_unreachable_for_days(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "STATE", tmp_path / "state.json")
    monkeypatch.delenv("ONEC_CLEANUP", raising=False)
    t = 1_000_000_000
    m.hook(["h"], now=t, spawn=lambda _: None)
    assert "нет связи" in m.hook(["h"], now=t + 4 * 86400, spawn=lambda _: None)


def test_install_keeps_other_hooks_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    other = {"hooks": [{"type": "command", "command": "echo hi"}]}
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"hooks": {"SessionStart": [other]}, "x": 1}), encoding="utf-8")
    m.main(["install", "--host", "term"]), m.main(["install", "--host", "term"])
    groups = json.loads(f.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    assert groups[0] == other and len(groups) == 2 and 'hook --host "term"' in groups[1]["hooks"][0]["command"]
    m.main(["uninstall"])
    assert json.loads(f.read_text(encoding="utf-8")) == {"hooks": {"SessionStart": [other]}, "x": 1}


@pytest.mark.parametrize("argv", [["work", "--remove", r"..\x"], ["work", "--remove", "smoke"], ["work"],
                                  ["clean", "--remove", "a"], ["clean", "--host", "-oProxyCommand=x"]])
def test_unsafe_arguments_are_refused(argv):
    with pytest.raises(SystemExit):
        m.main(argv)


PROTECTED_NAMES = ["smoke", "SMOKE", "Smoke", "point_sync", "POINT_SYNC", "Point_Sync"]


@pytest.mark.parametrize("name", PROTECTED_NAMES + ["smoke.", "Smoke ."])
def test_protected_names_are_refused_before_run(monkeypatch, name):
    monkeypatch.setattr(m, "run", lambda *a, **k: pytest.fail("до PowerShell дойти не должно"))
    with pytest.raises(SystemExit):
        m.main(["work", "--remove", f"старый,{name}"])


@pytest.mark.skipif(os.name != "nt", reason="PowerShell и регистр имён Windows")
@pytest.mark.parametrize("on_disk", [("smoke", "point_sync"), ("SMOKE", "Point_Sync")])
def test_protected_dirs_survive_removal_in_powershell(tmp_path, on_disk):
    """Имена уходят прямо в PowerShell, мимо проверки в main: правило обязано сработать и в момент удаления."""
    import subprocess
    work, outside = tmp_path / "onec-work", tmp_path / "outside"
    files = [_dir(work, n, 30) for n in on_disk] + [_dir(outside, "чужое", 30)]
    _dir(work, "старый", 30)
    # ссылки внутри удаляемой папки: удалить нужно саму ссылку, а не то, на что она указывает
    for i, target in enumerate([work / on_disk[0], outside / "чужое"]):
        subprocess.run(["cmd", "/c", "mklink", "/J", str(work / "старый" / f"link{i}"), str(target)],
                       check=True, capture_output=True)
    dirs = {"root": str(tmp_path / "нет"), "work": str(work)}
    r = m.run("", do=True, remove=[*PROTECTED_NAMES, "smoke.", "старый"], **dirs)
    assert r["removed"] == ["старый"]
    assert sorted(p.name for p in work.iterdir()) == sorted(on_disk)
    assert all(f.read_bytes() == b"x" * 1000 for f in files)
    assert r["work"] == []                                   # и в списке «можно удалить» их нет
