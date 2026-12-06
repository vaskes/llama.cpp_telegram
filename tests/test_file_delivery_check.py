"""The delivery check counts the copies -- and it does not invent them.

The bot delivers a file, and the operator's question (2026-12-06) is how
many copies went out. The machine can count them; a person can only see
them.

The counting itself is where the interesting part is. The first version
of the check said "the same file name went out twice" and found five
doubles in the production log. All five were wrong: the model rewrites
a file under the same name in a later iteration of the same turn, and
that is a new file, not a copy. The next version counted the name and
the size, and still found a double -- which turned out to be TWO
CONCURRENT TURNS, each delivering the same file once, because the bot
handles updates at the same time and the log interleaves their lines.

So the rule this file holds is narrow and exact:

  * A COPY is the same file -- the same name AND the same size -- going
    out twice inside ONE turn;
  * a file rewritten under the same name is a new file;
  * a send that timed out is not a copy: the file went out, Telegram
    just did not answer in time -- and repeating it is exactly what the
    fix stopped doing;
  * and the attribution is by the UPDATE, because two turns can be in
    flight at once.

The rest of the file holds the two things the check must never get
wrong: the database is opened READ-ONLY (the live base is the
operator's), and the report has to say WHERE a human is expected --
otherwise the answer is a number nobody can act on.
"""
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "file_delivery_check.py"


def _load():
    """The script as a module, so its functions can be called."""
    spec = importlib.util.spec_from_file_location("file_delivery_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["file_delivery_check"] = module
    spec.loader.exec_module(module)
    return module


fdc = _load()


def _turn(update, name, size=100, times=1, thread="25"):
    """One turn of the bot, as the log carries it."""
    lines = [
        f"[dispatch] update_id={update} msg='do it'",
        f"[handle_text] ENTRY t=10.0 user_id=1 chat_type=supergroup "
        f"is_forum=True thread_id={thread} text_len=5 "
        f"text_preview='do it'",
        f"[handle_text] EARLY-RECORD t=10.0 (chat=-1004461679108, user=1, "
        f"size=5, event_id=1)",
    ]
    for _ in range(times):
        lines.append(f"[send_files] {name} ({size} bytes) went out with "
                     f"the answer")
    lines.append(f"[dispatch] processed update_id={update}")
    return lines


def test_two_turns_that_deliver_the_same_file_are_not_a_double_delivery():
    """The bot handles updates at the same time, and the log interleaves.

    Two turns, one file, two updates: the user asked twice. Calling that
    a double delivery sends the operator after a defect that is not
    there -- and the first version of this check did exactly that.
    """
    lines = []
    lines += _turn(111, "PLAN.md", 80983)
    lines += _turn(222, "PLAN.md", 80983)
    turns = fdc.parse_turns(lines)
    assert len(turns) == 2, f"the log holds {len(turns)} turn(s)"
    assert all(len(turn.documents()) == 1 for turn in turns), (
        "each turn delivered the file once: "
        f"{[len(turn.documents()) for turn in turns]}")
    assert fdc.double_deliveries(turns) == [], (
        "two turns, one file each, are not a double delivery")


def test_the_same_file_twice_in_one_turn_is_a_double_delivery():
    """The copy the incident was about."""
    lines = _turn(111, "PLAN.md", 80983, times=2)
    turns = fdc.parse_turns(lines)
    doubles = fdc.double_deliveries(turns)
    assert len(doubles) == 1, f"the check found {len(doubles)} doubles"
    turn, name, size, hows = doubles[0]
    assert name == "PLAN.md", name
    assert size == 80983, size
    assert hows == ["document", "document"], hows


def test_a_file_rewritten_under_the_same_name_is_a_new_file():
    """The model rewrites a file in a later iteration of the same turn.

    Same name, different size: that is a new file, and calling it a
    copy is a false alarm.
    """
    lines = _turn(111, "PLAN.md", 71516)
    lines.insert(-1, "[send_files] PLAN.md (80983 bytes) went out with "
                     "the answer")
    turns = fdc.parse_turns(lines)
    assert fdc.double_deliveries(turns) == [], (
        "the same name with a different size is a new file")


def test_a_send_that_timed_out_is_not_a_copy():
    """The file went out; Telegram just did not answer in time.

    Repeating such a send is exactly what the fix stopped doing -- a
    repeat is a copy, and Telegram has no idempotency key.
    """
    lines = _turn(111, "answer.txt")
    lines.insert(-1, "[send_files] answer.txt timed out; Telegram most "
                     "likely delivered it")
    turns = fdc.parse_turns(lines)
    assert fdc.double_deliveries(turns) == [], (
        "a timed-out send is not a second copy")


def test_the_ledger_counts_the_messages_of_each_chat(tmp_path):
    """The bot's own ledger: one line per delivered message.

    It is how a delivery is counted after the fact -- and it is the
    bot's own count. The chat may hold more, which is why the human is
    still asked to look.
    """
    assert fdc.read_ledger("/nonexistent/sent_messages.jsonl") == {}, (
        "a ledger that is not there is an empty ledger, not an error")
    ledger = tmp_path / "sent_messages.jsonl"
    ledger.write_text("-1004461679108\t5341\t526\n"
                      "-1004461679108\t5342\t527\n"
                      "286293081\t644\t401\n",
                      encoding="utf-8")
    counts = fdc.read_ledger(str(ledger))
    assert counts == {"-1004461679108": (2, 5342), "286293081": (1, 644)}, counts


def test_the_history_is_read_only(tmp_path):
    """The live base is the operator's, and a check that writes to it is
    a defect, not a check."""
    source = SCRIPT.read_text(encoding="utf-8")
    assert "mode=ro" in source, (
        "the check opens the database without mode=ro -- it would write to "
        "the operator's live base")
    db = tmp_path / "conversations.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, "
                 "chat_id INTEGER, thread_id TEXT, role TEXT, content TEXT)")
    conn.execute("INSERT INTO messages (chat_id, thread_id, role, content) "
                 "VALUES (?, ?, ?, ?)",
                 (-1004461679108, "25", "assistant", "the code is here"))
    conn.commit()
    conn.close()
    assert fdc.history_carries(str(db), "-1004461679108", "25", "the code")
    assert not fdc.history_carries(str(db), "-1004461679108", "25", "nothing")


def test_the_report_says_where_a_human_has_to_look(capsys):
    """A number nobody can act on is not an answer.

    The report has to name the chat, the topic and the two questions --
    that is what turns "the machine counted" into "the operator goes
    there and looks".
    """
    turns = fdc.parse_turns(_turn(111, "PLAN.md", 80983))
    fdc.report(turns, {}, None)
    printed = capsys.readouterr().out
    assert "-1004461679108" in printed, printed
    assert "topic 25" in printed, printed
    assert "point 4" in printed, printed
    assert "point 6" in printed, printed
    assert "only a person can see them" in printed, printed


def test_the_script_exits_1_when_there_is_a_double_delivery(tmp_path):
    """A double delivery is a finding, and the exit code says so."""
    log = tmp_path / "bot.log"
    log.write_text("\n".join(_turn(111, "PLAN.md", 80983, times=2)) + "\n",
                   encoding="utf-8")
    assert fdc.main(["--log", str(log)]) == 1


def test_the_script_exits_0_when_there_is_none(tmp_path):
    log = tmp_path / "bot.log"
    log.write_text("\n".join(_turn(111, "PLAN.md", 80983)) + "\n",
                   encoding="utf-8")
    assert fdc.main(["--log", str(log)]) == 0


def test_the_script_exits_2_without_a_log():
    """Nothing to look at is not a pass, and it is not a crash either."""
    assert fdc.main(["--log", "/nonexistent/bot.log"]) == 2
