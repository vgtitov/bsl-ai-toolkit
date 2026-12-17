import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "public_check.py"


def run(*a, inp=None):
    return subprocess.run([sys.executable, str(SCRIPT), *a], capture_output=True, text=True, input=inp)


def test_self_test():
    assert "self-test ok" in run("--self-test").stdout


def test_clean_and_dirty_exit_codes(tmp_path):
    sl = tmp_path / "s.txt"
    sl.write_text("# коммент\nВымышленнаяОрг\n/конкурент\\d+/\n", encoding="utf-8")
    assert run("-", "--stoplist", str(sl), inp="Чистый текст про nonNegative.").returncode == 0
    assert run("-", inp="чисто", ).returncode == 2
    assert run("-", "--allow-no-stoplist", inp="чисто").returncode == 0
    r = run("-", "--stoplist", str(sl), inp="ок\nмы в вымышленнаяорг\n")
    assert r.returncode == 1 and "строка 2: стоп-лист" in r.stdout and "вымышленнаяорг" not in r.stdout.lower().replace("строка 2: стоп-лист", "")
    assert run("-", "--stoplist", str(sl), inp="как у Конкурент7").returncode == 1


def test_missing_file():
    assert run("/нет/такого.md").returncode == 2


def test_json_reports_only_line_and_kind(tmp_path: Path) -> None:
    """Keep matches and the manual checklist out of machine output."""
    stop = tmp_path / "list.txt"
    stop.write_text("SyntheticMarker", encoding="utf-8")
    for data, code, status, findings in [
        ("OK", 0, "clean", []),
        ("OK\nSyntheticMarker", 1, "findings", [{"line": 2, "kind": "стоп-лист"}]),
    ]:
        proc = run("--json", "-", "--stoplist", str(stop), inp=data)
        assert proc.returncode == code and not proc.stderr
        assert json.loads(proc.stdout) == {
            "schema_version": 1, "check": "public", "status": status,
            "findings": findings, "error": None, "stoplist_loaded": True,
        }


def test_json_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalid input must never look clean or expose file contents or paths."""
    monkeypatch.delenv("PUBLIC_STOPLIST", raising=False)
    bad = tmp_path / "SyntheticMarker"
    bad.write_text("/[/", encoding="utf-8")
    invalid = tmp_path / "invalid"
    invalid.write_bytes(b"\xff")
    for args, reason in [
        ([], "usage"), (["--help"], "usage"), (["--self-test"], "usage"),
        (["-"], "stoplist_required"), ([str(tmp_path / "missing")], "input"),
        (["-", "--stoplist", str(bad)], "input"),
        ([str(invalid)], "input"),
    ]:
        proc = run("--json", *args, inp="OK")
        assert proc.returncode == 2 and not proc.stderr
        result = json.loads(proc.stdout)
        assert result["status"] == "error" and result["error"] == reason
        assert result["findings"] == [] and str(tmp_path) not in proc.stdout


def test_json_explicit_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinguish a reduced check from a full check."""
    monkeypatch.delenv("PUBLIC_STOPLIST", raising=False)
    proc = run("--json", "-", "--allow-no-stoplist", inp="OK")
    assert proc.returncode == 0 and not proc.stderr
    assert json.loads(proc.stdout)["stoplist_loaded"] is False
