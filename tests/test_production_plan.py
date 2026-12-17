"""Synthetic policies only. Exercise the same offline CLI as the skill."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "production_plan.py"
IDS = [f"00000000-0000-4000-8000-{i:012d}" for i in range(1, 4)]
TARGET = ["production", *IDS, "read", "inside"]
LIMITS = {
    "batch_objects": 2,
    "batch_rows": 3,
    "batch_seconds": 4,
    "run_objects": 5,
    "run_rows": 6,
    "run_seconds": 7,
    "interval_seconds": 1,
    "concurrency": 1,
}


def policy(target: list[str], limits: dict) -> str:
    """Build a single test cell, independently of the parser."""
    fields = ("kind", "installation", "environment", "database", "operation", "window")
    data = {"version": 1, **dict(zip(fields, target))}
    header = "\n".join(f"{k} = {json.dumps(v)}" for k, v in data.items())
    return header + "\n[limits]\n" + "\n".join(f"{k} = {json.dumps(v)}" for k, v in limits.items())


def check(
    target: list[str],
    text: str | None,
    expected: dict | None = None,
    *,
    builtin: bool = False,
    stdin: int | None = None,
) -> None:
    """Check the entire response, including absence of echoed inputs."""
    proc = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *target],
        input=text,
        stdin=stdin,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        check=False,
    )
    assert not proc.stderr
    assert proc.returncode == (2 if expected is None else 0)
    result = json.loads(proc.stdout)
    assert result == {
        "status": "no_plan" if expected is None else "proposal_only",
        "authorized": False,
        "limits": expected,
        **({"default_quota": 0} if builtin else {}),
    }
    if builtin:
        assert type(result["default_quota"]) is int


@pytest.mark.parametrize("operation", ["read", "write"])
@pytest.mark.parametrize("window", ["inside", "outside"])
def test_local_limits_are_proposals_only(operation: str, window: str) -> None:
    target = [*TARGET[:4], operation, window]
    for size in (1, 2):
        limits = dict(LIMITS, batch_objects=size)
        check(target, policy(target, limits), limits)
    check(target, "", builtin=True)


def test_no_arguments_use_builtin_even_with_unrelated_stdin() -> None:
    check([], None, stdin=subprocess.DEVNULL, builtin=True)
    check([], policy(TARGET, LIMITS), builtin=True)


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="requires a terminal pair")
def test_terminal_does_not_prompt_for_policy() -> None:
    master, terminal = os.openpty()
    try:
        check(TARGET, None, stdin=terminal, builtin=True)
    finally:
        os.close(terminal)
        os.close(master)


def test_wrong_target_or_cell() -> None:
    other = "00000000-0000-4000-8000-000000000004"
    for index, value in enumerate(["test", other, other, other, "write", "outside"]):
        target = TARGET.copy()
        target[index] = value
        check(target, policy(TARGET, LIMITS))
    check(TARGET[:-1], policy(TARGET, LIMITS))


def test_template_needs_local_values() -> None:
    template = (ROOT / "config/production-plan.example.toml").read_text(encoding="utf-8")
    check(TARGET, template)
    for field, uid in zip(("installation", "environment", "database"), IDS):
        template = template.replace(f'{field} = ""', f'{field} = "{uid}"')
    check(TARGET, template)
    for field, value in LIMITS.items():
        template = template.replace(f"{field} = 0", f"{field} = {value}")
    check(TARGET, template, LIMITS)


def test_unknown_even_if_both_inputs_agree() -> None:
    for index in range(len(TARGET)):
        target = TARGET.copy()
        target[index] = "unknown"
        check(target, policy(target, LIMITS))


def test_invalid_policy() -> None:
    valid = policy(TARGET, LIMITS)
    for text in (
        "[",
        valid.replace("version = 1", "version = true"),
        valid.replace("version = 1", "version = 2"),
        valid.replace("run_rows = 6", ""),
        "extra = 1\n" + valid,
        valid + "\nconcurrency = 2",
        valid.split("[limits]")[0],
        valid + "\nextra = 1",
    ):
        check(TARGET, text)
    for key, value in (
        ("batch_rows", True),
        ("batch_objects", 6),
        ("run_rows", 2),
        ("run_seconds", 3),
        ("interval_seconds", -1),
        ("concurrency", 0),
        ("batch_seconds", 1.5),
    ):
        check(TARGET, policy(TARGET, {**LIMITS, key: value}))
