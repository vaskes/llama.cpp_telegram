#!/usr/bin/env python3
"""Mutation harness for the pulse (2026-12-04).

The incident: the operator asked the bot to work in a repository, and the
chat went quiet for nine minutes. The engine was idle the whole time -- the
bot was waiting for the sandbox -- and the side-car measured the tool call
itself: duration_ms=556038, exit=0. Nine minutes and sixteen seconds of
honest work, and the only thing the user could see was a reasoning bubble
that had stopped growing the moment the tool started. There was no way to
tell "working" from "hung" except to wait.

So the bubble carries a pulse while a tool runs: the tool's name and the
elapsed time, refreshed on a slow clock. The rules this harness holds the
pulse to:

  * the pulse reaches the bubble, and it names the tool;
  * the pulse is ADDED to the reasoning, not swapped for it;
  * the pulse stops the moment the tool returns -- a bubble that keeps
    ticking after the work is done is a lie;
  * a failing tool still fails, and the pulse does not swallow it;
  * a silent turn (a message addressed to another human in a group) gets
    no status line at all;
  * the status counts against the payload budget, so the bubble cannot be
    pushed past Telegram's limit by the very line that is supposed to
    keep it visible.

**Group A -- the behaviour.** Each mutation puts one of those defects
back, and the suite has to notice.

**Group B -- the tripwires.** Each mutation removes a tripwire *and* the
behaviour it is supposed to catch, and the suite has to go **green**. A
green suite with the tripwire gone is the proof that the tripwire was the
thing doing the work. Every tripwire that would notice the defect has to
go with it: silencing one of two tripwires for the same defect leaves the
other one holding the line, and the group B mutation then fails for the
wrong reason.

The rules this harness holds itself to:

  * clean-tree preflight; without a PASS on the unmutated tree the word
    CAUGHT is meaningless;
  * the number of sites has to be what the mutation claims -- a mutation
    that does not change the source is REFUSED, never reported as
    SURVIVED;
  * compile() validates, not ast.parse;
  * the suite is the judge. A hang is caught-by-hang, not a pass;
  * the name of the test that went red is printed;
  * the mutated files are restored whatever happens, and the restore is
    verified byte for byte;
  * the tripwires are silenced with a return at the top of the test body,
    not by renaming the function.

    python3 scripts/mutation_harness_tool_pulse.py [ROOT]
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else
            Path(__file__).resolve().parent.parent).resolve()
IMAGE = os.environ.get("MUTATION_HARNESS_IMAGE", "")

#: The files that carry the rule and the tests that catch it.
TARGETS = [
    "tests/test_tool_pulse.py",
    # The thinking module's own tripwires: the pulse is added to the
    # bubble it owns, and a change there must not break them.
    "tests/test_c4_thinking.py",
    # The loop's own tripwires: the pulse is wired into the iteration.
    "tests/test_llm_iteration.py",
]

#: A mutation that hangs the suite is still a catch, but it has to be
#: scored within a bounded time. The suite itself takes about nine
#: seconds, so two minutes is a generous ceiling -- and a short one,
#: because a harness that waits out a hang is a harness nobody waits
#: for.
SUITE_TIMEOUT = 120

THINKING = ROOT / "telegram-bot" / "llm_thinking.py"
ITERATION = ROOT / "telegram-bot" / "llm_iteration.py"
TEST_PULSE = ROOT / "tests" / "test_tool_pulse.py"
TEST_THINKING = ROOT / "tests" / "test_c4_thinking.py"

#: The block that stops the pulse when the tool returns. Both halves of
#: it are load-bearing: cancelling without awaiting leaves a pending
#: task behind, and awaiting without cancelling waits for a loop that
#: never ends. The mutation that removes it leaves the pulse ticking --
#: which is the defect, and not a hang: the orphan task keeps editing
#: the bubble in the background while the suite carries on.
STOP_BLOCK = (
    "        finally:\n"
    "            pulse\\.cancel\\(\\)\n"
    "            with contextlib\\.suppress\\(asyncio\\.CancelledError\\):\n"
    "                await pulse\n"
)

# (name, expectation, [(path, pattern, replacement, expected_sites)])
#
# expectation "CAUGHT"  -- the suite has to go red.
# expectation "SURVIVED" -- the suite has to stay green, because the
#                          tripwire that would have caught it is gone
#                          too. That is the load-bearing proof.
MUTATIONS = [
    # --- group A: the behaviour -------------------------------------
    ("the pulse never reaches the bubble", "CAUGHT", [
        (ITERATION,
         "        if self.thinking_msg is None or self.silent:\n"
         "            return await execute_tool\\(fn_name, args, deps\\)\n",
         "        if True:\n"
         "            return await execute_tool(fn_name, args, deps)\n", 1),
    ]),
    ("the pulse replaces the reasoning instead of joining it", "CAUGHT", [
        (THINKING,
         r'        body = f"\{body\}\\n\\n\{status\}" if body else status\n',
         "        body = status\n", 1),
    ]),
    ("the pulse keeps ticking after the tool returns", "CAUGHT", [
        (ITERATION, STOP_BLOCK, "        finally:\n            pass\n", 1),
    ]),
    ("the status is trimmed away by the payload budget", "CAUGHT", [
        (THINKING,
         "    if status:\n",
         "    if False:\n", 1),
    ]),
    ("a silent turn gets the pulse", "CAUGHT", [
        (THINKING,
         "    if silent:\n",
         "    if False:\n", 1),
    ]),
    ("the pulse changes the tool's result", "CAUGHT", [
        (ITERATION,
         "        try:\n            return await tool\n",
         "        try:\n            await tool\n"
         "            return 'not the result'\n", 1),
    ]),
    ("the pulse swallows the tool's failure", "CAUGHT", [
        (ITERATION,
         "        try:\n            return await tool\n",
         "        try:\n            return await tool\n"
         "        except Exception:\n            return None\n", 1),
    ]),

    # --- group B: the tripwires -------------------------------------
    ("the tripwires are gone, and the pulse never reaches the bubble",
     "SURVIVED", [
        (TEST_PULSE,
         "(?m)^async def test_the_bubble_carries_the_pulse_while_the_tool_runs\\(monkeypatch\\):\n",
         "async def test_the_bubble_carries_the_pulse_while_the_tool_runs(monkeypatch):\n"
         "    return\n", 1),
        (TEST_PULSE,
         "(?m)^async def test_the_pulse_keeps_the_reasoning_on_the_bubble\\(monkeypatch\\):\n",
         "async def test_the_pulse_keeps_the_reasoning_on_the_bubble(monkeypatch):\n"
         "    return\n", 1),
        (TEST_PULSE,
         "(?m)^async def test_the_pulse_stops_when_the_tool_returns\\(monkeypatch\\):\n",
         "async def test_the_pulse_stops_when_the_tool_returns(monkeypatch):\n"
         "    return\n", 1),
        (ITERATION,
         "        if self.thinking_msg is None or self.silent:\n"
         "            return await execute_tool\\(fn_name, args, deps\\)\n",
         "        if True:\n"
         "            return await execute_tool(fn_name, args, deps)\n", 1),
    ]),
    ("the tripwires are gone, and the pulse ticks forever", "SURVIVED", [
        (TEST_PULSE,
         "(?m)^async def test_the_pulse_stops_when_the_tool_returns\\(monkeypatch\\):\n",
         "async def test_the_pulse_stops_when_the_tool_returns(monkeypatch):\n"
         "    return\n", 1),
        (TEST_PULSE,
         "(?m)^async def test_a_failing_tool_still_raises_and_stops_the_pulse\\(monkeypatch\\):\n",
         "async def test_a_failing_tool_still_raises_and_stops_the_pulse(monkeypatch):\n"
         "    return\n", 1),
        (ITERATION, STOP_BLOCK, "        finally:\n            pass\n", 1),
    ]),
    ("the tripwires are gone, and a silent turn gets the pulse", "SURVIVED", [
        (TEST_PULSE,
         "(?m)^async def test_no_pulse_when_the_turn_is_silent\\(monkeypatch\\):\n",
         "async def test_no_pulse_when_the_turn_is_silent(monkeypatch):\n"
         "    return\n", 1),
        (TEST_THINKING,
         "(?m)^async def test_silent_never_touches_telegram\\(clock\\):\n",
         "async def test_silent_never_touches_telegram(clock):\n"
         "    return\n", 1),
        (THINKING,
         "    if silent:\n",
         "    if False:\n", 1),
    ]),
    ("the tripwires are gone, and the tool's failure is swallowed",
     "SURVIVED", [
        (TEST_PULSE,
         "(?m)^async def test_a_failing_tool_still_raises_and_stops_the_pulse\\(monkeypatch\\):\n",
         "async def test_a_failing_tool_still_raises_and_stops_the_pulse(monkeypatch):\n"
         "    return\n", 1),
        (ITERATION,
         "        try:\n            return await tool\n",
         "        try:\n            return await tool\n"
         "        except Exception:\n            return None\n", 1),
    ]),
]


def _command():
    if IMAGE:
        return ["docker", "run", "--rm", "-v", f"{ROOT}:/w", "-w", "/w",
                "-e", "CONVERSATIONS_DB=/tmp/mut.db", "-e", "ALLOWED_USER_IDS=1",
                IMAGE, "python", "-m", "pytest", *TARGETS, "-q", "-rf",
                "-p", "no:cacheprovider"]
    return [sys.executable, "-m", "pytest", *TARGETS, "-q", "-rf",
            "-p", "no:cacheprovider"]


def run_tests():
    try:
        proc = subprocess.run(_command(), cwd=str(ROOT), capture_output=True,
                              text=True, timeout=SUITE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "hang", "the suite did not finish", []
    out = proc.stdout + proc.stderr
    tail = [line for line in out.splitlines()
            if " passed" in line or " failed" in line or "error" in line.lower()]
    who = [line.split("::")[-1].split(" ")[0]
           for line in out.splitlines() if line.startswith("FAILED ")]
    return ("fail" if proc.returncode != 0 else "pass"), \
           (tail[-1].strip() if tail else "(no summary)"), who


def _restore(path: Path, before: bytes):
    path.write_bytes(before)
    if path.read_bytes() != before:
        raise SystemExit(f"RESTORE FAILED for {path} -- the tree is dirty")


def main():
    print(f"root: {ROOT}")
    print(f"runner: {'docker ' + IMAGE if IMAGE else sys.executable}")
    print("=== preflight on the CLEAN tree ===", flush=True)
    verdict, summary, _who = run_tests()
    print("  ", summary, flush=True)
    if verdict != "pass":
        print("PREFLIGHT FAILED -- the harness would be measuring itself")
        return 2

    caught = survivors = refused = invalid = 0
    wrong = []
    for name, expectation, ops in MUTATIONS:
        before = {}
        try:
            mutated = {}
            total = 0
            refused_here = False
            for path, pattern, replacement, expect in ops:
                # The source of an op is the CURRENT state of the file,
                # including the ops that already ran on it. Re-reading
                # the file from disk each time would undo the previous
                # op, and the harness would score a mutation it never
                # actually applied.
                text = mutated.get(path, path.read_text(encoding="utf-8"))
                found = list(re.finditer(pattern, text, re.M))
                if len(found) != expect:
                    refused += 1
                    refused_here = True
                    print(f"  REFUSED {name}: expected {expect} site(s) for "
                          f"{pattern[:44]!r}, found {len(found)}. Refusing to "
                          f"score a mutation that did not apply where "
                          f"claimed.", flush=True)
                    break
                total += len(found)
                mutated[path] = re.sub(pattern, replacement.replace("\\", "\\\\"),
                                       text, flags=re.M)
            if refused_here:
                continue

            for path, src in mutated.items():
                if src == path.read_text(encoding="utf-8"):
                    invalid += 1
                    print(f"  INVALID {name}: the substitution produced "
                          f"identical text in {path.name}", flush=True)
                    break
                before[path] = path.read_bytes()
                path.write_text(src, encoding="utf-8")
            else:
                for path, src in mutated.items():
                    if path.suffix == ".py":
                        try:
                            compile(src, str(path), "exec")
                        except SyntaxError as e:
                            invalid += 1
                            print(f"  INVALID {name}: {path.name} does not "
                                  f"compile -- it caught nothing ({e})",
                                  flush=True)
                            break
                else:
                    verdict, summary, who = run_tests()
                    red = verdict == "fail"
                    hung = verdict == "hang"
                    by = ("  by: " + ", ".join(who[:3])) if who else ""
                    if expectation == "CAUGHT":
                        if red or hung:
                            caught += 1
                            word = "CAUGHT" if red else "CAUGHT-BY-HANG"
                            print(f"  {word} {name}  [{total} site(s)]  "
                                  f"{summary}{by}", flush=True)
                        else:
                            wrong.append(name)
                            survivors += 1
                            print(f"  SURVIVED {name}  [{total} site(s)]  "
                                  f"{summary}{by}  <-- expected CAUGHT",
                                  flush=True)
                    else:  # SURVIVED
                        if not red and not hung:
                            survivors += 1
                            print(f"  SURVIVED {name}  [{total} site(s)]  "
                                  f"{summary}  (the tripwire was the thing "
                                  f"catching it)", flush=True)
                        else:
                            wrong.append(name)
                            print(f"  CAUGHT {name}  [{total} site(s)]  "
                                  f"{summary}{by}  <-- expected SURVIVED: "
                                  f"something else is also guarding this",
                                  flush=True)
        finally:
            for path, blob in before.items():
                _restore(path, blob)

    print(f"\n{caught} caught, {survivors} survived, {refused} refused, "
          f"{invalid} invalid  ({len(MUTATIONS)} mutations)", flush=True)
    if wrong:
        print("WRONG VERDICT:", wrong, flush=True)
    # A refused or invalid mutation is a hole in the proof, not a pass:
    # the mutation never reached the code, so it proved nothing about
    # it. Counting it as neither caught nor survived let a dead anchor
    # sit in this file for months while the harness printed a green
    # line. The rule the harness holds itself to says so: "a drifted
    # anchor is REFUSED, never reported as SURVIVED" -- and a refused
    # mutation has to be loud enough to stop the run.
    if refused or invalid:
        print(f"HOLE IN THE PROOF: {refused} refused, {invalid} invalid "
              f"-- those mutations proved nothing", flush=True)
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--short"],
                           capture_output=True, text=True)
    print("tree after the run:", dirty.stdout.strip() or "clean")
    return 1 if wrong or refused or invalid else 0


if __name__ == "__main__":
    sys.exit(main())
