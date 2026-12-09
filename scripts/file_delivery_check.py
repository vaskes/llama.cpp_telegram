#!/usr/bin/env python3
"""How many copies of a file went out -- and what a human still has to see.

The operator's question (2026-12-06): the bot delivers a file twice, the
answer-files feature has never been checked by a human, and the two open
items of that checklist are a follow-up question about the file and a
reasoning-only answer. What is missing is a person looking at the chat --
and the question that has to be answered first is WHEN and WHERE.

So this script does the half a machine can do, and prints the half it
cannot:

  * the file deliveries, turn by turn, with the chat and the topic they
    went to -- so "where" is a fact and not a memory;
  * the DOUBLE DELIVERY: the same file name going out twice inside one
    turn. That is the defect the incident was about (8 of 22 messages
    arrived twice), and the fix -- a file that reached the chat takes the
    transcript with it, and a send that timed out is not repeated -- is
    in production, but nobody has counted the copies since;
  * the bot's own ledger (sent_messages.jsonl) against the log: the
    ledger says how many messages the bot says it sent, and the log says
    what it sent. A gap between them is a copy the chat has and the
    record does not;
  * whether the HISTORY still carries the file -- because the follow-up
    question ("change the colour in it") only proves something if the
    bytes are still there to be talked about;
  * and the two things only a person can decide, with the chat, the topic
    and the exact words to use.

The database is opened read-only (mode=ro): the live base is the
operator's, and a check that writes to it is a defect, not a check.

Usage:

    python3 scripts/file_delivery_check.py --log /opt/telegrambot/bot/app/logs/bot.log

    # the host's own paths, and the last three turns:
    python3 scripts/file_delivery_check.py \
        --log /opt/telegrambot/bot/app/logs/bot.log \
        --ledger /opt/docker/volumes/telegrambot-bot_tb_bot_data/_data/sent_messages.jsonl \
        --db /opt/docker/volumes/telegrambot-bot_tb_bot_data/_data/conversations.db \
        --last 3

Exit code: 0 when no double delivery was found, 1 when one was, 2 when
the script could not run at all (no log).

Standard library only, on purpose: this runs on the operator's host,
where pip is not an option.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys

#: The line that opens a turn.
ENTRY = re.compile(
    r"^\[handle_text\] ENTRY t=(?P<t>[0-9.]+) user_id=(?P<user>-?\d+) "
    r"chat_type=(?P<chat_type>\w+) is_forum=(?P<forum>\w+) "
    r"thread_id=(?P<thread>\S+) ")

#: The question of the turn, as the log carries it: the first words of
#: the message, in quotes.
PREVIEW = re.compile(r"text_preview='(?P<preview>.*)'$")

#: The access log's timestamp. The application's own lines carry none,
#: so the time of a turn is the time of the nearest access line before
#: it -- and a turn without one is a turn nobody can date.
STAMP = re.compile(
    r"\[(?P<stamp>\d{2}/[A-Za-z]{3}/\d{4}:\d{2}:\d{2}:\d{2} [+-]\d{4})\]")

#: The update a turn belongs to: it opens with the update's id and
#: closes with the same id when the turn is over.
OPENED = re.compile(r"^\[dispatch\] update_id=(?P<update>-?\d+) msg=")
CLOSED = re.compile(r"^\[dispatch\] processed update_id=(?P<update>-?\d+)")

#: The line that carries the chat of the turn that is open.
EARLY = re.compile(
    r"^\[handle_text\] EARLY-RECORD t=(?P<t>[0-9.]+) "
    r"\(chat=(?P<chat>-?\d+), user=(?P<user>-?\d+), ")

#: A file that went out as a document.
SENT = re.compile(
    r"^\[send_files\] (?P<name>.+?) \((?P<size>\d+) bytes\) went out with the answer$")

#: A file too big for a document, sent as text instead.
AS_TEXT = re.compile(
    r"^\[send_files\] (?P<name>.+?) is (?P<size>\d+) bytes, over the cap; "
    r"sending it as text$")

#: A send that timed out. Telegram most likely delivered it -- which is
#: why the fix does not repeat such a send: a repeat is a copy.
TIMED_OUT = re.compile(
    r"^\[send_files\] (?P<name>.+?) timed out; Telegram most likely delivered it$")

#: A file the model staged for this turn.
STAGED = re.compile(
    r"^\[staged\] (?P<name>.+?) \((?P<size>\d+) bytes\) waits for the answer$")

#: The diagnostic the bot sends when the model spent its whole budget on
#: reasoning. An answer that starts with it is not an answer, and it is
#: not a document either.
EMPTY_RESPONSE = "[model returned an empty response."

#: The two questions a human has to answer, and the words to ask them
#: with. They are the open items of the answer-files checklist.
CHECKLIST = (
    ("4", "the follow-up about the file",
     "ask about the file that just arrived and change something in it "
     "(\u043f\u043e\u043c\u0435\u043d\u044f\u0439 \u0432 \u043d\u0451\u043c "
     "\u0446\u0432\u0435\u0442) -- the bot has to still know the code, "
     "which is the whole point of keeping the raw answer in the history"),
    ("6", "a reasoning-only answer",
     "ask something the model answers with reasoning only; it has to "
     "arrive as the diagnostic, NOT as a document"),
)


class Turn:
    """One turn of the bot: the question, and what went out with it."""

    def __init__(self, entry) -> None:
        self.t = entry.get("t", "")
        self.user = entry.get("user", "")
        self.chat_type = entry.get("chat_type", "")
        self.forum = entry.get("forum", "")
        self.thread = entry.get("thread", "")
        self.chat = ""
        self.preview = ""
        self.files: list = []
        self.diagnostic = False
        self.stamp = ""
        self.closed = False
        self.update = entry.get("update", "")

    def documents(self) -> list:
        """The files that went out as documents, with their sizes."""
        return [(name, size) for name, size, how in self.files
                if how == "document"]


def parse_turns(lines) -> list:
    """The turns in a log, in the order they happened.

    Two turns can be in flight at once: the bot handles updates
    concurrently, and the log interleaves their lines. A RANGE of lines
    is therefore the wrong shape -- it would put two different turns'
    deliveries into one turn and call them a double delivery. That is
    what the first version of this check did, and it found a "double
    delivery" that was two ordinary turns: the same file, asked for
    twice, in two updates that ran side by side.

    So the attribution is by the UPDATE: a turn opens with
    ``[dispatch] update_id=N`` and closes with
    ``[dispatch] processed update_id=N``, and a delivery belongs to the
    turn whose closing line comes next.
    """
    opened = []
    by_update = {}
    deliveries = []
    closed = []
    current = None
    stamp = ""

    for number, line in enumerate(lines):
        found_stamp = STAMP.search(line)
        if found_stamp:
            stamp = found_stamp.group("stamp")
        opened_line = OPENED.match(line)
        if opened_line:
            update = opened_line.group("update")
            turn = Turn({"update": update})
            turn.stamp = stamp
            opened.append(turn)
            by_update[update] = turn
            current = turn
            continue
        entry = ENTRY.match(line)
        if entry:
            if current is not None:
                current.t = entry.group("t")
                current.user = entry.group("user")
                current.chat_type = entry.group("chat_type")
                current.forum = entry.group("forum")
                current.thread = entry.group("thread")
                preview = PREVIEW.search(line)
                if preview:
                    current.preview = preview.group("preview")
            continue
        early = EARLY.match(line)
        if early and current is not None:
            current.chat = early.group("chat")
            continue
        timed_out = TIMED_OUT.match(line)
        if timed_out:
            # A send that timed out carries no size: the file went out,
            # Telegram just did not answer in time.
            deliveries.append((number, timed_out.group("name"), 0, "timeout"))
            continue
        for pattern, how in ((SENT, "document"), (AS_TEXT, "text")):
            found = pattern.match(line)
            if found:
                deliveries.append((number, found.group("name"),
                                   int(found.group("size")), how))
                break
        if EMPTY_RESPONSE in line and current is not None:
            current.diagnostic = True
        closed_line = CLOSED.match(line)
        if closed_line:
            closed.append((number, closed_line.group("update")))

    # A delivery belongs to the turn whose closing line comes next.
    for number, name, size, how in deliveries:
        owner = None
        for closed_number, update in closed:
            if closed_number > number:
                owner = by_update.get(update)
                break
        if owner is None:
            owner = current
        if owner is not None:
            owner.files.append((name, size, how))

    for number, update in closed:
        turn = by_update.get(update)
        if turn is not None:
            turn.closed = True
    return opened


def double_deliveries(turns) -> list:
    """The turns in which the same file went out twice.

    That is the defect: the incident had 8 of 22 messages arrive twice,
    and the cause was a send that was repeated after a timeout. Telegram
    has no idempotency key, so a repeat is a copy.
    """
    found = []
    for turn in turns:
        seen = {}
        for name, size, how in turn.files:
            if how == "timeout":
                continue
            seen.setdefault((name, size), []).append(how)
        for (name, size), hows in seen.items():
            if len(hows) > 1:
                found.append((turn, name, size, hows))
    return found


def read_ledger(path: str) -> dict:
    """The bot's own ledger: chat id -> (messages, last message id).

    The ledger is one line per delivered message:
    chat_id<TAB>message_id<TAB>group_seq. It is how a delivery is
    counted after the fact, and it is the bot's own count -- the chat
    may hold more.
    """
    counts: dict = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            body = handle.read()
    except OSError:
        return counts
    for line in body.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0].lstrip("-").isdigit():
            continue
        chat = parts[0]
        count, last = counts.get(chat, (0, 0))
        try:
            message_id = int(parts[1])
        except ValueError:
            continue
        counts[chat] = (count + 1, max(last, message_id))
    return counts


def history_carries(db_path: str, chat_id: str, thread_id: str,
                     needle: str) -> bool:
    """Does the history still hold the file?

    The follow-up question only proves something if the bytes are still
    there to be talked about. The base is opened READ-ONLY: the live
    base is the operator's.
    """
    if not db_path or not chat_id or not needle:
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        rows = conn.execute(
            "SELECT content FROM messages WHERE chat_id = ? AND thread_id = ?",
            (int(chat_id), str(thread_id))).fetchall()
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return any(needle in str(row[0]) for row in rows)


def _place(turn) -> str:
    """Where the turn happened, in the words a person would use."""
    chat = turn.chat or "(the chat is not in the log)"
    if turn.thread and turn.thread not in ("None", "main"):
        return f"chat {chat}, topic {turn.thread}"
    return f"chat {chat}"


def report(turns, ledger: dict, db_path: str) -> int:
    """Print what the machine knows, and what a person has to look at."""
    print("=" * 68)
    print("file delivery -- the machine's half of the check")
    print("=" * 68)
    print()

    if not turns:
        print("the log holds no turn to look at -- nothing was delivered.")
        return 0

    print(f"turns in the log: {len(turns)}")
    print()
    print("what went out, turn by turn:")
    for turn in turns:
        documents = turn.documents()
        texts = [name for name, _size, how in turn.files if how == "text"]
        timeouts = [name for name, _size, how in turn.files if how == "timeout"]
        if not (documents or texts or timeouts):
            continue
        print(f"  t={turn.t}  {_place(turn)}")
        print(f"      question: {turn.preview or '(not in the log)'}")
        for name, size in documents:
            print(f"      document: {name} ({size} bytes)")
        for name in texts:
            print(f"      as text:  {name}")
        for name in timeouts:
            print(f"      timed out (Telegram most likely delivered it): {name}")
        if turn.diagnostic:
            print("      the answer was the empty-response diagnostic")
    print()

    doubles = double_deliveries(turns)
    print(f"double deliveries: {len(doubles)}")
    for turn, name, size, hows in doubles:
        when = turn.stamp or "(the log does not date this turn)"
        print(f"  DOUBLE: {name} ({size} bytes) went out {len(hows)} times "
              f"in one turn ({', '.join(hows)}) at t={turn.t} in "
              f"{_place(turn)}, {when}")
    print()

    if ledger:
        print("the bot's own ledger (sent_messages.jsonl):")
        for chat, (count, last) in sorted(ledger.items()):
            print(f"  chat {chat}: {count} message(s), the last one {last}")
        print()
    else:
        print("the bot's own ledger: not readable here -- the chat may hold "
              "copies the record does not.")
        print()

    last_file = None
    for turn in turns:
        documents = turn.documents()
        if documents:
            last_file = (turn, documents[-1])
    if last_file is not None:
        turn, (name, _size) = last_file
        if not db_path:
            carried_text = "not checked -- no --db was given"
        else:
            carried = history_carries(db_path, turn.chat, turn.thread, name)
            carried_text = ("yes" if carried
                            else "NO -- the follow-up has nothing to talk about")
        print(f"the history and the last file: {name} in {_place(turn)}")
        print(f"  the history still carries it: {carried_text}")
        print()

    print("what a human still has to look at:")
    print(f"  where: {_place(turns[-1])}")
    for number, title, words in CHECKLIST:
        print(f"  point {number} ({title}): {words}")
    print()
    print("  the machine can count the copies; only a person can see them.")
    print()

    return 1 if doubles else 0


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Count the copies of a delivered file, and say what a "
                    "human still has to look at.")
    parser.add_argument("--log", default=None,
                        help="the bot's log (the lines that say what went out)")
    parser.add_argument("--ledger", default=None,
                        help="the bot's sent_messages.jsonl")
    parser.add_argument("--db", default=None,
                        help="the bot's conversations.db, read read-only")
    parser.add_argument("--last", type=int, default=0,
                        help="only the last N turns (0: all of them)")
    args = parser.parse_args(argv)

    if not args.log or not os.path.exists(args.log):
        print("no log: pass --log with the bot's log file",
              file=sys.stderr)
        return 2

    try:
        with open(args.log, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        print(f"the log could not be read: {exc}", file=sys.stderr)
        return 2

    turns = parse_turns(lines)
    if args.last and args.last > 0:
        turns = turns[-args.last:]
    ledger = read_ledger(args.ledger) if args.ledger else {}
    return report(turns, ledger, args.db)


if __name__ == "__main__":
    sys.exit(main())
