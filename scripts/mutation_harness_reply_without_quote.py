#!/usr/bin/env python3
"""Mutation harness for the answer that outlives the quote (2026-12-06).

The defect: the bot answers a message that is gone. Telegram refuses the
reply with "Message to be replied not found", and the bot has a fallback
for exactly that -- allow_sending_without_reply, send the answer even if
the quote is missing. The quote is lost; the answer is not.

The fallback itself was broken. It set allow_sending_without_reply and
called reply_text again -- but reply_text ALWAYS builds reply_parameters
(that is how a reply says what it replies to), and PTB refuses the two
together:

    ValueError: 'allow_sending_without_reply' and 'reply_parameters'
    are mutually exclusive.

So the fallback raised a ValueError, the handler caught it, tried to send
a failure notice the same way, got the same ValueError, and the ANSWER
WAS LOST -- in the one case the fallback exists for. Measured on the
production host, 2026-12-06: the chat got a '[ERR text] ValueError' and
nothing else.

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

    python3 scripts/mutation_harness_reply_without_quote.py [ROOT]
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
    "tests/test_reply_after_the_answered_message_is_gone.py",
    "tests/test_telegram_html_fallback.py",
]

#: A mutation that hangs the suite is still a catch, but it has to be
#: scored within a bounded time. These files take well under a second,
#: so two minutes is a generous ceiling.
SUITE_TIMEOUT = 120

HANDLERS = ROOT / "telegram-bot" / "handlers.py"
TEST_REPLY = ROOT / "tests" / "test_reply_after_the_answered_message_is_gone.py"

#: The fallback, as it stands after the fix. Three things have to be
#: true of it: the answer goes out as a PLAIN message (reply_text cannot
#: do it -- PTB refuses the flag and the reply_parameters together), the
#: topic is kept, and the flag is there at all.
FALLBACK = (
    "            send_kwargs = dict(kwargs)\n"
    "            send_kwargs.pop(\"reply_parameters\", None)\n"
    "            send_kwargs[\"allow_sending_without_reply\"] = True\n"
)

# (name, expectation, [(path, pattern, replacement, expected_sites)])
#
# expectation "CAUGHT"  -- the suite has to go red.
# expectation "SURVIVED" -- the suite has to stay green, because the
#                          tripwire that would have caught it is gone
#                          too. That is the load-bearing proof.
MUTATIONS = [
    # --- group A: the behaviour -------------------------------------
    ("the answer is lost again", "CAUGHT", [
        (HANDLERS,
         "            return await update\.get_bot\(\)\.send_message\("
         "chat_id=chat_id,\n"
         "                                                        text=text,\n"
         "                                                        \*\*send_kwargs\)\n",
         "            return await update.message.reply_text(text, **send_kwargs)\n",
         1),
    ]),
    ("the answer lands in the General topic", "CAUGHT", [
        (HANDLERS,
         "            send_kwargs = dict\(kwargs\)\n",
         "            send_kwargs = dict(kwargs)\n"
         "            send_kwargs.pop(\"message_thread_id\", None)\n", 1),
    ]),
    ("the answer carries the flag and the reply together", "CAUGHT", [
        (HANDLERS,
         "            send_kwargs.pop\(\"reply_parameters\", None\)\n",
         "            send_kwargs[\"reply_parameters\"] = {\"message_id\": 1}\n",
         1),
    ]),
    ("every refusal is swallowed", "CAUGHT", [
        (HANDLERS,
         "            if \"Message to be replied not found\" not in str\(e\):\n"
         "                raise\n",
         "", 1),
    ]),

    # --- group B: the tripwires -------------------------------------
    ("the tripwires are gone, and the answer is lost", "SURVIVED", [
        (TEST_REPLY,
         "(?m)^async def test_the_answer_is_sent_without_the_quote_when_the_message_is_gone\(\):\n",
         "async def test_the_answer_is_sent_without_the_quote_when_the_message_is_gone():\n"
         "    return\n", 1),
        (TEST_REPLY,
         "(?m)^async def test_the_topic_is_kept_when_the_quote_is_dropped\(\):\n",
         "async def test_the_topic_is_kept_when_the_quote_is_dropped():\n"
         "    return\n", 1),
        # The third one watches the same defect from the other side: a
        # reply_text that carries the flag raises the ValueError, and
        # the check that says "the answer never carries the flag and the
        # reply together" goes red with it.
        (TEST_REPLY,
         "(?m)^async def test_the_answer_never_carries_a_reply_and_the_flag_together\(\):\n",
         "async def test_the_answer_never_carries_a_reply_and_the_flag_together():\n"
         "    return\n", 1),
        (HANDLERS,
         "            return await update\.get_bot\(\)\.send_message\("
         "chat_id=chat_id,\n"
         "                                                        text=text,\n"
         "                                                        \*\*send_kwargs\)\n",
         "            return await update.message.reply_text(text, **send_kwargs)\n",
         1),
    ]),
    ("the tripwire is gone, and the answer lands in the General topic",
     "SURVIVED", [
        (TEST_REPLY,
         "(?m)^async def test_the_topic_is_kept_when_the_quote_is_dropped\(\):\n",
         "async def test_the_topic_is_kept_when_the_quote_is_dropped():\n"
         "    return\n", 1),
        (HANDLERS,
         "            send_kwargs = dict\(kwargs\)\n",
         "            send_kwargs = dict(kwargs)\n"
         "            send_kwargs.pop(\"message_thread_id\", None)\n", 1),
    ]),
    ("the tripwire is gone, and every refusal is swallowed", "SURVIVED", [
        (TEST_REPLY,
         "(?m)^async def test_another_bad_request_is_not_swallowed\(\):\n",
         "async def test_another_bad_request_is_not_swallowed():\n    return\n",
         1),
        (HANDLERS,
         "            if \"Message to be replied not found\" not in str\(e\):\n"
         "                raise\n",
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
    # line.
    if refused or invalid:
        print(f"HOLE IN THE PROOF: {refused} refused, {invalid} invalid "
              f"-- those mutations proved nothing", flush=True)
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--short"],
                           capture_output=True, text=True)
    print("tree after the run:", dirty.stdout.strip() or "clean")
    return 1 if wrong or refused or invalid else 0


if __name__ == "__main__":
    sys.exit(main())
