"""Offline limit proposal for a single production worksheet cell. Never grants access."""

import json
import sys
import tomllib
from uuid import UUID

FIELDS = ("kind", "installation", "environment", "database", "operation", "window")
METRICS = ("objects", "rows", "seconds")
LIMITS = {f"{scope}_{name}" for scope in ("batch", "run") for name in METRICS}
LIMITS.update({"interval_seconds", "concurrency"})

# One closed default for read/write, both inside and outside operating hours.
BUILTIN_DENY = {"status": "no_plan", "authorized": False, "limits": None, "default_quota": 0}


def propose(target: list[str], policy: dict) -> dict[str, int] | None:
    """Compare independently supplied labels, not live connection identities."""
    if len(target) != len(FIELDS) or target[0] != "production":
        return None
    if target[4] not in ("read", "write") or target[5] not in ("inside", "outside"):
        return None
    for label in target[1:4]:
        uid = UUID(label)
        if uid.version != 4 or str(uid) != label:
            return None
    limits = policy.get("limits")
    if not isinstance(limits, dict) or limits.keys() != LIMITS:
        return None
    if type(policy.get("version")) is not int or policy != {
        "version": 1,
        **dict(zip(FIELDS, target)),
        "limits": limits,
    }:
        return None
    if any(type(n) is not int or n <= 0 for n in limits.values()):
        return None
    if any(limits[f"batch_{m}"] > limits[f"run_{m}"] for m in METRICS):
        return None
    return limits


def main() -> int:
    """Return a proposal or a fixed response without target or policy details."""
    try:
        policy = {}
        if len(sys.argv) > 1 and sys.stdin is not None and not sys.stdin.isatty():
            policy = tomllib.load(sys.stdin.buffer)
        if not policy:
            print(json.dumps(BUILTIN_DENY))
            return 2
        limits = propose(sys.argv[1:], policy)
    except (ValueError, OSError, RecursionError, OverflowError):
        limits = None
    print(
        json.dumps(
            {
                "status": "no_plan" if limits is None else "proposal_only",
                "authorized": False,
                "limits": limits,
            }
        )
    )
    return 2 if limits is None else 0


if __name__ == "__main__":
    sys.exit(main())
