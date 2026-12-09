"""A message Telegram refuses must not cost the user the answer.

Production, 2026-12-04. The operator's chat showed:

    Something broke on the bot's side. Try again -- if it keeps
    happening, tell the admin: the details are in the logs.

The bot's log said why:

    [ERR text] BadRequest: Can't parse entities: unclosed start tag
               at byte offset 5615
    [handle_text] rolled back persisted turn for -1004461679108/19
                  (aborted)

So Telegram refused a message whose HTML did not parse, the handler
rolled the turn back, and the chat got the failure notice instead of
the answer. The bot was alive the whole time: Up 14 h, restarts 0,
healthz 200. It was one message -- one code block -- that could not be
parsed, and it took the answer with it.

**A formatting bug must cost the formatting, not the answer.** The text
behind the markup is always a valid message: Telegram's HTML parser has
nothing to complain about when there is no markup at all. So the send
path has two layers:

  * the renderer does not produce the broken markup in the first place
    (`telegram_format.render_html` measures the ESCAPED body, because
    escaping a body full of `&` and `<` grows it by up to five times --
    see `tests/test_telegram_code_formatting.py`);
  * and if a message is refused anyway, the same chunk goes out as
    plain text (`handlers._send_chunk`).

The second layer is the one this file is about. It is the one that holds
when the first layer is wrong in a way nobody thought of: the renderer
has to be right for the answer to arrive *formatted*, and it only has to
be right for the answer to arrive at all.

What is pinned here:

  * a refusal that says the entities cannot be parsed is caught, and the
    chunk is re-sent as plain text;
  * the plain text carries no parse mode -- otherwise it fails the same
    way, one second later;
  * the text the user asked for is in it -- the fallback loses the
    markup, not the answer;
  * a refusal that is NOT a parse error is not swallowed: "Message to
    be replied not found" has its own handling, and a real failure still
    reaches the handler's own error path.
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram.error import BadRequest

os.environ.setdefault("BOT_TOKEN", "123456:offline-replay")
os.environ.setdefault("ALLOWED_USER_IDS", "111,222")
if not os.environ.get("CONVERSATIONS_DB"):
    _DB_DIR = tempfile.mkdtemp(prefix="telegram-fallback-")
    os.environ["CONVERSATIONS_DB"] = os.path.join(_DB_DIR, "conversations.db")

BOT = Path(__file__).resolve().parent.parent / "telegram-bot"
if str(BOT) not in sys.path:
    sys.path.insert(0, str(BOT))

import chat_utils  # noqa: E402
import handlers  # noqa: E402
import telegram_format  # noqa: E402

#: The error Telegram sent on 2026-12-04, verbatim: the answer was a
#: code block whose escaped body outgrew the message, the splitter cut
#: it inside the `<pre>`, and the half-open tag is what Telegram saw.
REFUSAL = "Can't parse entities: unclosed start tag at byte offset 5615"

#: A refusal that is not about parsing. It has to keep travelling: the
#: handler's own error path is where a real failure belongs.
OTHER_REFUSAL = "Message to be replied not found"


class _FakeChat:
    def __init__(self, chat_id):
        self.id = chat_id
        self.type = "private"
        self.is_forum = False
        self.actions = []

    async def send_action(self, action=None, **kwargs):
        self.actions.append(action)


class _FakeBot:
    """The bot, for the path that answers without a quote.

    The fallback for a missing quote sends a plain message through the
    bot, not through the message it cannot reply to. The refusal has to
    be able to come back from there too: a message Telegram refuses to
    parse is refused either way.
    """

    def __init__(self, error=REFUSAL):
        self.error = error
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append({"text": text, "kwargs": kwargs})
        if kwargs.get("parse_mode") == "HTML":
            raise BadRequest(self.error)
        return SimpleNamespace(message_id=2000 + len(self.sent))


class _RefusingMessage:
    """A message whose HTML sends Telegram refuses.

    The refusal is the point: the fake is what Telegram's answer to a
    message it cannot parse looks like from inside the bot.
    """

    def __init__(self, chat, error=REFUSAL):
        self.chat = chat
        self.message_id = 100
        self.message_thread_id = None
        self.error = error
        self.sent = []

    async def reply_text(self, text, **kwargs):
        self.sent.append({"text": text, "kwargs": kwargs})
        if kwargs.get("parse_mode") == "HTML":
            raise BadRequest(self.error)
        return SimpleNamespace(message_id=1000 + len(self.sent))


@pytest.fixture(autouse=True)
def _clean_rate_limiter():
    """The send path counts sends per chat per minute. A test that
    leaves the window full makes the next one wait for the clock."""
    chat_utils._send_window.clear()
    yield
    chat_utils._send_window.clear()


def _update(chat_id=4242, error=REFUSAL):
    chat = _FakeChat(chat_id)
    message = _RefusingMessage(chat, error)
    bot = _FakeBot(error)
    update = SimpleNamespace(message=message, effective_chat=chat,
                              effective_user=SimpleNamespace(id=42))
    # The bot travels with the update, the way the dispatch builds it
    # (dispatch.py hands Update.de_json the bot, so update.get_bot()
    # works).
    update.get_bot = lambda: bot
    return update, message


# --- the fallback -------------------------------------------------------

async def test_a_refused_html_message_goes_out_as_plain_text():
    """The production failure: Telegram refuses the HTML, and the chunk
    is sent again as plain text instead of being lost."""
    update, message = _update()
    await handlers._send_answer_text(update, "```sql\nSELECT a & b\n```")

    assert len(message.sent) == 2, (
        f"the chunk was sent {len(message.sent)} time(s); the refusal was "
        "not caught, so the answer went nowhere")
    assert message.sent[0]["kwargs"].get("parse_mode") == "HTML"
    assert message.sent[1]["kwargs"].get("parse_mode") is None, (
        "the plain retry still carries a parse mode -- it fails the same "
        "way, one second later")


async def test_the_plain_fallback_keeps_the_text_the_user_asked_for():
    """The fallback loses the formatting, not the answer."""
    update, message = _update()
    await handlers._send_answer_text(update, "```sql\nSELECT a & b\n```")

    said = message.sent[1]["text"]
    assert "SELECT a & b" in said, (
        f"the answer is not in the plain retry: {said!r}")
    assert "&amp;" not in said, (
        "the plain retry still carries the escaped entities -- the user "
        "reads the escape, not the code")


async def test_the_plain_fallback_does_not_show_the_markup():
    """The tags are the bot's, not the model's. The user must not read
    the tag as if the bot had written it."""
    update, message = _update()
    await handlers._send_answer_text(update, "```sql\nSELECT a & b\n```")

    said = message.sent[1]["text"]
    for tag in ("<pre>", "</pre>", "<code>", "</code>", "<b>", "</b>"):
        assert tag not in said, f"the plain retry carries {tag}"


async def test_a_refusal_that_is_not_a_parse_error_is_not_swallowed():
    """Not every refusal is a formatting bug. "Message to be replied not
    found" has its own handling in `_reply`, and a failure that is not
    ours has to keep travelling."""
    update, message = _update(chat_id=4243, error=OTHER_REFUSAL)
    with pytest.raises(BadRequest):
        await handlers._send_answer_text(update, "```sql\nSELECT 1\n```")


async def test_the_answer_is_remembered_after_the_fallback():
    """The fallback message is the answer as far as the record is
    concerned: the delete tool has to be able to take it back."""
    update, message = _update(chat_id=4244)
    await handlers._send_answer_text(update, "```sql\nSELECT 1\n```")

    from llm_delete import recent_ids
    assert recent_ids(update.effective_chat.id), (
        "the message the user got is not in the record -- the delete "
        "tool cannot take it back")


# --- the plain-text conversion ------------------------------------------

def test_html_to_plain_drops_the_tags_and_resolves_the_entities():
    plain = telegram_format.html_to_plain(
        "<pre>SELECT a &amp; b FROM t WHERE c &lt; 3</pre>")
    assert plain == "SELECT a & b FROM t WHERE c < 3"


def test_html_to_plain_drops_every_tag_the_renderer_produces():
    plain = telegram_format.html_to_plain(
        "<b>bold</b><code>code</code><pre>block</pre>")
    assert plain == "boldcodeblock"
    for tag in ("<b>", "</b>", "<code>", "</code>", "<pre>", "</pre>"):
        assert tag not in plain


def test_html_to_plain_of_nothing_is_nothing():
    assert telegram_format.html_to_plain("") == ""
    assert telegram_format.html_to_plain(None) == ""


def test_the_plain_text_may_contain_angle_brackets():
    """The fallback drops the parse mode for a reason.

    The text behind the markup is the model's own: a SQL comparison
    (`c < 3`) is in it, and Telegram's parser would read that `<` as the
    start of a tag. So the plain retry carries no parse mode -- which is
    exactly why the angle brackets are allowed to stay.
    """
    html = telegram_format.render_html(
        "```sql\nSELECT 1 FROM t WHERE c < 3\n```")
    plain = telegram_format.html_to_plain(html)
    assert "<" in plain, "the case needs an angle bracket in the text"
    assert "<pre>" not in plain, "the tags are the bot's, not the text's"
