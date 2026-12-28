#!/usr/bin/env python3
"""Fail-closed checks for immutable bsl-ai-toolkit releases."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path


STRICT_VERSION = re.compile(
    r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
DEFAULT_VERIFY_COMMAND = [
    "uv",
    "run",
    "--python",
    "3.12",
    "--no-project",
    "--with",
    "mcp<2",
    "--with",
    "pytest",
    "--with",
    "lxml",
    "--with",
    "openpyxl",
    "--with",
    "xlrd",
    "pytest",
    "tests/",
    "-q",
]


class ReleaseError(RuntimeError):
    """Release contract violation."""


def parse_version(value: str) -> tuple[int, int, int]:
    match = STRICT_VERSION.fullmatch(value)
    if not match:
        raise ReleaseError(f"invalid strict SemVer tag: {value}")
    return tuple(int(part) for part in match.groups())


def _require_changelog(root: Path, version: str) -> None:
    number = version.removeprefix("v")
    changelog = root / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8") if changelog.is_file() else ""
    heading = re.compile(
        rf"^## \[{re.escape(number)}\] - \d{{4}}-\d{{2}}-\d{{2}}$",
        re.MULTILINE,
    )
    if not heading.search(text):
        raise ReleaseError(
            f"CHANGELOG.md has no dated section for {number}")


def changelog_section(root: Path, version: str) -> str:
    """Тело раздела CHANGELOG.md для версии — оно идёт в описание GitHub Release."""
    _require_changelog(root, version)
    number = re.escape(version.removeprefix("v"))
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(
        rf"^## \[{number}\] - [^\n]*\n(.*?)(?=^## \[|\Z)",
        text, re.MULTILINE | re.DOTALL)
    body = match.group(1).strip() if match else ""
    if not body:
        raise ReleaseError(
            f"CHANGELOG.md section for {version.removeprefix('v')} is empty")
    return body


def _run_git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        reason = result.stderr.strip() or result.stdout.strip()
        raise ReleaseError(f"git {' '.join(args)} failed: {reason}")
    return result.stdout.strip()


def _fetch_release_ref(root: Path, remote: str, branch: str) -> None:
    _run_git(
        root,
        "fetch",
        "--quiet",
        remote,
        f"refs/heads/{branch}:refs/remotes/{remote}/{branch}",
    )


def _fetch_release_tags(root: Path, remote: str) -> None:
    _run_git(root, "fetch", "--quiet", "--tags", remote)


def _require_clean_release_branch(
        root: Path, remote: str, branch: str) -> None:
    if _run_git(root, "status", "--porcelain"):
        raise ReleaseError("release worktree must be clean")
    actual_branch = _run_git(root, "branch", "--show-current")
    if actual_branch != branch:
        raise ReleaseError(
            f"release branch must be {branch}, got {actual_branch or 'detached HEAD'}")
    _fetch_release_ref(root, remote, branch)
    _fetch_release_tags(root, remote)
    head = _run_git(root, "rev-parse", "HEAD")
    remote_head = _run_git(
        root, "rev-parse", f"refs/remotes/{remote}/{branch}")
    if head != remote_head:
        raise ReleaseError(
            f"HEAD does not match {remote}/{branch}: {head} != {remote_head}")


def _require_newer_unused_tag(root: Path, version: str) -> None:
    target = parse_version(version)
    tag_names = _run_git(root, "tag", "--list").splitlines()
    if version in tag_names:
        raise ReleaseError(f"tag {version} already exists")
    semver_tags = []
    for name in tag_names:
        try:
            semver_tags.append((parse_version(name), name))
        except ReleaseError:
            continue
    if semver_tags:
        latest_value, latest_name = max(semver_tags)
        if target <= latest_value:
            raise ReleaseError(
                f"release {version} must be greater than {latest_name}")


def _latest_semver_tag(root: Path, excluded: set[str] | None = None) -> str | None:
    excluded = excluded or set()
    candidates = []
    for name in _run_git(root, "tag", "--list").splitlines():
        if name in excluded:
            continue
        try:
            candidates.append((parse_version(name), name))
        except ReleaseError:
            continue
    return max(candidates)[1] if candidates else None


def _require_public_release_content(
        root: Path, version: str, *, allow_no_stoplist: bool = False) -> None:
    """Check release text with local exact policy or hosted generic policy."""
    script = Path(__file__).with_name("public_check.py")
    if not script.is_file():
        raise ReleaseError("public content check is unavailable")
    baseline = _latest_semver_tag(root, {version}) or "--root"
    for args, content in [
            (["--json", "--git-diff", baseline], None),
            (["--json", "-"], changelog_section(root, version)),
    ]:
        if allow_no_stoplist:
            args = ["--json", "--allow-no-stoplist", *args[1:]]
        result = subprocess.run(
            [sys.executable, str(script), *args],
            cwd=root,
            text=True,
            input=content,
            capture_output=True,
        )
        if result.returncode:
            # public_check JSON intentionally omits matched values; do not relay it.
            raise ReleaseError("public content check did not pass")


def _run_verification(root: Path, command: list[str]) -> None:
    if not command:
        raise ReleaseError("verification command must not be empty")
    result = subprocess.run(
        command,
        cwd=root,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        output = result.stderr.strip() or result.stdout.strip()
        suffix = f": {output}" if output else ""
        raise ReleaseError(
            f"verification command failed with exit {result.returncode}{suffix}")


def preflight_release(
        root: Path,
        version: str,
        remote: str,
        branch: str,
        verify_command: list[str]) -> None:
    parse_version(version)
    _require_clean_release_branch(root, remote, branch)
    _require_newer_unused_tag(root, version)
    _require_changelog(root, version)
    _require_public_release_content(root, version)
    _run_verification(root, verify_command)


def create_release_tag(
        root: Path,
        version: str,
        remote: str,
        branch: str,
        verify_command: list[str],
        message: str) -> None:
    preflight_release(root, version, remote, branch, verify_command)
    _run_git(root, "tag", "-a", version, "-m", message)


def _remote_annotated_tag_commit(
        root: Path, remote: str, version: str) -> str:
    result = subprocess.run(
        [
            "git",
            "ls-remote",
            "--exit-code",
            "--tags",
            remote,
            f"refs/tags/{version}",
            f"refs/tags/{version}^{{}}",
        ],
        cwd=root,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        reason = result.stderr.strip() or result.stdout.strip()
        suffix = f": {reason}" if reason else ""
        raise ReleaseError(
            f"remote tag {version} is unavailable on {remote}{suffix}")
    refs = {}
    for line in result.stdout.splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2:
            refs[fields[1]] = fields[0]
    tag_ref = f"refs/tags/{version}"
    peeled_ref = f"{tag_ref}^{{}}"
    if tag_ref not in refs or peeled_ref not in refs:
        raise ReleaseError(f"remote release tag {version} must be annotated")
    return refs[peeled_ref]


def validate_pushed_tag(
        root: Path,
        version: str,
        remote: str,
        branch: str) -> None:
    parse_version(version)
    _require_changelog(root, version)
    _fetch_release_ref(root, remote, branch)
    tag_commit = _remote_annotated_tag_commit(root, remote, version)
    head = _run_git(root, "rev-parse", "HEAD")
    if tag_commit != head:
        raise ReleaseError(
            f"tag {version} points to {tag_commit}, current HEAD is {head}")
    remote_ref = f"refs/remotes/{remote}/{branch}"
    ancestry = subprocess.run(
        ["git", "merge-base", "--is-ancestor", tag_commit, remote_ref],
        cwd=root,
        text=True,
        capture_output=True,
    )
    if ancestry.returncode != 0:
        raise ReleaseError(
            f"tag {version} commit is not on {remote}/{branch}")
    _require_public_release_content(root, version, allow_no_stoplist=True)


def _add_release_location(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("version")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", default="main")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate and create fail-closed release tags.")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="run the release preflight")
    _add_release_location(check)
    check.add_argument(
        "--verify-command",
        nargs=argparse.REMAINDER,
        default=None,
        help="verification argv; this option must be last",
    )

    tag = commands.add_parser(
        "tag", help="run the preflight and create a local annotated tag")
    _add_release_location(tag)
    tag.add_argument("--message")
    tag.add_argument(
        "--verify-command",
        nargs=argparse.REMAINDER,
        default=None,
        help="verification argv; this option must be last",
    )

    validate = commands.add_parser(
        "validate-tag", help="validate a pushed tag in release CI")
    _add_release_location(validate)

    notes = commands.add_parser(
        "notes", help="print the CHANGELOG.md section for a release")
    notes.add_argument("version")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root = Path.cwd()
    try:
        if args.command == "check":
            preflight_release(
                root,
                args.version,
                args.remote,
                args.branch,
                args.verify_command or DEFAULT_VERIFY_COMMAND,
            )
            print(f"OK: {args.version} is ready for a local release tag")
        elif args.command == "tag":
            create_release_tag(
                root,
                args.version,
                args.remote,
                args.branch,
                args.verify_command or DEFAULT_VERIFY_COMMAND,
                args.message or f"Release {args.version}",
            )
            print(
                f"OK: created local annotated tag {args.version}; "
                f"review it, then push it explicitly")
        elif args.command == "notes":
            print(changelog_section(root, args.version))
        else:
            validate_pushed_tag(
                root, args.version, args.remote, args.branch)
            print(
                f"OK: {args.version} points to the checked-out "
                f"{args.remote}/{args.branch} release commit")
    except ReleaseError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
