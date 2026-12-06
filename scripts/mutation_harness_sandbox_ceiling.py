#!/usr/bin/env python3
"""Mutation harness for the sandbox's workspace ceiling (2026-12-06).

The incident: the operator wrote that the bot had lost its sandbox, and
every command -- a bare 'true' included -- came back with
'ConnectError('[Errno -3] Temporary failure in name resolution')'. The
chat was alive, the engine was alive, and only the shell was gone.

The side-car's own container said why, and it had been saying it for
hours: 'tb-sandbox-agent' in 'Restarting (2)', 262 restarts, exit 2, and
the agent's log:

    workspace ceiling: the workspace /workspace is a filesystem of
    1933268516864 bytes, not the 4294967296 bytes that were asked for (4g)

The first number is the host's 1.8 TB partition; the second is the 4 GiB
the agent was promised. The volume that carries the workspace was bound
to a plain directory, so the agent saw a filesystem 450 times its ceiling
and refused to serve -- the v2.21.0 guard doing its job. Nothing in the
bot said so, because the bot's own check looked at the bot's container,
and the bot's container was perfectly healthy.

The rule this wave holds has three halves, and the harness holds all
three to the tripwires:

  * ONE MOUNT, ONE OWNER. The sandbox STACK installs the unit that owns
    the workspace's ceiling: the unit's name comes from the workspace's
    path, the unit reads the path and the size from the stack's own
    environment file, and the stack's deploy refuses to come up without
    that file. This repository therefore ships no unit of its own -- it
    hands the work to the stack and retires any OTHER unit that claims
    the same mount. The stack's own history says why: the unit was
    installed BY HAND, under ONE name, for TWO deployments that share
    one host, and the second installation took the first one's unit away
    (2026-12-05);
  * THE DEPLOY ASKS THE SHELL, not the container. The same URL, the same
    bearer token, the same /bash the bot posts, and PASS only on exit 0
    and the marker -- a host with no sandbox says SKIP, a visible skip,
    never a quiet pass;
  * THE DEPLOY ASKS WHO OWNS THE CEILING. An owner that is not enabled,
    or does not run before the daemon, or a workspace that is not a
    mount point: each of those is the silent failure this wave is about,
    and the deploy is the one place that can see it;
  * AND THE TOKEN IS NEVER PRINTED -- not in the output, not in the
    report.

**Group A -- the behaviour.** Each mutation puts one of those defects
back, and the suite has to notice.

**Group B -- the tripwires.** Each mutation removes a tripwire *and* the
behaviour it is supposed to catch, and the suite has to go **green**. A
green suite with the tripwire gone is the proof that the tripwire was the
thing doing the work. Every tripwire that would notice the defect has to
go with it: silencing one of two tripwires for the same defect leaves
the other one holding the line, and the group B mutation then fails for
the wrong reason.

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

    python3 scripts/mutation_harness_sandbox_ceiling.py [ROOT]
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
    "tests/test_smoke_test_script.py",
    "tests/test_sandbox_workspace_unit.py",
]

#: A mutation that hangs the suite is still a catch, but it has to be
#: scored within a bounded time. These two files take under a second,
#: so two minutes is a generous ceiling -- and a short one, because a
#: harness that waits out a hang is a harness nobody waits for.
SUITE_TIMEOUT = 120

SMOKE = ROOT / "scripts" / "smoke_test.py"
INSTALLER = ROOT / "scripts" / "install_sandbox_workspace_unit.sh"
TEST_SMOKE = ROOT / "tests" / "test_smoke_test_script.py"
TEST_UNIT = ROOT / "tests" / "test_sandbox_workspace_unit.py"

# (name, expectation, [(path, pattern, replacement, expected_sites)])
#
# expectation "CAUGHT"  -- the suite has to go red.
# expectation "SURVIVED" -- the suite has to stay green, because the
#                          tripwire that would have caught it is gone
#                          too. That is the load-bearing proof.
MUTATIONS = [
    # --- group A: the behaviour -------------------------------------
    ("the smoke test never asks the shell", "CAUGHT", [
        (SMOKE,
         "    if sandbox_url and sandbox_token:\n"
         "        check_sandbox\\(report, sandbox_url, sandbox_token\\)\n",
         "    if False:\n"
         "        check_sandbox(report, sandbox_url, sandbox_token)\n", 1),
    ]),
    ("a shell that is not answering passes", "CAUGHT", [
        (SMOKE,
         "    except Exception as exc:  # network, DNS, TLS -- all the same here\n"
         "        report\\.add\\(\"sandbox\", FAIL,\n",
         "    except Exception as exc:  # network, DNS, TLS -- all the same here\n"
         "        report.add(\"sandbox\", PASS,\n", 1),
    ]),
    ("a command that failed passes", "CAUGHT", [
        (SMOKE,
         '    if body\\.get\\("exit_code"\\) != 0:\n',
         "    if False:\n", 1),
    ]),
    ("a command that said nothing passes", "CAUGHT", [
        (SMOKE,
         '    if SANDBOX_MARKER not in str\\(body\\.get\\("stdout"\\) or ""\\):\n',
         "    if False:\n", 1),
    ]),
    ("the token is printed", "CAUGHT", [
        (SMOKE,
         'f"the side-car is not answering: \\{type\\(exc\\).__name__\\}: \\{exc\\}\\"\\)',
         'f"the side-car is not answering: {type(exc).__name__}: {exc} {token}")', 1),
    ]),
    ("the compose file's address is never read", "CAUGHT", [
        (SMOKE,
         "    if not url and compose_file:\n"
         "        url = compose_default_url\\(compose_file\\)\n",
         "    if False and compose_file:\n"
         "        url = compose_default_url(compose_file)\n", 1),
    ]),
    ("the deploy never asks who owns the ceiling", "CAUGHT", [
        (SMOKE,
         "    check_ceiling\\(report, args\\.sandbox_env_file\\)\n",
         "    pass  # the ceiling is not asked about\n", 1),
    ]),
    ("a ceiling without an enabled owner passes", "CAUGHT", [
        (SMOKE,
         '    code, _out = run\\(\\["systemctl", "is-enabled", owner\\]\\)\n'
         '    if code != 0:\n',
         '    code, _out = run(["systemctl", "is-enabled", owner])\n'
         '    if False:\n', 1),
    ]),
    ("an owner that does not run before the daemon passes", "CAUGHT", [
        (SMOKE,
         '    if "Before=docker\\.service" not in unit_text:\n',
         "    if False:\n", 1),
    ]),
    ("a workspace that is not a mount point passes", "CAUGHT", [
        (SMOKE,
         "    if code != 0 or not source:\n",
         "    if False:\n", 1),
    ]),
    ("the installer does not hand the ceiling to the stack", "CAUGHT", [
        (INSTALLER,
         r'bash "\$SANDBOX/tools/install-workspace-unit\.sh" '
         r'"\$SANDBOX" "\$ENV_FILE" "\$WORKSPACE_PATH"',
         "true", 1),
    ]),
    ("the handover does not carry the environment file", "CAUGHT", [
        (INSTALLER,
         r'bash "\$SANDBOX/tools/install-workspace-unit\.sh" '
         r'"\$SANDBOX" "\$ENV_FILE" "\$WORKSPACE_PATH"',
         'bash "$SANDBOX/tools/install-workspace-unit.sh" '
         '"$SANDBOX" "" "$WORKSPACE_PATH"', 1),
    ]),
    ("the installer writes a unit of its own", "CAUGHT", [
        (INSTALLER,
         "echo \"\\[workspace\\] handing the ceiling to the stack's own installer\"\n",
         "echo \"[workspace] handing the ceiling to the stack's own installer\"\n"
         "cp \"$HERE/legacy.service\" /etc/systemd/system/legacy.service\n", 1),
    ]),
    ("the installer does not retire a second owner", "CAUGHT", [
        (INSTALLER,
         "    systemctl disable --now \"\\$name\" >/dev/null 2>&1 \\|\\| true\n",
         "", 1),
    ]),
    ("the installer does not check that the ceiling is a fact", "CAUGHT", [
        (INSTALLER,
         "SOURCE=\\$\\(findmnt -n -o SOURCE --mountpoint \"\\$WORKSPACE_PATH\" "
         "2>/dev/null \\| head -1\\)\n"
         "\\[ -n \"\\$SOURCE\" \\] \\|\\| fail "
         "\"\\$WORKSPACE_PATH is not a mount point -- the ceiling is a "
         "promise, not a fact\"\n",
         "", 1),
    ]),
    ("the installer does not check that the owner is enabled", "CAUGHT", [
        (INSTALLER,
         "systemctl is-enabled \"\\$OWNER\" >/dev/null 2>&1 \\\\\n"
         "    \\|\\| fail \"the owner of the ceiling \\(\\$OWNER\\) is not "
         "enabled -- a reboot would bring the stack up against a plain "
         "directory\"\n",
         "", 1),
    ]),

    # --- group B: the tripwires -------------------------------------
    ("the tripwire is gone, and a shell that is not answering passes",
     "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_a_dead_sandbox_fails\\(monkeypatch\\):\n",
         "def test_a_dead_sandbox_fails(monkeypatch):\n    return\n", 1),
        (SMOKE,
         "    except Exception as exc:  # network, DNS, TLS -- all the same here\n"
         "        report\\.add\\(\"sandbox\", FAIL,\n",
         "    except Exception as exc:  # network, DNS, TLS -- all the same here\n"
         "        report.add(\"sandbox\", PASS,\n", 1),
    ]),
    ("the tripwire is gone, and the compose file's address is never read",
     "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_the_address_comes_from_the_compose_file_when_the_env_has_none\\(\n"
         "        tmp_path\\):\n",
         "def test_the_address_comes_from_the_compose_file_when_the_env_has_none(\n"
         "        tmp_path):\n"
         "    return\n", 1),
        (SMOKE,
         "    if not url and compose_file:\n"
         "        url = compose_default_url\\(compose_file\\)\n",
         "    if False and compose_file:\n"
         "        url = compose_default_url(compose_file)\n", 1),
    ]),
    ("the tripwire is gone, and the token is printed", "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_the_sandbox_check_never_prints_the_token"
         "\\(monkeypatch, capsys\\):\n",
         "def test_the_sandbox_check_never_prints_the_token(monkeypatch, capsys):\n"
         "    return\n", 1),
        (SMOKE,
         'f"the side-car is not answering: \\{type\\(exc\\).__name__\\}: \\{exc\\}\\"\\)',
         'f"the side-car is not answering: {type(exc).__name__}: {exc} {token}")', 1),
    ]),
    ("the tripwire is gone, and the deploy never asks who owns the ceiling",
     "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_the_smoke_test_asks_who_owns_the_ceiling\\(monkeypatch\\):\n",
         "def test_the_smoke_test_asks_who_owns_the_ceiling(monkeypatch):\n"
         "    return\n", 1),
        (SMOKE,
         "    check_ceiling\\(report, args\\.sandbox_env_file\\)\n",
         "    pass  # the ceiling is not asked about\n", 1),
    ]),
    ("the tripwire is gone, and a ceiling without an enabled owner passes",
     "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_a_ceiling_without_an_enabled_owner_fails\\(tmp_path\\):\n",
         "def test_a_ceiling_without_an_enabled_owner_fails(tmp_path):\n"
         "    return\n", 1),
        (SMOKE,
         '    code, _out = run\\(\\["systemctl", "is-enabled", owner\\]\\)\n'
         '    if code != 0:\n',
         '    code, _out = run(["systemctl", "is-enabled", owner])\n'
         '    if False:\n', 1),
    ]),
    ("the tripwire is gone, and an owner that does not run before the daemon "
     "passes", "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_an_owner_that_does_not_run_before_the_daemon_fails"
         "\\(tmp_path\\):\n",
         "def test_an_owner_that_does_not_run_before_the_daemon_fails(tmp_path):\n"
         "    return\n", 1),
        (SMOKE,
         '    if "Before=docker\\.service" not in unit_text:\n',
         "    if False:\n", 1),
    ]),
    ("the tripwire is gone, and the installer does not hand the ceiling to "
     "the stack", "SURVIVED", [
        (TEST_UNIT,
         "(?m)^def test_the_installer_hands_the_ceiling_to_the_stacks_own_installer"
         "\\(\\):\n",
         "def test_the_installer_hands_the_ceiling_to_the_stacks_own_installer():\n"
         "    return\n", 1),
        (INSTALLER,
         r'bash "\$SANDBOX/tools/install-workspace-unit\.sh" '
         r'"\$SANDBOX" "\$ENV_FILE" "\$WORKSPACE_PATH"',
         "true", 1),
    ]),
    ("the tripwire is gone, and the installer writes a unit of its own",
     "SURVIVED", [
        (TEST_UNIT,
         "(?m)^def test_the_repository_ships_no_second_owner_of_the_mount\\(\\):\n",
         "def test_the_repository_ships_no_second_owner_of_the_mount():\n"
         "    return\n", 1),
        (INSTALLER,
         'echo "\\[workspace\\] handing the ceiling to the stack\'s own installer"\n',
         'echo "[workspace] handing the ceiling to the stack\'s own installer"\n'
         'cp "\\$HERE/legacy.service" /etc/systemd/system/legacy.service\n', 1),
    ]),
    ("the tripwire is gone, and the installer does not check that the ceiling "
     "is a fact", "SURVIVED", [
        (TEST_UNIT,
         "(?m)^def test_the_installer_checks_that_the_ceiling_is_a_fact\\(\\):\n",
         "def test_the_installer_checks_that_the_ceiling_is_a_fact():\n"
         "    return\n", 1),
        (INSTALLER,
         "SOURCE=\\$\\(findmnt -n -o SOURCE --mountpoint \"\\$WORKSPACE_PATH\" "
         "2>/dev/null \\| head -1\\)\n"
         "\\[ -n \"\\$SOURCE\" \\] \\|\\| fail "
         "\"\\$WORKSPACE_PATH is not a mount point -- the ceiling is a "
         "promise, not a fact\"\n",
         "", 1),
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
