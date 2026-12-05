"""The answer must survive the deletion of the message it answers.

The delete tool can remove the very message the bot is about to reply to:
"delete the message I just wrote" is a normal request, and the bot
answers it in the same turn. Telegram then refuses the reply, because the
quoted message is not there any more:

    telegram.error.BadRequest: Message to be replied not found

On 2026-10-26 that refusal was raised out of the send helper, the
handler caught it and tried to send a failure notice the same way, and
the chat got a wall of the same traceback instead of an answer. The
operator saw a deleted message and no reply.

Telegram has the answer for this case: `allow_sending_without_reply` --
send the message even if the quoted one is not found. The quote is lost,
the answer is not.

**And the fallback itself was broken, until 2026-12-06.** The first
version set `allow_sending_without_reply` and called `reply_text` again.
`reply_text` ALWAYS builds `reply_parameters` -- that is how a reply says
what it replies to -- and PTB refuses the two together:

    ValueError: `allow_sending_without_reply` and `reply_parameters`
    are mutually exclusive.

So the fallback raised a ValueError, the handler caught it, sent a
failure notice the same way, got the same ValueError, and **the answer
was lost** -- in the one case the fallback exists for. Measured on the
production host, 2026-12-06.

The fakes below say the same thing PTB says: `reply_text` refuses the
flag, because a fake that agrees with the broken code proves nothing.
"""
import asyncio

import pytest
from telegram.error import BadRequest

from handlers import _reply


class _FakeMessage:
    """A message whose reply_text fails the way Telegram fails."""

    def __init__(self, *, fail_first=True, error=None):
        self.message_id = 3313
        self.message_thread_id = 25
        self.calls = []
        self.fail_first = fail_first
        self.error = error

    async def reply_text(self, text, **kwargs):
        self.calls.append((text, dict(kwargs)))
        # PTB builds reply_parameters for every reply and refuses it
        # next to allow_sending_without_reply. The fake says so too.
        if kwargs.get("allow_sending_without_reply"):
            raise ValueError("allow_sending_without_reply and "
                             "reply_parameters are mutually exclusive.")
        if self.fail_first and len(self.calls) == 1:
            raise BadRequest(self.error or "Message to be replied not found")
        return "sent:" + text


class _FakeBot:
    """The bot itself: the way an answer without a quote goes out."""

    def __init__(self):
        self.calls = []

    async def send_message(self, chat_id, text, **kwargs):
        self.calls.append((chat_id, text, dict(kwargs)))
        return "sent:" + text


class _FakeChat:
    id = -1004461679108
    type = "supergroup"
    is_forum = True


class _FakeUpdate:
    """An update that carries the bot, the way the dispatch builds it."""

    def __init__(self, message, bot):
        self.message = message
        self.effective_chat = _FakeChat()
        self._bot = bot

    def get_bot(self):
        return self._bot


def _update(message):
    return _FakeUpdate(message, _FakeBot())


@pytest.mark.asyncio
async def test_the_answer_is_sent_without_the_quote_when_the_message_is_gone():
    msg = _FakeMessage()
    update = _update(msg)
    result = await _reply(update, "deleted, as asked")
    assert result == "sent:deleted, as asked"
    # The quote is dropped by NOT quoting: the answer goes out as a
    # plain message, because reply_text cannot do it (see the module
    # docstring).
    assert len(msg.calls) == 1, (
        "the answer was sent through reply_text a second time -- that is "
        "the path PTB refuses, and the answer is lost with it")
    assert len(update.get_bot().calls) == 1
    chat_id, text, kwargs = update.get_bot().calls[0]
    assert chat_id == _FakeChat.id
    assert text == "deleted, as asked"
    assert kwargs.get("allow_sending_without_reply") is True


@pytest.mark.asyncio
async def test_the_answer_never_carries_a_reply_and_the_flag_together():
    """The two are mutually exclusive in PTB, and the ValueError loses
    the answer."""
    msg = _FakeMessage()
    update = _update(msg)
    await _reply(update, "hello")
    assert update.get_bot().calls, (
        "the answer never went out at all -- this check must not pass "
        "because nothing happened")
    for _chat_id, _text, kwargs in update.get_bot().calls:
        assert "reply_parameters" not in kwargs, (
            "the answer carries reply_parameters and the flag at once: "
            "PTB refuses that pair, and the answer is lost with it")


@pytest.mark.asyncio
async def test_the_topic_is_kept_when_the_quote_is_dropped():
    """Without the thread id the answer would land in the General topic
    instead of the one the user is in."""
    msg = _FakeMessage()
    update = _update(msg)
    await _reply(update, "hello")
    assert update.get_bot().calls[0][2].get("message_thread_id") == 25


@pytest.mark.asyncio
async def test_another_bad_request_is_not_swallowed():
    """Only the missing-quote refusal gets the fallback. A message that
    is too long, or a chat the bot may not write to, must still be
    raised, or the bot would answer with something the user cannot see."""
    msg = _FakeMessage(error="Message text is empty")
    with pytest.raises(BadRequest):
        await _reply(_update(msg), "hello")
    assert len(msg.calls) == 1


@pytest.mark.asyncio
async def test_a_normal_reply_is_not_retried():
    """The fallback must not turn every reply into two sends."""
    msg = _FakeMessage(fail_first=False)
    result = await _reply(_update(msg), "hello")
    assert result == "sent:hello"
    assert len(msg.calls) == 1
    assert "allow_sending_without_reply" not in msg.calls[0][1]
