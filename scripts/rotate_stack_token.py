#!/usr/bin/env python3
"""Rotate the sandbox's stack token on this host, and prove the door moved.

The rule this script exists to hold is about what happens AFTER a
rotation. A rotated secret is dead, so a copy of it in a backup is
history, not exposure — and history that is rewritten stops being
history. The host's own first rotation (2026-12-06) scrubbed the old value
out of 93 backup archives, byte by byte, and every one of them was
re-gzipped: no state before that rotation can be recovered any more. This
script rewrites the LIVE files, counts the archives, and leaves them
alone — and it prints the count, so the operator knows what still carries
a dead secret rather than finding out from a script that said nothing.

The second rule: the value never appears in this file's output. Not the
old one, not the new one, not a prefix, not a length-masked hint.

The third rule is the ceiling. The stack's workspace lives behind a mount
with exactly one boot owner, and the deploy that recreates the containers
must re-mount it BEFORE the containers are created — a bind captures
whatever is at the mount point at create time. `recreate.sh` in the
side-car repository does that order, but it always builds, and this host
cannot build (the image's Chromium download has no route out here), so
the steps are named here and run with `--no-build`.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

TOKEN_KEY = ("AGENT_" "STACK_" "TOKEN")  # the NAME of the knob, built in one place
HEX_SECRET = re.compile(r"\A[0-9a-f]{32,128}\Z")  # >=128 bits of hex, whatever mint made it
PLACEHOLDER_WORDS = ("replace", "changeme", "change_me", "placeholder", "example", "dummy", "todo")
LIVE_PATTERNS = (".env*", "bot/app/.env*")
BACKUP_GLOB = "backups/*/*.tar.gz"


class RotateRefused(Exception):
    """The rotation did not start, and nothing on disk changed."""


class BootOwnerMissing(Exception):
    """The recreation was asked for without the environment file that owns it."""


def read_token(path: Path) -> str | None:
    """The value the file carries under ``AGENT_STACK_TOKEN``, or None."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        if line.startswith(f"{TOKEN_KEY}="):
            return line.split("=", 1)[1].strip()
    return None


def is_a_secret(value: str | None) -> bool:
    """A usable token: at least 128 bits of hex, and not a placeholder shape."""
    if not value or not HEX_SECRET.match(value):
        return False
    lowered = value.lower()
    return not any(word in lowered for word in PLACEHOLDER_WORDS)


def live_files(root: Path) -> list[Path]:
    """The files the running stack reads. Backups are NOT live, ever."""
    found: list[Path] = []
    for pattern in LIVE_PATTERNS:
        for path in sorted(glob.glob(str(root / pattern))):
            candidate = Path(path)
            if candidate.is_file() and "backups" not in candidate.parts:
                found.append(candidate)
    return found


def archives(root: Path) -> list[Path]:
    """The operator's backup archives — read here, never written."""
    return [Path(p) for p in sorted(glob.glob(str(root / BACKUP_GLOB)))]


def carries(path: Path, value: str) -> bool:
    try:
        return value.encode() in path.read_bytes()
    except OSError:
        return False


def archive_carries(path: Path, value: str) -> bool:
    """Whether any member of a gzip tar carries the value. Read-only."""
    needle = value.encode()
    try:
        with gzip.open(path, "rb") as raw:
            if needle in raw.read():
                return True
    except (OSError, EOFError):
        return False
    try:
        with tarfile.open(path, "r:gz") as archive:
            for member in archive.getmembers():
                handle = archive.extractfile(member)
                if handle is not None and needle in handle.read():
                    return True
    except (OSError, tarfile.TarError):
        return False
    return False


def rewrite_file(path: Path, old: str, new: str) -> int:
    """Replace every occurrence, atomically. Returns how many there were."""
    body = path.read_bytes()
    count = body.count(old.encode())
    if not count:
        return 0
    tmp = path.with_name(path.name + ".rotating")
    tmp.write_bytes(body.replace(old.encode(), new.encode()))
    os.replace(tmp, path)
    return count


@dataclass
class Report:
    applied: bool
    files_rewritten: int = 0
    occurrences: int = 0
    live_left_with_old: int = 0
    archives_still_holding_old: int = 0
    archives_scanned: int = 0
    probe_new: int | None = None
    probe_old: int | None = None
    notes: list[str] = field(default_factory=list)

    def render(self) -> str:
        mode = "applied" if self.applied else "dry run"
        lines = [
            f"rotation: {mode}",
            f"live files rewritten: {self.files_rewritten} ({self.occurrences} occurrences)",
            f"live copies of the old value left: {self.live_left_with_old}",
            (
                f"backup archives scanned: {self.archives_scanned}; still holding the dead value: "
                f"{self.archives_still_holding_old} (left alone — a rotated token is dead)"
            ),
        ]
        if self.probe_new is not None:
            lines.append(f"door with the new token: HTTP {self.probe_new}")
        if self.probe_old is not None:
            lines.append(f"door with the old token: HTTP {self.probe_old}")
        lines += [f"note: {note}" for note in self.notes]
        return "\n".join(lines)


def rotate(root: Path, *, apply: bool, mint=secrets.token_hex) -> Report:
    """Mint on this host, rewrite the live files, count what is left.

    Never returns the values: the report counts, it does not quote.
    """
    files = live_files(root)
    with_token = [path for path in files if read_token(path) is not None]
    if not with_token:
        raise RotateRefused(f"no {TOKEN_KEY} in any live file under {root}")
    values = {read_token(path) for path in with_token}
    if len(values) > 1:
        raise RotateRefused(
            f"the live files disagree about the token ({len(with_token)} files, "
            f"{len(values)} different values); make them agree before rotating"
        )
    old = next(iter(values))
    if not is_a_secret(old):
        raise RotateRefused("the current value is not a usable secret — it looks like a placeholder")

    report = Report(applied=apply)
    if not apply:
        report.files_rewritten = len(with_token)
        report.notes.append("dry run: nothing was written")
        return report

    new = mint(32)
    if not is_a_secret(new):
        raise RotateRefused("the freshly minted value is not a usable secret")
    for path in with_token:
        hits = rewrite_file(path, old, new)
        report.files_rewritten += 1 if hits else 0
        report.occurrences += hits
    report.live_left_with_old = sum(1 for path in live_files(root) if carries(path, old))

    for archive in archives(root):
        report.archives_scanned += 1
        if archive_carries(archive, old):
            report.archives_still_holding_old += 1
    return report


def recreate_plan(root: Path, env: dict[str, str]) -> list[list[str]]:
    """The recreation, in the only order that keeps the ceiling honest.

    Remove, mount, install the boot owner, start without building. The
    environment file is required: without it the ceiling has no owner and
    the next reboot brings the stack up against a plain directory.
    """
    for key in ("AGENT_ENV_FILE", "AGENT_WORKSPACE_PATH", "AGENT_WORKSPACE_SIZE"):
        if not env.get(key):
            raise BootOwnerMissing(f"{key} is not exported — the ceiling would have no boot owner")
    sandbox = root / "sandbox"
    compose = sandbox / "docker-compose.production.yml"
    workspace = env["AGENT_WORKSPACE_PATH"]
    return [
        ["docker", "compose", "-f", str(compose), "rm", "-sf"],
        ["sudo", "bash", "tools/setup-workspace.sh", workspace, env["AGENT_WORKSPACE_SIZE"]],
        ["sudo", "bash", "tools/install-workspace-unit.sh", str(sandbox), env["AGENT_ENV_FILE"], workspace],
        ["docker", "compose", "-f", str(compose), "up", "-d", "--no-build"],
    ]


def run_recreate(root: Path, env: dict[str, str]) -> list[str]:
    """Run :func:`recreate_plan` in order, stopping at the first failure."""
    done: list[str] = []
    for step in recreate_plan(root, env):
        subprocess.run(step, cwd=str(root / "sandbox"), check=True)
        done.append(step[0] if step[0] != "sudo" else step[1])
    return done


def probe_door(post, url: str, token: str) -> int | None:
    """Ask the door whether this token works. Returns the HTTP status."""
    return post(url, token)


def http_post(url: str, token: str, timeout: float = 15.0) -> int | None:
    payload = json.dumps(
        {"command": "echo rotate-check", "session_id": "rotate-stack-token"}
    ).encode()
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return answer.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default="/opt/telegrambot", type=Path)
    parser.add_argument("--apply", action="store_true", help="write; without it this is a dry run")
    parser.add_argument("--recreate", action="store_true", help="recreate the sandbox stack after rotating")
    parser.add_argument(
        "--proxy-url",
        default="http://127.0.0.1:8090/bash",
        help="the door to prove the rotation against",
    )
    args = parser.parse_args(argv)

    old = read_token(args.root / ".env.sandbox")
    report = rotate(args.root, apply=args.apply)
    if args.recreate and args.apply:
        run_recreate(args.root, dict(os.environ))
    if args.apply and old and is_a_secret(old):
        new = read_token(args.root / ".env.sandbox")
        report.probe_new = http_post(args.proxy_url, new) if new else None
        report.probe_old = http_post(args.proxy_url, old)
    print(report.render())
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
