"""CLI contract for machine-readable documentation checks."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "docs_sync_check.py"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def call(repo, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), *args],
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "cp1251"},
    )


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    return tmp_path


def test_clean_is_single_versioned_json_object(repo):
    result = call(repo, "--json", "--staged")
    assert result.returncode == 0
    assert result.stderr == b""
    assert json.loads(result.stdout) == {
        "schema_version": 1, "check": "docs-sync", "mode": "diff",
        "status": "clean", "findings": [], "error": None,
    }


@pytest.mark.parametrize(("strict", "code"), [(False, 0), (True, 1)])
def test_findings_preserve_strict_and_advisory_exit(repo, strict, code):
    (repo / "README.md").write_text("# Test\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "test_file.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "scripts/test_file.py")
    report = call(repo, "--json", *(["--strict"] if strict else []))
    assert report.returncode == code and report.stderr == b""
    payload = json.loads(report.stdout.decode("utf-8"))
    assert payload["status"] == "findings" and payload["error"] is None
    assert len(payload["findings"]) == 1
    assert "README.md" in payload["findings"][0]


@pytest.mark.parametrize("kind", ["invalid_base", "not_repo"])
def test_failed_git_is_not_an_empty_diff(tmp_path, kind):
    args = []
    if kind == "invalid_base":
        git(tmp_path, "init", "-q")
        git(tmp_path, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "base")
        clean = call(tmp_path, "--json", "--base", "HEAD")
        assert clean.returncode == 0 and json.loads(clean.stdout)["status"] == "clean"
        args = ["--base", "missing-ref"]
    report = call(tmp_path, "--json", *args)
    assert report.returncode == 2 and report.stderr == b""
    payload = json.loads(report.stdout)
    assert payload["status"] == "error" and payload["findings"] == []
    assert payload["error"]["code"] == "git_failed"


def test_invalid_base_in_text_mode_is_reported(repo):
    report = call(repo, "--base", "missing-ref")
    assert report.returncode == 2
    assert report.stdout == b"" and b"docs-sync:" in report.stderr


def test_audit_has_distinct_mode_and_reports_missing_key(repo):
    (repo / "scripts").mkdir()
    key = "DOCS_SYNC_TEST_KEY"
    (repo / "scripts" / "tiny.py").write_text(
        f"import os\nos.getenv({key!r})\n", encoding="utf-8"
    )
    report = call(repo, "--json", "--audit-env", "--strict")
    assert report.returncode == 1 and report.stderr == b""
    payload = json.loads(report.stdout)
    assert payload["mode"] == "audit-env" and payload["status"] == "findings"
    assert len(payload["findings"]) == 1 and key in payload["findings"][0]


def test_missing_audit_directory_is_not_clean(tmp_path):
    report = call(tmp_path / "missing", "--json", "--audit-env")
    assert report.returncode == 2 and report.stderr == b""
    assert json.loads(report.stdout)["error"]["code"] == "invalid_directory"
