"""The sign of life while a tool runs.

The incident (production, 2026-12-04): the operator asked the bot to work
in a repository, and the chat went quiet for nine minutes. The engine was
idle the whole time -- not stuck, but waiting for the sandbox -- and the
side-car measured that tool call itself: duration_ms=556038, exit=0. Nine
minutes and sixteen seconds of honest work, and the only thing the user
could see was a reasoning bubble that had stopped growing the moment the
tool started. There was no way to tell "working" from "hung" except to
wait.

These tripwires pin the pulse that fixes it: the bubble carries the tool's
name and the elapsed time while the tool runs, the tool's result comes back
exactly as it was, and the pulse stops the moment the tool returns.
"""
import asyncio
import sys
from pathlib import Path

BOT_DIR = Path(__file__).resolve().parent.parent / "telegram-bot"
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

import llm_iteration  # noqa: E402
from llm_iteration import ToolLoop  # noqa: E402
from llm_thinking import (MAX_PAYLOAD, ThinkingThrottle,  # noqa: E402
                          format_elapsed, pulse_line, push_thinking)


class _Msg:
    """Stands in for a Telegram Message."""

    def __init__(self):
        self.edits = []

    async def edit_text(self, text, reply_markup=None):
        self.edits.append((text, reply_markup))


def _loop(**over):
    """A ToolLoop with only the fields the pulse touches."""
    kwargs = dict(
        msgs=[], max_tokens=100, req_tools={}, bot=None, chat_id=1,
        current_message_id=2, chat_type="private", shutdown_event=None,
        abort_event=None, thinking_msg=None, silent=False, use_stream=True,
        throttle=ThinkingThrottle(), guard=None, loop_start=0.0,
        custom_tools={})
    kwargs.update(over)
    return ToolLoop(**kwargs)


async def test_the_bubble_carries_the_pulse_while_the_tool_runs(monkeypatch):
    """The chat says what is running, and for how long."""
    msg = _Msg()
    loop = _loop(thinking_msg=msg)
    loop.accumulated_reasoning = "the model was thinking about it"

    async def slow_tool(fn_name, args, deps):
        await asyncio.sleep(0.25)
        return "the result"

    monkeypatch.setattr(llm_iteration, "execute_tool", slow_tool)
    result = await loop._await_tool("bash_command", {}, None,
                                    pulse_interval=0.05)

    assert result == "the result", "the pulse changed the tool's result"
    assert msg.edits, "the bubble was never touched while the tool ran"
    last = msg.edits[-1][0]
    assert "bash_command" in last, f"the pulse does not name the tool: {last!r}"
    assert "is running" in last, f"the pulse does not say it is running: {last!r}"


async def test_the_pulse_keeps_the_reasoning_on_the_bubble(monkeypatch):
    """The pulse is ADDED to the bubble; it does not replace it."""
    msg = _Msg()
    loop = _loop(thinking_msg=msg)
    loop.accumulated_reasoning = "the model was thinking about it"

    async def slow_tool(fn_name, args, deps):
        await asyncio.sleep(0.2)
        return "the result"

    monkeypatch.setattr(llm_iteration, "execute_tool", slow_tool)
    await loop._await_tool("bash_command", {}, None, pulse_interval=0.05)

    last = msg.edits[-1][0]
    assert "the model was thinking about it" in last, (
        f"the pulse replaced the reasoning instead of joining it: {last!r}")


async def test_the_pulse_stops_when_the_tool_returns(monkeypatch):
    """A bubble that keeps ticking after the work is done is a lie."""
    msg = _Msg()
    loop = _loop(thinking_msg=msg)

    async def quick_tool(fn_name, args, deps):
        await asyncio.sleep(0.12)
        return "the result"

    monkeypatch.setattr(llm_iteration, "execute_tool", quick_tool)
    await loop._await_tool("bash_command", {}, None, pulse_interval=0.05)
    edits_after_return = len(msg.edits)
    assert edits_after_return > 0, "the tool was long enough to pulse"

    # The throttle is the reason an orphan pulse can be invisible. The
    # bubble takes one edit every five seconds, so a tick that lands
    # inside that window changes nothing on screen -- and a test that
    # cannot see the tick cannot fail on it. Resetting the throttle is
    # what production already does: PULSE_INTERVAL_SEC is 25 and
    # THROTTLE_SEC is 5, so in the real turn every pulse lands.
    loop.throttle.last_push = 0.0
    await asyncio.sleep(0.2)
    assert len(msg.edits) == edits_after_return, (
        "the bubble kept ticking after the tool returned")


async def test_a_failing_tool_still_raises_and_stops_the_pulse(monkeypatch):
    """The pulse must not swallow the tool's failure."""
    msg = _Msg()
    loop = _loop(thinking_msg=msg)

    async def broken_tool(fn_name, args, deps):
        await asyncio.sleep(0.12)
        raise RuntimeError("the tool broke")

    monkeypatch.setattr(llm_iteration, "execute_tool", broken_tool)
    try:
        await loop._await_tool("bash_command", {}, None, pulse_interval=0.05)
    except RuntimeError as e:
        assert "the tool broke" in str(e)
    else:
        raise AssertionError("the tool's failure was swallowed")
    edits_after_failure = len(msg.edits)
    # Same reason as in the test above: the throttle would hide a tick
    # that lands inside its five-second window.
    loop.throttle.last_push = 0.0
    await asyncio.sleep(0.2)
    assert len(msg.edits) == edits_after_failure, (
        "the bubble kept ticking after the tool failed")


async def test_no_pulse_without_a_bubble(monkeypatch):
    """A turn with no bubble has nothing to pulse."""
    loop = _loop(thinking_msg=None)

    async def quick_tool(fn_name, args, deps):
        await asyncio.sleep(0.1)
        return "the result"

    monkeypatch.setattr(llm_iteration, "execute_tool", quick_tool)
    result = await loop._await_tool("bash_command", {}, None,
                                    pulse_interval=0.05)
    assert result == "the result"


async def test_no_pulse_when_the_turn_is_silent(monkeypatch):
    """A message addressed to another human gets no status line."""
    msg = _Msg()
    loop = _loop(thinking_msg=msg, silent=True)

    async def slow_tool(fn_name, args, deps):
        await asyncio.sleep(0.2)
        return "the result"

    monkeypatch.setattr(llm_iteration, "execute_tool", slow_tool)
    await loop._await_tool("bash_command", {}, None, pulse_interval=0.05)
    assert not msg.edits, f"a silent turn edited the bubble: {msg.edits!r}"


def test_the_elapsed_time_is_read_in_people_units():
    """Seconds under a minute, minutes under an hour, hours after that."""
    assert format_elapsed(5) == "5s"
    assert format_elapsed(65) == "1m 05s"
    assert format_elapsed(3725) == "1h 02m"
    assert format_elapsed(-1) == "0s"


def test_the_pulse_line_names_the_tool_and_the_time():
    line = pulse_line("bash_command", 65)
    assert "bash_command" in line
    assert "1m 05s" in line


async def test_the_status_counts_against_the_payload_budget():
    """A status that pushes the bubble past Telegram's limit takes the
    edit down with it -- and the bubble goes dark exactly when it
    matters."""
    msg = _Msg()
    await push_thinking("x" * 6000, thinking_msg=msg, silent=False,
                        throttle=ThinkingThrottle(), force=True,
                        status="⏳ bash_command is running (3m 00s)")
    text = msg.edits[-1][0]
    assert len(text) <= 4096, (
        f"the bubble is {len(text)} characters -- Telegram's limit is 4096")
    assert "is running" in text, (
        "the status was trimmed away: the bubble would go dark exactly "
        "when the operator needs to see it")
    assert len(text) <= MAX_PAYLOAD + 300
