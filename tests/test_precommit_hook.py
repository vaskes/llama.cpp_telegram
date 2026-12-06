"""The pre-commit gate has to be able to say no.

On 2026-12-06 a commit ran this hook and the transcript read:

    >>> pre-commit: pytest (unit tests, no live sandbox)
    /usr/local/bin/python3: No module named pytest
    >>> pre-commit: OK

The suite had not run — that interpreter has no pytest — and the gate
reported green. The cause was the shape of the line:

    python3 -m pytest ... 2>&1 | tail -20 || { echo FAILED; exit 1; }

With `set -e` and no `pipefail`, a pipeline reports the LAST command, and
`tail` always succeeds. A skip that reports success is worse than no
check: it says "nothing to see here" in the voice of a fact.

The rules this file holds, each one exercised against the real hook:

  * the interpreter is named and probed before it is trusted, and it can
    be pointed at the environment that has the test dependencies
    (`PRECOMMIT_PYTHON`);
  * the SUITE's exit status decides, not the status of whatever formats
    its output;
  * a run that collected no test at all (pytest exit 5) is not green;
  * and only the live-sandbox file is ignored — the two ignores that used
    to sit here outlived their cause, and a stale ignore is 59 test
    definitions that quietly stop running.

No stub interpreter here: a stub is a file that has to be executed, and
this sandbox mounts /tmp noexec. Every case runs the real hook against a
real pytest, in a real temporary repository.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / ".githooks" / "pre-commit"


def _interpreter_without_pytest() -> str:
    """A python that really cannot import pytest — the 2026-12-06 case."""
    candidates = ["/usr/local/bin/python3", "/usr/bin/python3", shutil.which("python3") or ""]
    for name in candidates:
        if name and Path(name).exists():
            probe = subprocess.run([name, "-c", "import pytest"], capture_output=True)
            if probe.returncode != 0:
                return name
    pytest.skip("every python3 here has pytest; the bare-interpreter case cannot be shown")


def _repo(tmp_path: Path, *, outcome: str) -> Path:
    """A git repository holding the hook and a suite with a known verdict."""
    repo = tmp_path / "repo"
    (repo / ".githooks").mkdir(parents=True)
    (repo / "tests").mkdir()
    target = repo / ".githooks" / "pre-commit"
    shutil.copyfile(HOOK, target)
    # copyfile does not carry the mode, and git only runs an executable hook.
    target.chmod(0o755)
    if outcome == "pass":
        (repo / "tests" / "test_demo.py").write_text("def test_demo():\n    assert True\n")
    elif outcome == "fail":
        (repo / "tests" / "test_demo.py").write_text("def test_demo():\n    assert False\n")
    for args in (
        ["git", "init", "-q", str(repo)],
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        ["git", "-C", str(repo), "config", "user.name", "test"],
    ):
        subprocess.run(args, check=True, capture_output=True)
    return repo


def _run(repo: Path, python: str = sys.executable):
    env = {**os.environ, "PRECOMMIT_PYTHON": python}
    return subprocess.run(
        ["bash", str(repo / ".githooks" / "pre-commit")],
        cwd=repo, env=env, capture_output=True, text=True, timeout=600,
    )


# --- what the file says -------------------------------------------------------


def test_the_hook_names_the_interpreter_before_it_trusts_it():
    text = HOOK.read_text()
    assert "PRECOMMIT_PYTHON" in text
    assert "import pytest" in text


def test_the_hook_decides_on_the_suites_own_status_not_on_a_formatters():
    text = HOOK.read_text()
    assert "pipefail" in text
    assert "|| status=${PIPESTATUS[0]}" in text


def test_only_the_live_sandbox_file_is_ignored():
    text = HOOK.read_text()
    assert text.count("--ignore=") == 1
    assert "tests/test_shell_integration.py" in text
    for stale in ("test_limits.py", "test_selftest.py"):
        assert f"--ignore=tests/{stale}" not in text


def test_the_hook_is_executable():
    assert HOOK.stat().st_mode & 0o111, "a hook nobody can execute is a hook that never runs"


# --- what it does -------------------------------------------------------------


def test_a_missing_interpreter_is_refused(tmp_path):
    repo = _repo(tmp_path, outcome="pass")
    result = _run(repo, python=str(tmp_path / "no-such-python"))
    assert result.returncode != 0
    assert "OK" not in result.stdout


def test_an_interpreter_without_pytest_cannot_report_green(tmp_path):
    """The exact 2026-12-06 case: no pytest in the interpreter, and the gate said OK."""
    repo = _repo(tmp_path, outcome="pass")
    result = _run(repo, python=_interpreter_without_pytest())
    assert result.returncode != 0
    assert "OK" not in result.stdout
    assert "PRECOMMIT_PYTHON" in result.stdout


def test_a_red_suite_is_refused(tmp_path):
    repo = _repo(tmp_path, outcome="fail")
    result = _run(repo)
    assert result.returncode != 0
    assert "exited 1" in result.stdout
    assert "OK" not in result.stdout


def test_a_run_that_collected_nothing_is_not_green(tmp_path):
    """pytest exits 5 when it collected no test at all — a green that tested nothing."""
    repo = _repo(tmp_path, outcome="none")
    result = _run(repo)
    assert result.returncode != 0
    assert "exited 5" in result.stdout


def test_a_green_suite_passes_the_gate(tmp_path):
    repo = _repo(tmp_path, outcome="pass")
    result = _run(repo)
    assert result.returncode == 0, result.stdout
    assert "OK" in result.stdout


def test_the_gate_names_the_interpreter_it_used(tmp_path):
    repo = _repo(tmp_path, outcome="pass")
    result = _run(repo)
    assert sys.executable in result.stdout


# --- and the clone has to be told the gate exists -----------------------

INSTALLER = ROOT / "scripts" / "install_hooks.sh"


def _git(repo: Path, *args: str):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def test_the_installer_exists_and_is_executable():
    assert INSTALLER.exists(), "a hook that is not installed is a hook that never runs"
    assert INSTALLER.stat().st_mode & 0o111


def test_installing_the_hooks_is_what_makes_them_run(tmp_path):
    """A fresh clone has no gate: `.githooks/` is not a git directory and
    `.git/` is not cloned, so the configuration is the whole install. Run
    against a temporary repository, because the state of the developer's
    own clone is not this test's business."""
    repo = tmp_path / "clone"
    (repo / ".githooks").mkdir(parents=True)
    shutil.copyfile(HOOK, repo / ".githooks" / "pre-commit")
    _git(repo, "init", "-q", ".")

    assert _git(repo, "config", "--get", "core.hooksPath").returncode != 0, (
        "a fresh clone should start without the gate, which is what the installer is for")
    check = subprocess.run([str(INSTALLER), "--check"], cwd=repo, capture_output=True, text=True)
    assert check.returncode != 0
    assert "install_hooks.sh" in check.stdout

    install = subprocess.run([str(INSTALLER)], cwd=repo, capture_output=True, text=True)
    assert install.returncode == 0, install.stdout + install.stderr
    assert _git(repo, "config", "--get", "core.hooksPath").stdout.strip() == ".githooks"
    assert subprocess.run([str(INSTALLER), "--check"], cwd=repo,
                          capture_output=True, text=True).returncode == 0


def test_the_gate_holds_for_this_repository_too():
    """Not a check of the developer's clone (that would fail in CI, where
    nobody commits) and not a skip: this asserts only that the installer
    and the hook agree on the name of the directory."""
    assert ".githooks" in INSTALLER.read_text()
    assert (ROOT / ".githooks" / "pre-commit").exists()
