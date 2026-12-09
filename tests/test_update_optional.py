"""Existing setup is not opt-in to new providers; user edits are not sync targets."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="POSIX update entrypoint")
def test_default_update_does_not_launch_optional_installers_or_overwrite_custom_skill(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts" / "update.sh", repo / "scripts" / "update.sh")
    upstream = repo / "core" / "skills" / "sample"
    upstream.mkdir(parents=True)
    (upstream / "SKILL.md").write_text("upstream\n")
    home = tmp_path / "home"
    custom = home / ".claude" / "skills" / "sample"
    custom.mkdir(parents=True)
    content = b"user change\n"
    (custom / "SKILL.md").write_bytes(content)
    local = custom / "references" / "local" / "version-stack.md"
    local.parent.mkdir(parents=True)
    local.write_text("private localisation\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    trace = tmp_path / "trace"
    for exe in ("git", "uv", "python3"):
        path = bindir / exe
        path.write_text("#!/bin/sh\nprintf '%s:%s\\n' \"${0##*/}\" \"$*\" >> \"$UPDATE_TRACE\"\n")
        path.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=str(bindir) + os.pathsep + os.environ["PATH"],
               UPDATE_TRACE=str(trace))
    for k in ("AI_TOOLKIT_NO_PONYTAIL", "AI_TOOLKIT_NO_DISCIPLINE", "AI_TOOLKIT_NO_CODEX",
              "AI_TOOLKIT_NO_COPILOT", "AI_TOOLKIT_ENABLE_OPTIONAL", "AI_TOOLKIT_WITH_MENTOR"):
        env.pop(k, None)
    result = subprocess.run(["bash", str(repo / "scripts" / "update.sh")], env=env, check=False,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    # A previous installation was not consent to install other tools.
    assert not any(name in trace.read_text() for name in (
        "ponytail_setup.py", "discipline_gate.py", "codex_setup.py", "copilot_setup.py", "mentor.py"))
    assert (custom / "SKILL.md").read_bytes() == content
    assert local.read_text() == "private localisation\n"


def _update_fixture(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts" / "update.sh", repo / "scripts" / "update.sh")
    (repo / "core" / "skills" / "missing").mkdir(parents=True)
    (repo / "core" / "skills" / "missing" / "SKILL.md").write_text("upstream\n")
    home = tmp_path / "home"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    trace = tmp_path / "trace"
    for exe in ("git", "uv", "python3"):
        path = bindir / exe
        if exe == "git":
            script = "#!/bin/sh\nprintf '%s:%s\\n' \"${0##*/}\" \"$*\" >> \"$UPDATE_TRACE\"\n[ \"${UPDATE_GIT_FAIL:-}\" = 1 ] && exit 17\nexit 0\n"
        elif exe == "uv":
            script = "#!/bin/sh\nprintf '%s:%s\\n' \"${0##*/}\" \"$*\" >> \"$UPDATE_TRACE\"\ncase \"$*\" in *codex_setup.py*) [ \"${UPDATE_OPTIONAL_FAIL:-}\" = 1 ] && exit 23;; esac\nexit 0\n"
        else:
            script = "#!/bin/sh\nprintf '%s:%s\\n' \"${0##*/}\" \"$*\" >> \"$UPDATE_TRACE\"\n"
        path.write_text(script)
        path.chmod(0o755)
    env = dict(os.environ, HOME=str(home), PATH=str(bindir) + os.pathsep + os.environ["PATH"],
               UPDATE_TRACE=str(trace))
    for k in ("AI_TOOLKIT_NO_PONYTAIL", "AI_TOOLKIT_NO_DISCIPLINE", "AI_TOOLKIT_NO_CODEX",
              "AI_TOOLKIT_NO_COPILOT", "AI_TOOLKIT_ENABLE_OPTIONAL", "AI_TOOLKIT_WITH_MENTOR",
              "UPDATE_GIT_FAIL", "UPDATE_OPTIONAL_FAIL"):
        env.pop(k, None)
    return repo, home, env, trace


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="POSIX update entrypoint")
def test_git_fast_forward_failure_stops_before_local_changes(tmp_path):
    repo, home, env, trace = _update_fixture(tmp_path)
    env["UPDATE_GIT_FAIL"] = "1"
    result = subprocess.run(["bash", str(repo / "scripts" / "update.sh")], env=env, check=False,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 17
    assert trace.read_text().splitlines() == [f"git:-C {repo} pull --ff-only"]
    assert not (home / ".claude" / "skills").exists()


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="POSIX update entrypoint")
def test_missing_skill_is_added_but_existing_and_linked_skills_are_reported_unchanged(tmp_path):
    repo, home, env, trace = _update_fixture(tmp_path)
    skills = home / ".claude" / "skills"
    existing = skills / "missing"
    existing.mkdir(parents=True)
    local = b"local override\n"
    (existing / "SKILL.md").write_bytes(local)
    linked_target = tmp_path / "linked-target"
    linked_target.mkdir()
    (linked_target / "SKILL.md").write_text("linked local\n")
    linked = skills / "linked"
    linked.symlink_to(linked_target, target_is_directory=True)
    (repo / "core" / "skills" / "linked").mkdir()
    (repo / "core" / "skills" / "linked" / "SKILL.md").write_text("upstream linked\n")

    result = subprocess.run(["bash", str(repo / "scripts" / "update.sh")], env=env, check=False,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert (existing / "SKILL.md").read_bytes() == local
    assert (linked_target / "SKILL.md").read_text() == "linked local\n"
    assert "пропущен" in result.stdout
    assert "Связанный каталог навыков" not in result.stdout  # a linked skill is reported per skill
    assert trace.read_text().splitlines() == [f"git:-C {repo} pull --ff-only"]


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="POSIX update entrypoint")
def test_linked_skill_root_is_skipped_with_actionable_report(tmp_path):
    repo, home, env, trace = _update_fixture(tmp_path)
    linked_target = tmp_path / "linked-skills"
    linked_target.mkdir()
    (linked_target / "sentinel").write_text("keep\n")
    skills_parent = home / ".claude"
    skills_parent.mkdir(parents=True)
    (skills_parent / "skills").symlink_to(linked_target, target_is_directory=True)

    result = subprocess.run(["bash", str(repo / "scripts" / "update.sh")], env=env, check=False,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert (linked_target / "sentinel").read_text() == "keep\n"
    assert "Связанный каталог навыков не изменён" in result.stderr
    assert not (linked_target / "missing").exists()


def test_powershell_update_has_the_same_local_first_contract():
    text = (ROOT / "scripts" / "update.ps1").read_text(encoding="utf-8-sig")
    assert "pull --ff-only" in text
    assert "Remove-Item" not in text
    assert "ReparsePoint" in text and "существующий путь не изменён" in text
    assert "AI_TOOLKIT_ENABLE_OPTIONAL" in text and "AI_TOOLKIT_WITH_MENTOR" in text
    assert all(f"AI_TOOLKIT_NO_{name}" in text for name in ("PONYTAIL", "DISCIPLINE", "CODEX", "COPILOT"))


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="POSIX update entrypoint")
def test_explicit_optional_opt_in_runs_selected_steps_and_mentor(tmp_path):
    repo, home, env, trace = _update_fixture(tmp_path)
    env["AI_TOOLKIT_ENABLE_OPTIONAL"] = "1"
    env["AI_TOOLKIT_WITH_MENTOR"] = "1"
    result = subprocess.run(["bash", str(repo / "scripts" / "update.sh")], env=env, check=False,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    calls = trace.read_text().splitlines()
    assert any("ponytail_setup.py" in call for call in calls)
    assert any("discipline_gate.py install" in call for call in calls)
    assert any("codex_setup.py" in call for call in calls)
    assert any("copilot_setup.py" in call for call in calls)
    assert any("mentor.py onboarding" in call for call in calls)


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="POSIX update entrypoint")
def test_existing_opt_out_blocks_optional_steps_and_failure_is_reported(tmp_path):
    repo, home, env, trace = _update_fixture(tmp_path)
    env.update({"AI_TOOLKIT_ENABLE_OPTIONAL": "1", "AI_TOOLKIT_NO_PONYTAIL": "1",
                "AI_TOOLKIT_NO_DISCIPLINE": "1", "AI_TOOLKIT_NO_CODEX": "1",
                "AI_TOOLKIT_NO_COPILOT": "1", "UPDATE_OPTIONAL_FAIL": "1"})
    result = subprocess.run(["bash", str(repo / "scripts" / "update.sh")], env=env, check=False,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert not any(name in trace.read_text() for name in (
        "ponytail_setup.py", "discipline_gate.py", "codex_setup.py", "copilot_setup.py"))
    assert (home / ".claude" / "skills" / "missing" / "SKILL.md").exists()

    env["AI_TOOLKIT_NO_CODEX"] = ""
    result = subprocess.run(["bash", str(repo / "scripts" / "update.sh")], env=env, check=False,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "Codex не выполнен" in result.stderr
