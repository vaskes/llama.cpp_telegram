"""The reasoning stream the user sees while the model thinks.

TECH-DEBT #3, Block C4. This was a nested `async def` inside call_llama,
closing over four things, which made it the only uncovered function on
the streaming path that fires on every turn. Not reachable from a test
without running all 1041 lines of the function around it.

Moving it out also removed the reason a test had to duplicate it.

Six branches, all of them load-bearing:

  * silent       -- T65.1. A message addressed to another human in a
                    group. The model still reasons (that is the point),
                    but "💭 thinking…" for a question nobody asked is noise.
  * no message   -- thinking_msg is None; there is nothing to edit.
  * empty text   -- no reasoning to show yet. A status line alone
                    is enough to show: that is the pulse, and the pulse
                    exists for the turn whose reasoning has not started.
  * flood        -- Telegram refused an edit within the last 30s. Lay
                    off entirely; retrying makes it worse.
  * rate limit   -- a normal delta within 5s of the last push. Skipped
                    without being recorded as a flood.
  * force        -- the final flush and the tool-dispatch path pass
                    force=True to bypass both timers. Without it the
                    last thing the user sees is not the last thing the
                    model thought.

The flood backoff and the rate limit are different on purpose. A flood is
a 30s blackout that only `force` overrides; the 5s limit is ordinary
politeness. Conflating them makes the bot silent for half a minute after
one rejected edit.

The pulse is the seventh thing this module owns, and it came from a
measured incident (2026-12-04): a tool call that ran for nine minutes and
sixteen seconds left the chat looking frozen, because the bubble only grew
while the model was generating. The engine was idle -- the bot was waiting
for the sandbox -- and the user had no way to tell that from a hang. So the
bubble now carries the tool's name and the elapsed time while a tool runs.
"""
import asyncio
import time

from llm_markup import _stop_button_markup
from logconf import get_logger

log = get_logger(__name__)

# Tuned against Telegram's own limits. 5s is the rate limit for edits to
# the same message; 30s is the flood backoff we impose on ourselves.
THROTTLE_SEC = 5.0
FLOOD_BACKOFF_SEC = 30.0
# Telegram's body limit is 4096; leave room for the prefix and marker.
MAX_PAYLOAD = 3800
PREFIX = "💭 thinking…\n"


class ThinkingThrottle:
    """The two clocks push_thinking needs, owned explicitly.

    A class rather than two floats passed by value because both are
    updated inside push_thinking and read by the caller between calls.
    The alternative -- returning them and reassigning at every call site
    -- is how a throttle silently stops throttling.

    Per turn, not per process: call_llama builds one per call, so a
    conversation cannot inherit the previous turn's flood blackout.
    """

    __slots__ = ("last_push", "last_flood")

    def __init__(self, last_push: float = 0.0, last_flood: float = 0.0):
        self.last_push = last_push
        self.last_flood = last_flood

    def in_flood_backoff(self, now: float) -> bool:
        return now - self.last_flood < FLOOD_BACKOFF_SEC

    def throttled(self, now: float) -> bool:
        return now - self.last_push < THROTTLE_SEC


async def close_thinking(thinking_msg) -> None:
    """Take the reasoning bubble down.

    The bubble is the user's window into the model's thinking, and it
    has to be gone before the answer's files go out: a document that
    lands under a live "thinking..." message reads as part of the
    thought (the operator's rule of 2026-10-28).

    A bubble that is already gone, or that Telegram refuses to delete,
    is not an error: the answer still has to go out.
    """
    if thinking_msg is None:
        return
    try:
        await thinking_msg.delete()
    except Exception as e:
        log.info(f"[thinking delete] {type(e).__name__}: {e}")


async def push_thinking(reasoning_text: str, *, thinking_msg, silent: bool,
                        throttle: ThinkingThrottle,
                        force: bool = False, status: str = "") -> bool:
    """Show the tail of the model's reasoning. Returns True if edited.

    `force` bypasses both timers and is used for the final flush, where
    showing a stale "thinking" message is worse than one extra edit.

    No-op when silent, when there is no message, or when there is no
    text and no status. None of those are errors: a vision turn has no
    reasoning_msg at all and a content-only turn has no reasoning.
    """
    if silent:
        if reasoning_text:
            log.info(f"[LLAMA] silent reasoning ({len(reasoning_text)} chars, "
                     f"not shown to GUI)")
        return False

    if thinking_msg is None:
        return False
    if not reasoning_text and not status:
        return False

    now = time.monotonic()
    if not force:
        if throttle.in_flood_backoff(now):
            return False
        if throttle.throttled(now):
            return False
    throttle.last_push = now

    body = reasoning_text
    if status:
        # The status goes on the END of the body, and the body is
        # trimmed from the FRONT below -- so the status survives the
        # trim, and the length budget counts it. A status that pushed
        # the message past Telegram's limit would take the edit down
        # with it, and the bubble would go dark exactly when it matters.
        body = f"{body}\n\n{status}" if body else status
    truncated_marker = ""
    if len(body) > MAX_PAYLOAD:
        # The tail, not the head: the user wants to see what the model is
        # thinking NOW. Reasoning from earlier iterations is preserved in
        # the final answer.
        body = body[-MAX_PAYLOAD:]
        truncated_marker = "\n[…earlier reasoning omitted…]\n"

    try:

        # editMessageText drops the inline keyboard unless reply_markup
        # is passed again. The ⏹ Stop button has to survive every edit.
        await thinking_msg.edit_text(
            f"{PREFIX}{truncated_marker}{body}",
            reply_markup=_stop_button_markup(),
        )
        return True
    except Exception as e:
        err = str(e).lower()
        if "not modified" in err:
            return False          # the message is already up to date
        if "flood" in err or "too many requests" in err:
            throttle.last_flood = now
            log.info("[thinking edit] flood; backing off edits for 30s")
            return False
        log.info(f"[thinking edit err] {type(e).__name__}: {e}")
        return False


#: How often the pulse refreshes the bubble while a tool runs. Slow on
#: purpose: the thinking throttle allows one edit every five seconds and
#: backs off for thirty on a flood, and the bubble also carries the
#: model's reasoning. A fast pulse would spend the budget on the pulse.
PULSE_INTERVAL_SEC = 25.0


def format_elapsed(seconds: float) -> str:
    """The elapsed time, in the units a person reads at a glance."""
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes, secs = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def pulse_line(tool_name: str, elapsed: float) -> str:
    """The line the bubble carries while the tool runs.

    The tool's NAME and how long it has been running. Not the command:
    the bubble is a status line, and the command's text goes to the chat
    with the console output it produced, which is where it has always
    gone.
    """
    return f"⏳ {tool_name} is running ({format_elapsed(elapsed)})"


async def pulse_while_waiting(*, body, thinking_msg, throttle, silent,
                               tool_name, started_at,
                               interval: float = PULSE_INTERVAL_SEC,
                               sleep=asyncio.sleep, clock=time.monotonic):
    """Keep the bubble alive until the caller cancels this task.

    The incident (production, 2026-12-04): the operator asked the bot to
    work in a repository and the chat went quiet for nine minutes. The
    engine was idle the whole time -- not stuck, but waiting for the
    sandbox. The side-car measured the tool call: duration_ms=556038,
    exit=0. Nine minutes and sixteen seconds of honest work, and the only
    thing the user could see was a reasoning bubble that stopped growing
    the moment the tool started.

    A quiet chat during a long tool is not cosmetic. The user cannot
    tell "working" from "hung", and the only way to find out is to wait
    -- or to press Stop, which does not interrupt a running command
    either. So the bubble carries a pulse: the tool's name and the time
    it has been running, refreshed on a slow clock.

    `body` is the reasoning to keep on screen. It does not change while
    a tool runs -- nothing is being generated -- so it is a snapshot.
    """
    while True:
        await sleep(interval)
        line = pulse_line(tool_name, clock() - started_at)
        # The chat gets the line; the log gets it too. The operator's
        # question was "what is it doing", and the log is where the
        # answer is readable without asking the chat.
        log.info(f"[pulse] {line}")
        await push_thinking(body, thinking_msg=thinking_msg, silent=silent,
                            throttle=throttle, status=line)
