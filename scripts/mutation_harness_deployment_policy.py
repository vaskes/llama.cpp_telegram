#!/usr/bin/env python3
"""Mutation harness for the deployment's own numbers (2026-12-06).

The question this wave answers: the bot's belief about the side-car is a
file of numbers -- the contract -- and the deployment has numbers of its
own, in its own files. Nothing compared the two.

The repository's tripwire compares the contract with the PINNED side-car's
source: that is the CODE. The host runs a DEPLOYMENT, and a deployment can
set a knob the code does not carry -- the environment file wins over the
compose file's default, and the operator's file is what the containers run
with. So a belief can be right about the code and wrong about the
deployment, and the bot goes on telling the user a ceiling that the
deployment moved.

So the deploy asks the deployment. `scripts/smoke_test.py` reads the
contract (not a copy of it), reads the stack's environment file and the
stack's compose file, and compares what the deployment says with what the
bot believes.

The rules this harness holds the tripwires to:

  * THE DEPLOYMENT IS ASKED. The check is wired into the script, so it
    runs at the moment it is needed -- a deploy, on the host whose
    deployment may have moved a knob.
  * A MISMATCH IS A FAIL, and the row names both numbers: the knob's and
    the bot's.
  * THE ENVIRONMENT FILE WINS over the compose file's default, because
    that is what the containers run with.
  * A KNOB THE DEPLOYMENT DOES NOT STATE IS A VISIBLE SKIP -- never a
    quiet pass. A host with no sandbox stack has nothing to check, and it
    has to say so.
  * ONE NUMBER, ONE PLACE. The check reads the contract; it does not copy
    the numbers into itself.
  * AND THE TOKEN IS NEVER PRINTED -- not in the output, not in the
    report.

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

    python3 scripts/mutation_harness_deployment_policy.py [ROOT]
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
TARGETS = ["tests/test_smoke_test_script.py"]

#: A mutation that hangs the suite is still a catch, but it has to be
#: scored within a bounded time. This file takes under a second, so two
#: minutes is a generous ceiling.
SUITE_TIMEOUT = 120

SMOKE = ROOT / "scripts" / "smoke_test.py"
TEST_SMOKE = ROOT / "tests" / "test_smoke_test_script.py"

# (name, expectation, [(path, pattern, replacement, expected_sites)])
#
# expectation "CAUGHT"  -- the suite has to go red.
# expectation "SURVIVED" -- the suite has to stay green, because the
#                          tripwire that would have caught it is gone
#                          too. That is the load-bearing proof.
MUTATIONS = [
    # --- group A: the behaviour -------------------------------------
    ("the deploy never asks the deployment", "CAUGHT", [
        (SMOKE,
         "    check_deployment_policy\\(report, contract_path=args\\.contract,\\n"
         "                            env_file=args\\.sandbox_env_file,\\n"
         "                            compose_file=args\\.sandbox_compose_file\\)\\n",
         "    pass  # the deployment is not asked about\n", 1),
    ]),
    ("a knob the deployment disagrees with passes", "CAUGHT", [
        (SMOKE,
         "        if actual != expected:\\n",
         "        if False:\n", 1),
    ]),
    ("the environment file does not win over the compose default", "CAUGHT", [
        (SMOKE,
         "    value = \\(env_values\\.get\\(key\\) or \"\"\\)\\.strip\\(\\)\\n"
         "    if value:\\n"
         "        return value, \"the environment file\"\\n",
         "    value = (env_values.get(key) or \"\").strip()\n"
         "    if False:\n"
         "        return value, \"the environment file\"\n", 1),
    ]),
    ("a knob the deployment does not state passes quietly", "CAUGHT", [
        (SMOKE,
         "            report\\.add\\(f\"policy: \\{label\\}\", SKIP,\\n",
         "            report.add(f\"policy: {label}\", PASS,\n", 2),
    ]),
    ("the contract's numbers are copied into the script", "CAUGHT", [
        (SMOKE,
         "        expected = getattr\\(contract, name, None\\)\\n",
         "        expected = 52428800 if name == \"SANDBOX_FILE_POLICY_BYTES\" "
         "else 67108864 if name == \"SANDBOX_UPLOAD_MAX_BYTES\" else "
         "3600 if name == \"EXEC_TIMEOUT_SECONDS\" else 1048576\n", 1),
    ]),

    # --- group B: the tripwires -------------------------------------
    ("the tripwire is gone, and a knob the deployment disagrees with passes",
     "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_a_knob_the_deployment_disagrees_with_fails\\(tmp_path\\):\\n",
         "def test_a_knob_the_deployment_disagrees_with_fails(tmp_path):\n"
         "    return\n", 1),
        (SMOKE,
         "        if actual != expected:\\n",
         "        if False:\n", 1),
    ]),
    ("the tripwire is gone, and the environment file does not win over the "
     "compose default", "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_the_environment_file_wins_over_the_compose_default"
         "\\(tmp_path\\):\\n",
         "def test_the_environment_file_wins_over_the_compose_default(tmp_path):\n"
         "    return\n", 1),
        (TEST_SMOKE,
         "(?m)^def test_the_deployment_policy_passes_when_the_deployment_says_"
         "the_same_numbers\\(\n        tmp_path\\):\\n",
         "def test_the_deployment_policy_passes_when_the_deployment_says_"
         "the_same_numbers(\n        tmp_path):\n"
         "    return\n", 1),
        (SMOKE,
         "    value = \\(env_values\\.get\\(key\\) or \"\"\\)\\.strip\\(\\)\\n"
         "    if value:\\n"
         "        return value, \"the environment file\"\\n",
         "    value = (env_values.get(key) or \"\").strip()\n"
         "    if False:\n"
         "        return value, \"the environment file\"\n", 1),
    ]),
    ("the tripwire is gone, and a knob the deployment does not state passes "
     "quietly", "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_a_knob_the_deployment_does_not_state_is_a_visible_skip"
         "\\(tmp_path\\):\\n",
         "def test_a_knob_the_deployment_does_not_state_is_a_visible_skip(tmp_path):\n"
         "    return\n", 1),
        (SMOKE,
         "            report\\.add\\(f\"policy: \\{label\\}\", SKIP,\\n",
         "            report.add(f\"policy: {label}\", PASS,\n", 2),
    ]),
    ("the tripwire is gone, and the deploy never asks the deployment",
     "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_the_smoke_test_asks_the_deployment_what_it_says"
         "\\(monkeypatch\\):\\n",
         "def test_the_smoke_test_asks_the_deployment_what_it_says(monkeypatch):\n"
         "    return\n", 1),
        (SMOKE,
         "    check_deployment_policy\\(report, contract_path=args\\.contract,\\n"
         "                            env_file=args\\.sandbox_env_file,\\n"
         "                            compose_file=args\\.sandbox_compose_file\\)\\n",
         "    pass  # the deployment is not asked about\n", 1),
    ]),
    ("the tripwire is gone, and the contract's numbers are copied into the "
     "script", "SURVIVED", [
        (TEST_SMOKE,
         "(?m)^def test_the_check_reads_the_numbers_from_the_contract_and_"
         "does_not_copy_them\\(\\):\\n",
         "def test_the_check_reads_the_numbers_from_the_contract_and_"
         "does_not_copy_them():\n"
         "    return\n", 1),
        (SMOKE,
         "        expected = getattr\\(contract, name, None\\)\\n",
         "        expected = 52428800 if name == \"SANDBOX_FILE_POLICY_BYTES\" "
         "else 67108864 if name == \"SANDBOX_UPLOAD_MAX_BYTES\" else "
         "3600 if name == \"EXEC_TIMEOUT_SECONDS\" else 1048576\n", 1),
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
    if refused or invalid:
        print(f"HOLE IN THE PROOF: {refused} refused, {invalid} invalid "
              f"-- those mutations proved nothing", flush=True)
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--short"],
                           capture_output=True, text=True)
    print("tree after the run:", dirty.stdout.strip() or "clean")
    return 1 if wrong or refused or invalid else 0


if __name__ == "__main__":
    sys.exit(main())
