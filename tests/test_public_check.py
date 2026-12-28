import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "public_check.py"
ROOT = SCRIPT.parent.parent


def run(*a, inp=None, cwd=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *a], capture_output=True, text=True,
        input=inp, cwd=cwd)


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


def test_json_staged_and_range_modes_scan_synthetic_git_content(
        tmp_path: Path) -> None:
    """Publication checks see both staged files and a proposed PR range."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (("git", "init", "-q"), ("git", "config", "user.email", "test" + "@" + "example" + ".invalid"),
                 ("git", "config", "user.name", "Synthetic Test")):
        subprocess.run(args, cwd=repo, check=True)
    payload = repo / "payload.txt"
    payload.write_text("clean\n", encoding="utf-8")
    subprocess.run(("git", "add", "payload.txt"), cwd=repo, check=True)
    subprocess.run(("git", "commit", "-qm", "base"), cwd=repo, check=True)
    base = subprocess.run(("git", "rev-parse", "HEAD"), cwd=repo, text=True,
                          capture_output=True, check=True).stdout.strip()
    stop = tmp_path / "private-stoplist.txt"
    marker = "SyntheticPrivacy" + "Marker"
    payload.write_text(marker + "\n", encoding="utf-8")
    subprocess.run(("git", "add", "payload.txt"), cwd=repo, check=True)
    stop.write_text(marker + "\n", encoding="utf-8")
    staged = run("--json", "--staged", "--stoplist", str(stop), cwd=repo)
    assert staged.returncode == 1
    assert json.loads(staged.stdout)["findings"]
    subprocess.run(("git", "commit", "-qm", "synthetic marker"), cwd=repo, check=True)
    ranged = run("--json", "--git-diff", base, "--stoplist", str(stop), cwd=repo)
    assert ranged.returncode == 1
    assert marker not in staged.stdout + ranged.stdout
    marker_head = subprocess.run(("git", "rev-parse", "HEAD"), cwd=repo, text=True,
                                 capture_output=True, check=True).stdout.strip()
    payload.write_text("clean\n", encoding="utf-8")
    subprocess.run(("git", "add", "payload.txt"), cwd=repo, check=True)
    subprocess.run(("git", "commit", "-qm", "remove synthetic marker"), cwd=repo, check=True)
    removed = run("--json", "--git-diff", marker_head, "--stoplist", str(stop), cwd=repo)
    assert removed.returncode == 1


def test_staged_generic_check_ignores_unchanged_baseline_but_private_check_does_not(
        tmp_path: Path) -> None:
    """Generic rules cover proposed additions; exact private rules cover a staged snapshot."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (("git", "init", "-q"), ("git", "config", "user.email", "test" + "@" + "example" + ".invalid"),
                 ("git", "config", "user.name", "Synthetic Test")):
        subprocess.run(args, cwd=repo, check=True)
    payload = repo / "payload.txt"
    marker = "SyntheticPrivacy" + "Marker"
    payload.write_text("endpoint " + "10" + ".1.2.3\n" + marker + "\nkeep\n", encoding="utf-8")
    subprocess.run(("git", "add", "payload.txt"), cwd=repo, check=True)
    subprocess.run(("git", "commit", "-qm", "base"), cwd=repo, check=True)
    payload.write_text("endpoint " + "10" + ".1.2.3\n" + marker + "\nchanged\n", encoding="utf-8")
    subprocess.run(("git", "add", "payload.txt"), cwd=repo, check=True)
    assert run("--json", "--staged", "--allow-no-stoplist", cwd=repo).returncode == 0
    stop = tmp_path / "private-stoplist.txt"
    stop.write_text(marker + "\n", encoding="utf-8")
    assert run("--json", "--staged", "--stoplist", str(stop), cwd=repo).returncode == 1


def test_phone_heuristic_ignores_xml_enumerations_and_uuid_structure() -> None:
    """Structured metadata is not a phone number; exact private rules still apply."""
    assert run("-", "--allow-no-stoplist", inp="<ent:WeekDays>1 2 3 4 5 6 7</ent:WeekDays>").returncode == 0  # public-check: synthetic-fixture
    identifier = "a" + "1234" + "5678" + "-12" + "34-12" + "34-12" + "34-123456789abc"
    assert run("-", "--allow-no-stoplist", inp=f'uuid="{identifier}"').returncode == 0


def test_generic_check_ignores_loopback_but_not_private_rules(tmp_path: Path) -> None:
    """Loopback is a public default; an exact private rule must still win."""
    loopback = "127" + ".0.0.1"
    assert run("-", "--allow-no-stoplist", inp=loopback).returncode == 0
    stop = tmp_path / "private-stoplist.txt"
    stop.write_text(loopback + "\n", encoding="utf-8")
    assert run("-", "--stoplist", str(stop), inp=loopback).returncode == 1


def test_long_uppercase_environment_identifier_is_not_a_token() -> None:
    identifier = "PUBLIC_" + "A" * 40
    assert run("-", "--allow-no-stoplist", inp=f"$env:{identifier} = 1").returncode == 0


def test_structural_exceptions_do_not_hide_credentials_or_generic_xml() -> None:
    credential = "ABCDEFGHIJKLMNOPQRSTUVWXYZ" + "0123456789ABCDE"
    assert run("-", "--allow-no-stoplist", inp="credential " + credential).returncode == 1
    assert run("-", "--allow-no-stoplist", inp=f'"{credential}" = "value"').returncode == 1
    phone = "+" + "123" + "456" + "789" + "01"
    assert run("-", "--allow-no-stoplist", inp=f"<phone>{phone}</phone>").returncode == 1


def test_synthetic_fixture_marker_does_not_disable_generic_detection() -> None:
    """A visible marker must never be usable to hide public-looking content."""
    address = "fixture" + "@example.invalid"
    text = f"{address} # public-check: synthetic-fixture"
    assert run("-", "--allow-no-stoplist", inp=text).returncode == 1


def test_partial_uuid_does_not_suppress_phone_heuristic() -> None:
    partial = "a" + "1234" + "5678" + "-12" + "34-12" + "34-12" + "34-123456789ab"
    assert run("-", "--allow-no-stoplist", inp=f'uuid="{partial}"').returncode == 1


def test_pr_workflow_runs_generic_public_diff_gate() -> None:
    """Public CI scans the proposed PR text without needing private rules."""
    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(
        encoding="utf-8")
    assert "fetch-depth: 0" in workflow
    assert "scripts/public_check.py --json --git-diff" in workflow
    assert "--allow-no-stoplist" in workflow
