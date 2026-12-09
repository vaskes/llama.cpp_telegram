"""Every workflow says what it may do.

CodeQL alerts #7 and #8, raised 2026-12-06 against
`.github/workflows/harness-sweep.yml`: `actions/missing-workflow-permissions`,
one alert per job (`list` and `sweep`). The workflow carried no
`permissions` at all, so every token in the run fell back to the
repository's default scope -- and for a repository with forks enabled
that default can be **write**. A sweep that only reads the tree, builds
a throwaway image and runs a harness against it should never hold a
token that can push to `main`.

The rule this file holds:

  * a workflow states its scope -- at the top level, or on every one of
    its jobs. A workflow that states it nowhere is the defect the two
    alerts were about;
  * a workflow that only reads the tree says so in a way that cannot
    leave a write scope behind: the sweep is `contents: read`, and
    nothing in it says `write`.

The text is parsed, not the YAML. The repository's other workflow tests
parse the text too, and the reason is the same as theirs: the tripwire
must not need a YAML parser that the CI image may not carry, and a
tripwire that cannot run is not a tripwire.

Deliberately narrow: it checks the scope blocks, not the prose next to
them. A comment that says "read-only" is not a scope.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"

#: The sweep: a workflow that reads the tree and nothing else.
SWEEP = WORKFLOWS / "harness-sweep.yml"

#: A `permissions:` line, with the indentation that says whose it is.
PERMISSIONS = re.compile(r"^(?P<indent>\s*)permissions:\s*$")

#: A scope line inside a block: `contents: read`, or `contents: none`.
SCOPE = re.compile(r"^\s*(?P<scope>[A-Za-z0-9_-]+):\s*(?P<value>[A-Za-z0-9_-]+)\s*$")


def _files() -> list:
    assert WORKFLOWS.is_dir(), (
        f"{WORKFLOWS} does not exist -- there are no workflows to check")
    files = sorted(WORKFLOWS.glob("*.yml"))
    assert files, "there are no workflows to check"
    return files


def _blocks(text: str) -> list:
    """Every `permissions:` block: (indent, body lines)."""
    lines = text.splitlines()
    found = []
    for index, line in enumerate(lines):
        match = PERMISSIONS.match(line)
        if not match:
            continue
        indent = len(match.group("indent"))
        body = []
        for follow in lines[index + 1:]:
            if not follow.strip():
                body.append(follow)
                continue
            if len(follow) - len(follow.lstrip()) <= indent:
                break
            body.append(follow)
        found.append((indent, body))
    return found


def _scopes(body: list) -> dict:
    """The scopes a block states, as a mapping."""
    out = {}
    for line in body:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = SCOPE.match(line)
        if match:
            out[match.group("scope")] = match.group("value")
    return out


def _jobs(text: str) -> list:
    """The jobs of a workflow, as (name, body) pairs."""
    lines = text.splitlines()
    try:
        start = next(index for index, line in enumerate(lines)
                     if line.startswith("jobs:"))
    except StopIteration:
        return []
    names = []
    for index in range(start + 1, len(lines)):
        line = lines[index]
        match = re.match(r"^  (?P<name>[A-Za-z0-9_-]+):\s*$", line)
        if match:
            names.append((match.group("name"), index))
    out = []
    for position, (name, index) in enumerate(names):
        end = names[position + 1][1] if position + 1 < len(names) else len(lines)
        out.append((name, "\n".join(lines[index:end])))
    return out


@pytest.mark.parametrize("workflow", _files(), ids=lambda p: p.name)
def test_the_workflow_states_what_it_may_do(workflow):
    """A workflow that says nothing about its scope says everything.

    This is the shape of CodeQL alerts #7 and #8: the scope was left to
    the repository's default, which is not a decision anyone made.
    """
    text = workflow.read_text(encoding="utf-8")
    top = [block for block in _blocks(text) if block[0] == 0]
    if top:
        return
    jobs = _jobs(text)
    assert jobs, (
        f"{workflow.name} has no jobs to check -- the workflow's shape "
        "moved, and this check would pass by finding nothing")
    silent = [name for name, body in jobs
              if not [block for block in _blocks(body) if block[0] > 0]]
    assert not silent, (
        f"{workflow.name}: the job(s) {silent} state no `permissions`. "
        "Every job that holds a token has to say what the token may do.")


def test_the_sweep_may_only_read():
    """The sweep reads the tree. It must not hold a token that writes.

    The fix for alerts #7 and #8 was one workflow-level block, and one
    block covers both jobs -- so the block is at the top level, and it
    says `contents: read`.
    """
    text = SWEEP.read_text(encoding="utf-8")
    top = [block for block in _blocks(text) if block[0] == 0]
    assert top, (
        "the sweep workflow has no workflow-level `permissions` -- the "
        "two jobs inherit the repository's default scope instead")
    scopes = _scopes(top[0][1])
    assert scopes, (
        "the sweep's `permissions` block states no scope -- a block that "
        "says nothing says everything")
    assert scopes.get("contents") == "read", (
        f"the sweep may only read the tree, but its scope says {scopes}. "
        "It builds a throwaway image and runs a harness: it never pushes.")
    for block in _blocks(text):
        for scope, value in _scopes(block[1]).items():
            assert value != "write", (
                f"the sweep states `{scope}: write` -- a workflow that "
                "only reads the tree must not hold a token that writes")


def test_the_sweep_has_both_of_the_jobs_the_alerts_named():
    """The two alerts named two jobs. Both are still there.

    A fix that removed a job would also remove the alert, and the
    commit would look green for the wrong reason.
    """
    names = [name for name, _body in _jobs(SWEEP.read_text(encoding="utf-8"))]
    assert "list" in names, (
        f"the sweep's jobs are {names} -- the `list` job is gone")
    assert "sweep" in names, (
        f"the sweep's jobs are {names} -- the `sweep` job is gone")