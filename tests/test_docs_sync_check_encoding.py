"""docs_sync_check не падает, когда кодировка консоли не умеет «⚠» (Windows cp1251)."""
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "docs_sync_check.py"


def test_warning_prints_under_cp1251_console(tmp_path):
    def git(*a):
        subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "README.md").write_text("# r\n", encoding="utf-8")   # без README предупреждения нет
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "new_tool.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "scripts/new_tool.py")
    env = {**os.environ, "PYTHONIOENCODING": "cp1251"}
    r = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(tmp_path), "--staged"],
                       capture_output=True, env=env, check=False)
    assert r.returncode == 0, r.stderr.decode("cp1251", "replace")
    assert b"docs-sync" in r.stdout
