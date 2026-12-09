"""Real Git refs and local Git push through the Toolkit hook."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
MDO = """<InformationRegister><name>Test</name>{}</InformationRegister>"""


@pytest.fixture
def repo(tmp_path):
    project, remote, hooks = (tmp_path / name for name in ("repo", "remote", "hooks"))
    for path in (project, remote, hooks):
        path.mkdir()
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               METADATA_GATE_PYTHON=sys.executable)

    def invoke(*args, cwd=project, check=True):
        return subprocess.run(args, cwd=cwd, env=env, check=check, capture_output=True,
                              text=True, encoding="utf-8")

    def git(*args):
        return invoke("git", *args).stdout.strip()

    invoke("git", "init", "--bare", "-q", cwd=remote)
    git("init", "-q", "--initial-branch=main")
    git("config", "user.name", "Toolkit Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "core.hooksPath", str(hooks))
    git("remote", "add", "origin", str(remote))
    (project / "Object.mdo").write_text(MDO.format(""), encoding="utf-8")
    git("add", "Object.mdo")
    git("commit", "-qm", "main")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-qb", "develop")
    (project / "Object.mdo").write_text(
        MDO.format('<resources uuid="r1"><name>Required</name></resources>'), encoding="utf-8")
    git("commit", "-qam", "base with Required")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    git("checkout", "-qb", "feature")
    (project / "Object.mdo").write_text(MDO.format(""), encoding="utf-8")
    git("commit", "-qam", "remove Required")
    for source in (SCRIPTS / "git-hooks" / "pre-push", SCRIPTS / "check_metadata_regression.py"):
        shutil.copy2(source, hooks / source.name)
    return git, invoke


def push(invoke):
    return invoke("git", "push", "origin", "HEAD:refs/heads/feature", check=False)


def test_both_refs_use_selected_main_over_legacy_develop(repo):
    git, invoke = repo
    default = push(invoke)
    assert default.returncode != 0
    assert "Required" in default.stdout
    git("config", "--local", "hooks.metadataGateBase", "origin/main")
    selected = push(invoke)
    assert selected.returncode == 0, selected.stderr
    assert "против origin/main" in selected.stdout + selected.stderr


def test_strict_missing_explicit_base_blocks_even_with_no_default_refs(repo):
    git, invoke = repo
    git("config", "--local", "hooks.metadataGate", "true")
    git("config", "--local", "hooks.metadataGateBase", "origin/absent")
    for ref in ("main", "develop"):
        git("update-ref", "-d", "refs/remotes/origin/" + ref)
    blocked = push(invoke)
    assert blocked.returncode != 0
    assert "origin/absent" in blocked.stderr


def test_explicit_cli_overrides_config_and_accepts_commit(repo):
    git, invoke = repo
    git("config", "--local", "hooks.metadataGateBase", "origin/main")
    cli = (sys.executable, str(SCRIPTS / "check_metadata_regression.py"))
    configured = invoke(*cli, check=False)
    assert configured.returncode == 0, configured.stderr
    develop = invoke(*cli, "--base", git("rev-parse", "origin/develop"), check=False)
    assert develop.returncode == 1
    assert "Required" in develop.stdout


@pytest.mark.parametrize("value", ["", "--help", "origin/main\n", "main~0"])
def test_invalid_config_never_runs_legacy_fallback(repo, value):
    git, invoke = repo
    git("config", "--local", "hooks.metadataGate", "true")
    git("config", "--local", "hooks.metadataGateBase", value)
    result = push(invoke)
    assert result.returncode != 0
    assert "некорректное значение базы" in result.stderr
    assert "Required" not in result.stdout


def test_config_does_not_activate_hook_without_edt(repo):
    git, invoke = repo
    git("rm", "Object.mdo")
    git("commit", "-qm", "no EDT tracked")
    git("config", "--local", "hooks.metadataGate", "true")
    git("config", "--local", "hooks.metadataGateBase", "origin/absent")
    result = push(invoke)
    assert result.returncode == 0, result.stderr
    assert "metadata-gate" not in result.stderr


def test_main_only_stays_the_default(repo):
    git, invoke = repo
    git("update-ref", "-d", "refs/remotes/origin/develop")
    result = push(invoke)
    assert result.returncode == 0, result.stderr
    assert "против origin/main" in result.stdout


def test_disabling_gate_ignores_invalid_config(repo):
    git, invoke = repo
    git("config", "--local", "hooks.metadataGate", "false")
    git("config", "--local", "hooks.metadataGateBase", "--help")
    assert push(invoke).returncode == 0


def test_ambiguous_branch_requires_exact_ref(repo):
    git, invoke = repo
    git("update-ref", "refs/heads/origin/main", "origin/develop")
    git("config", "--local", "hooks.metadataGateBase", "origin/main")
    result = push(invoke)
    assert result.returncode != 0
    assert "неоднозначная база" in result.stderr
    git("config", "--local", "hooks.metadataGateBase", "refs/remotes/origin/main")
    assert push(invoke).returncode == 0


def test_repair_commands_use_resolved_commit_not_interpreted_branch(repo):
    git, invoke = repo
    tip = git("rev-parse", "origin/develop")
    git("update-ref", "refs/heads/develop;preview", tip)
    res = invoke(sys.executable, str(SCRIPTS / "check_metadata_regression.py"),
                 "--base", "develop;preview", check=False)
    assert res.returncode == 1
    assert "против develop;preview" in res.stdout
    assert f"git merge {tip} " in res.stdout
    assert f"git restore --source={tip} " in res.stdout
