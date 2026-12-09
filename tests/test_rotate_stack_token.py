"""The token rotates; the operator's history does not.

A rotated secret is dead. What a copy of it in a backup archive is, is
history — and history that gets rewritten to scrub a dead value stops
being history at all. The host's first rotation (2026-12-06) re-gzipped
93 backup archives for exactly that reason, and every state before it
became unrecoverable. `scripts/rotate_stack_token.py` is the version that
rewrites the LIVE files, counts the archives and leaves them alone.

The rules this file holds:

  * the live files are rewritten atomically and the report says how many
    occurrences moved;
  * the backups are never written — and the count of the ones still
    carrying the dead value is printed, so silence is not the answer;
  * a placeholder is never a usable secret (the rule the side-car
    repository already holds, and this one inherits);
  * two live files that disagree are a refusal, not a coin toss;
  * the recreation mounts the ceiling before the containers are created,
    and it never builds — this host has no route to the CDN the build
    needs, and `recreate.sh` builds unconditionally;
  * and no value, old or new, ever appears in the output.
"""
import gzip
import importlib.util
import io
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "rotate_stack_token.py"

spec = importlib.util.spec_from_file_location("rotate_stack_token", SCRIPT)
rst = importlib.util.module_from_spec(spec)
sys.modules["rotate_stack_token"] = rst
spec.loader.exec_module(rst)

OLD = "a" * 64
NEW = "b" * 64


def _root(tmp_path, first=OLD, second=OLD):
    """A host-shaped tree: two live env files, and backups beside them."""
    (tmp_path / "bot" / "app").mkdir(parents=True)
    (tmp_path / "backups" / "pre-v0-1").mkdir(parents=True)
    (tmp_path / ".env.sandbox").write_text(f"KEY=x\n{rst.TOKEN_KEY}={first}\nSIZE=4g\n")
    (tmp_path / "bot" / "app" / ".env").write_text(f"{rst.TOKEN_KEY}={second}\nOTHER=y\n")
    # A deploy's backup directory carries a copy of the env. It is history,
    # not a live file, and rewriting it is the defect this script replaces.
    (tmp_path / "backups" / "pre-v0-1" / ".env").write_text(f"{rst.TOKEN_KEY}={first}\n")
    return tmp_path


def _archive(path, value):
    """A backup archive carrying the value inside one member."""
    payload = f"{rst.TOKEN_KEY}={value}\n".encode()
    info = tarfile.TarInfo("app/.env")
    info.size = len(payload)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        archive.addfile(info, io.BytesIO(payload))
    path.write_bytes(gzip.compress(buffer.getvalue()))
    return path


# --- reading the current value ------------------------------------------------


def test_read_token_returns_what_the_file_carries(tmp_path):
    root = _root(tmp_path)
    assert rst.read_token(root / ".env.sandbox") == OLD


def test_read_token_is_none_when_the_key_is_absent(tmp_path):
    plain = tmp_path / ".env"
    plain.write_text("OTHER=z\n")
    assert rst.read_token(plain) is None


def test_read_token_is_none_for_a_file_that_cannot_be_read(tmp_path):
    assert rst.read_token(tmp_path / "nope.env") is None


# --- what counts as a usable secret -------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["", "REPLACE_ME", "changeme", "placeholder-token", "0" * 31, "z" * 64, "EXAMPLE" + "0" * 40],
)
def test_a_placeholder_is_never_a_secret(value):
    assert rst.is_a_secret(value) is False


@pytest.mark.parametrize("length", [32, 64, 128])
def test_at_least_128_bits_of_hex_is_a_secret(length):
    assert rst.is_a_secret("0" * length) is True


# --- rewriting -----------------------------------------------------------------


def test_rewrite_file_counts_every_occurrence(tmp_path):
    path = tmp_path / ".env"
    path.write_text(f"A={OLD}\nB={OLD}\n")
    assert rst.rewrite_file(path, OLD, NEW) == 2
    assert OLD not in path.read_text()


def test_rewrite_file_leaves_everything_else_byte_identical(tmp_path):
    path = tmp_path / ".env"
    path.write_text(f"# keep {chr(35)} me\nK={OLD}\nz\n")
    rst.rewrite_file(path, OLD, NEW)
    assert path.read_text() == f"# keep {chr(35)} me\nK={NEW}\nz\n"


def test_live_files_never_include_the_backups(tmp_path):
    root = _root(tmp_path)
    _archive(root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz", OLD)
    names = {str(path.relative_to(root)) for path in rst.live_files(root)}
    assert names == {".env.sandbox", "bot/app/.env"}
    assert (root / "backups" / "pre-v0-1" / ".env").exists()


def test_dry_run_writes_nothing(tmp_path):
    root = _root(tmp_path)
    before = {path: path.read_bytes() for path in rst.live_files(root)}
    report = rst.rotate(root, apply=False)
    assert report.applied is False
    assert "dry run" in report.render()
    assert {path: path.read_bytes() for path in rst.live_files(root)} == before


# --- a dry run is a measurement, not a rehearsal of numbers --------------


def test_a_dry_run_counts_the_archives_it_is_about_to_leave_alone(tmp_path):
    """The first version returned before the scan, so the dry run printed
    `backup archives scanned: 0; still holding the dead value: 0` on a host
    with 95 archives. Reading is not writing: the counts describe the tree
    in both modes, or the report reads like a fact and means "not asked"."""
    root = _root(tmp_path)
    (root / "backups" / "pre-v0-2").mkdir()
    _archive(root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz", OLD)
    _archive(root / "backups" / "pre-v0-2" / "app-pre-deploy.tar.gz", "deadbeef" * 8)

    report = rst.rotate(root, apply=False)
    assert report.archives_scanned == 2
    assert report.archives_still_holding_old == 1


def test_a_dry_run_reports_the_live_copies_that_are_there(tmp_path):
    """Both live files carry the value, so the honest number is 2. A zero
    here means the question was never asked."""
    root = _root(tmp_path)
    report = rst.rotate(root, apply=False)
    assert report.live_holding_value == 2
    assert report.live_left_with_old is None, "a rewrite that did not run has no after-count"


def test_a_dry_run_says_out_loud_when_the_backups_hold_the_live_value(tmp_path):
    """94 of 95 production archives carried the day's live token on
    2026-12-06. Not rewriting them is the rule; staying silent about it is
    not an option -- the sentence has to be in the report, because a report
    an operator reads at 3 a.m. is the only brief he gets."""
    root = _root(tmp_path)
    _archive(root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz", OLD)
    report = rst.rotate(root, apply=False)
    assert "carry the value that is live NOW" in report.render()

    (clean := root / "backups" / "pre-v0-9").mkdir()
    _archive(clean / "app.tar.gz", "deadbeef" * 8)
    (root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz").unlink()
    assert "live NOW" not in rst.rotate(root, apply=False).render()


def test_a_dry_run_does_not_call_the_live_value_dead(tmp_path):
    root = _root(tmp_path)
    dry = rst.rotate(root, apply=False).render()
    assert "still holding the live value" in dry
    assert "dead" not in dry
    assert "not measured" in dry, "the after-count must say it was not asked, not 0"
    applied = rst.rotate(root, apply=True).render()
    assert "still holding the dead value" in applied


def test_scanning_the_archives_leaves_them_byte_identical(tmp_path):
    """The count is read out of the archive, so the dry run must not
    disturb the file it is describing -- not a write, not a mode."""
    root = _root(tmp_path)
    archive = _archive(root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz", OLD)
    before = (archive.read_bytes(), archive.stat().st_mode)
    rst.rotate(root, apply=False)
    assert (archive.read_bytes(), archive.stat().st_mode) == before


def test_a_backups_pattern_still_yields_no_live_backup_file(tmp_path, monkeypatch):
    """The defect this script replaced: a backups pattern in the live list.

    The host's first rotation carried `/opt/telegrambot/backups/*/.env*` in
    its list of files to rewrite, and 93 archives paid for it. Whatever the
    pattern list grows, a backup stays out of it.
    """
    root = _root(tmp_path)
    monkeypatch.setattr(rst, "LIVE_PATTERNS", tuple(rst.LIVE_PATTERNS) + ("backups/*/.env*",))
    names = {str(path.relative_to(root)) for path in rst.live_files(root)}
    assert names == {".env.sandbox", "bot/app/.env"}


def test_rotate_touches_nothing_outside_the_live_files(tmp_path):
    """The whole tree is snapshotted; only the two live files may move."""
    root = _root(tmp_path)
    _archive(root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz", OLD)
    allowed = {root / ".env.sandbox", root / "bot" / "app" / ".env"}
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    rst.rotate(root, apply=True, mint=lambda n: NEW)
    after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert set(before) == set(after), "the rotation created or removed a file"
    changed = {path for path, body in before.items() if after[path] != body}
    assert changed == allowed


def test_rotate_leaves_the_backup_copy_of_the_env_untouched(tmp_path):
    root = _root(tmp_path)
    history = root / "backups" / "pre-v0-1" / ".env"
    before = history.read_bytes()
    rst.rotate(root, apply=True, mint=lambda n: NEW)
    assert history.read_bytes() == before
    assert rst.read_token(history) == OLD


def test_rotate_rewrites_both_live_files_and_leaves_no_live_copy(tmp_path):
    root = _root(tmp_path)
    report = rst.rotate(root, apply=True, mint=lambda n: NEW)
    assert report.files_rewritten == 2
    assert report.occurrences == 2
    assert report.live_left_with_old == 0
    assert rst.read_token(root / ".env.sandbox") == NEW


def test_rotate_refuses_when_the_live_files_disagree(tmp_path):
    root = _root(tmp_path, second="c" * 64)
    with pytest.raises(rst.RotateRefused, match="disagree"):
        rst.rotate(root, apply=True, mint=lambda n: NEW)
    assert rst.read_token(root / ".env.sandbox") == OLD


def test_rotate_refuses_a_current_value_that_is_a_placeholder(tmp_path):
    root = _root(tmp_path, first="REPLACE_ME", second="REPLACE_ME")
    with pytest.raises(rst.RotateRefused, match="placeholder"):
        rst.rotate(root, apply=True, mint=lambda n: NEW)


def test_rotate_refused_when_no_live_file_carries_a_token(tmp_path):
    (tmp_path / ".env").write_text("OTHER=z\n")
    with pytest.raises(rst.RotateRefused, match="no "):
        rst.rotate(tmp_path, apply=True, mint=lambda n: NEW)


# --- the operator's history ---------------------------------------------------


def test_archives_are_counted_and_never_rewritten(tmp_path):
    root = _root(tmp_path)
    archive = _archive(root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz", OLD)
    before = archive.read_bytes()
    report = rst.rotate(root, apply=True, mint=lambda n: NEW)
    assert archive.read_bytes() == before
    assert report.archives_scanned == 1
    assert report.archives_still_holding_old == 1


def test_an_archive_without_the_value_is_counted_but_not_flagged(tmp_path):
    root = _root(tmp_path)
    _archive(root / "backups" / "pre-v0-1" / "app-pre-deploy.tar.gz", "f" * 64)
    report = rst.rotate(root, apply=True, mint=lambda n: NEW)
    assert (report.archives_scanned, report.archives_still_holding_old) == (1, 0)


# --- the output carries no secret ---------------------------------------------


def test_the_report_never_carries_either_value(tmp_path):
    root = _root(tmp_path)
    report = rst.rotate(root, apply=True, mint=lambda n: NEW)
    rendered = report.render()
    assert OLD not in rendered and NEW not in rendered


def test_main_prints_no_value_on_a_dry_run(tmp_path, capsys, monkeypatch):
    root = _root(tmp_path)
    monkeypatch.setattr(sys, "argv", ["rotate_stack_token.py", "--root", str(root)])
    assert rst.main(["--root", str(root)]) == 0
    printed = capsys.readouterr().out
    assert OLD not in printed
    assert "dry run" in printed


# --- the recreation and the ceiling -------------------------------------------


@pytest.mark.parametrize(
    "missing",
    ["AGENT_ENV_FILE", "AGENT_WORKSPACE_PATH", "AGENT_WORKSPACE_SIZE"],
)
def test_recreation_refuses_to_lose_the_boot_owner(missing):
    env = {
        "AGENT_ENV_FILE": "/opt/telegrambot/.env.sandbox",
        "AGENT_WORKSPACE_PATH": "/opt/telegrambot/sandbox-workspace",
        "AGENT_WORKSPACE_SIZE": "4g",
    }
    del env[missing]
    with pytest.raises(rst.BootOwnerMissing, match=missing):
        rst.recreate_plan(Path("/opt/telegrambot"), env)


def test_recreation_mounts_the_ceiling_before_the_containers_are_created(tmp_path):
    env = {
        "AGENT_ENV_FILE": str(tmp_path / ".env.sandbox"),
        "AGENT_WORKSPACE_PATH": str(tmp_path / "ws"),
        "AGENT_WORKSPACE_SIZE": "4g",
    }
    plan = rst.recreate_plan(tmp_path, env)
    assert "rm" in plan[0]
    assert "setup-workspace.sh" in " ".join(plan[1])
    assert "install-workspace-unit.sh" in " ".join(plan[2])
    assert "--no-build" in plan[3]
    assert not any(step == "--build" for step in plan[3])


def test_probe_reports_what_the_door_said():
    answers = iter([200, 401])
    statuses = [rst.probe_door(lambda url, token: next(answers), "http://x/bash", t) for t in (NEW, OLD)]
    assert statuses == [200, 401]
