"""The smoke test's own logic, without a bot.

`scripts/smoke_test.py` is the operator's replacement for the manual
checklist: it asks a real bot over the real Telegram API whether the
bot is alive and whether it answered. That is the whole point of it,
and it is also why it cannot be tested by asking a real bot -- the
production host is not always there, and a test that needs one is a
test that only runs on the operator's machine.

So the script is tested from the other side: the Telegram API is
replaced by a fake `urlopen`, and the checks the script makes are
checked here. What is being tested is the *script*, not the bot.

The rules the script itself has to obey, and what each one is worth:

  * a token that does not work is a FAIL, and nothing else is checked;
  * a webhook that points somewhere else is a FAIL -- the bot is
    answering, just not where the operator thinks;
  * a webhook with a last error is a FAIL, even if the URL is right;
  * `edited_message` still in the subscription is a WARN: the feature
    was removed on 2026-10-24, the bot ignores edits anyway, and the
    subscription survives a restart;
  * an answer that is the empty-response diagnostic is a FAIL, not an
    answer;
  * a database with an empty assistant turn is a FAIL;
  * a log with a fatal line is a FAIL.

And one rule the deploy asks the DEPLOYMENT about: the bot believes in
numbers about the side-car, the deployment states them in its own files,
and the two have to be the same thing. A knob the deployment does not
state is a visible SKIP -- never a quiet pass.
"""
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "smoke_test.py"
CONTRACT = ROOT / "telegram-bot" / "personal_tools" / "sandbox_contract.py"


def _load():
    """The script as a module, so its functions can be called."""
    spec = importlib.util.spec_from_file_location("smoke_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["smoke_test"] = module
    spec.loader.exec_module(module)
    return module


smoke = _load()


class _Response:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _api_returns(monkeypatch, results):
    """Every API call returns the next entry of `results`."""
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        payload = results.pop(0)
        if isinstance(payload, Exception):
            raise payload
        return _Response(payload)

    monkeypatch.setattr(smoke.urllib.request, "urlopen", fake_urlopen)
    return calls


def _ok(result):
    return {"ok": True, "result": result}


# --- the token -------------------------------------------------------------

def test_a_working_token_passes(monkeypatch, capsys):
    _api_returns(monkeypatch, [_ok({"id": 42, "username": "testbot"})])
    report = smoke.Report()
    assert smoke.check_token(report, "token") == 42
    assert report.rows[0][1] == smoke.PASS


def test_a_broken_token_fails(monkeypatch):
    _api_returns(monkeypatch, [{"ok": False, "description": "Unauthorized"}])
    report = smoke.Report()
    assert smoke.check_token(report, "token") is None
    assert report.rows[0][1] == smoke.FAIL
    assert "Unauthorized" in report.rows[0][2]


def test_a_network_error_fails(monkeypatch):
    _api_returns(monkeypatch, [OSError("connection refused")])
    report = smoke.Report()
    assert smoke.check_token(report, "token") is None
    assert report.rows[0][1] == smoke.FAIL


# --- the webhook -----------------------------------------------------------

def _webhook_report(monkeypatch, info, expect_url=None, probe=None):
    _api_returns(monkeypatch, [_ok(info)])
    report = smoke.Report()
    smoke.check_webhook(report, "token", expect_url, probe=probe)
    return {name: (status, detail) for name, status, detail in report.rows}


def test_a_webhook_that_points_somewhere_else_fails(monkeypatch):
    rows = _webhook_report(monkeypatch, {
        "url": "https://other.example/tg-webhook/",
        "last_error_message": "",
        "pending_update_count": 0,
        "allowed_updates": ["message"],
    }, expect_url="https://bot.example/tg-webhook/")
    assert rows["webhook"][0] == smoke.FAIL
    assert "bot.example" in rows["webhook"][1]


def test_a_webhook_error_fails_even_when_the_url_is_right(monkeypatch):
    """A recorded error, and the path is broken NOW: that is a failure."""
    rows = _webhook_report(monkeypatch, {
        "url": "https://bot.example/tg-webhook/",
        "last_error_message": "502 Bad Gateway",
        "last_error_date": 1793186356,
        "pending_update_count": 0,
        "allowed_updates": ["message"],
    }, expect_url="https://bot.example/tg-webhook/", probe=lambda url: 502)
    assert rows["webhook"][0] == smoke.PASS
    assert rows["webhook errors"][0] == smoke.FAIL


def test_a_recorded_error_is_history_when_the_webhook_answers(monkeypatch):
    """The record survives a restart; the path does not.

    `last_error_message` is the last RECORDED failure. A bot that
    refuses the probe (403) is alive, so an error from hours ago is
    history -- and reporting it as a live failure is how a smoke test
    stays red forever and hides the next real regression behind it.
    """
    rows = _webhook_report(monkeypatch, {
        "url": "https://bot.example/tg-webhook/",
        "last_error_message": "502 Bad Gateway",
        "last_error_date": 1793186356,
        "pending_update_count": 0,
        "allowed_updates": ["message"],
    }, expect_url="https://bot.example/tg-webhook/", probe=lambda url: 403)
    assert rows["webhook errors"][0] == smoke.WARN
    assert "history" in rows["webhook errors"][1]


def test_a_recorded_error_is_probed_at_the_registered_url(monkeypatch):
    """The probe asks the URL Telegram itself would call."""
    asked = []

    def probe(url):
        asked.append(url)
        return 403

    _webhook_report(monkeypatch, {
        "url": "https://bot.example/tg-webhook/",
        "last_error_message": "502 Bad Gateway",
        "last_error_date": 1793186356,
        "pending_update_count": 0,
        "allowed_updates": ["message"],
    }, probe=probe)
    assert asked == ["https://bot.example/tg-webhook/"]


def test_no_probe_when_nothing_was_recorded(monkeypatch):
    """No error on record means no question to ask the path."""
    asked = []

    def probe(url):
        asked.append(url)
        return 403

    rows = _webhook_report(monkeypatch, {
        "url": "https://bot.example/tg-webhook/",
        "last_error_message": "",
        "pending_update_count": 0,
        "allowed_updates": ["message"],
    }, probe=probe)
    assert rows["webhook errors"][0] == smoke.PASS
    assert asked == []


def test_a_recorded_error_without_a_webhook_is_a_warning(monkeypatch):
    """A polling bot has no webhook, so the error is not about one."""
    rows = _webhook_report(monkeypatch, {
        "url": "",
        "last_error_message": "502 Bad Gateway",
        "last_error_date": 1793186356,
        "pending_update_count": 0,
        "allowed_updates": ["message"],
    }, probe=lambda url: 403)
    assert rows["webhook errors"][0] == smoke.WARN


def test_the_probe_reads_a_refusal_as_alive(monkeypatch):
    """403 is an HTTPError in urllib -- the refusal IS the answer.

    Mocking the probe away would hide exactly this: a probe that treats
    the bot's refusal as "no answer" reports a live bot as dead.
    """
    def refuse(request, timeout=None):
        raise smoke.urllib.error.HTTPError(
            request.full_url, 403, "forbidden", {}, None)

    monkeypatch.setattr(smoke.urllib.request, "urlopen", refuse)
    assert smoke.probe_webhook("https://bot.example/tg-webhook/") == 403


def test_the_probe_reports_a_dead_path(monkeypatch):
    def refuse(request, timeout=None):
        raise smoke.urllib.error.HTTPError(
            request.full_url, 502, "Bad Gateway", {}, None)

    monkeypatch.setattr(smoke.urllib.request, "urlopen", refuse)
    assert smoke.probe_webhook("https://bot.example/tg-webhook/") == 502


def test_the_probe_reports_a_host_that_does_not_answer(monkeypatch):
    def refuse(request, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr(smoke.urllib.request, "urlopen", refuse)
    assert smoke.probe_webhook("https://bot.example/tg-webhook/") is None


def test_the_age_of_a_recorded_error_is_readable():
    assert "ago" in smoke.describe_age(1793186356)
    assert "unknown" in smoke.describe_age(0)


def test_a_pending_queue_is_a_warning_not_a_failure(monkeypatch):
    rows = _webhook_report(monkeypatch, {
        "url": "https://bot.example/tg-webhook/",
        "last_error_message": "",
        "pending_update_count": 7,
        "allowed_updates": ["message"],
    })
    assert rows["pending updates"][0] == smoke.WARN
    assert "7" in rows["pending updates"][1]


def test_a_stale_edited_message_subscription_is_a_warning(monkeypatch):
    """The feature is gone, the bot ignores edits anyway, and the
    subscription survives a restart -- so it is a warning, not a
    failure."""
    rows = _webhook_report(monkeypatch, {
        "url": "https://bot.example/tg-webhook/",
        "last_error_message": "",
        "pending_update_count": 0,
        "allowed_updates": ["message", "edited_message"],
    })
    assert rows["allowed_updates"][0] == smoke.WARN
    assert "edited_message" in rows["allowed_updates"][1]


def test_a_polling_bot_is_a_warning_not_a_failure(monkeypatch):
    rows = _webhook_report(monkeypatch, {
        "url": "",
        "last_error_message": "",
        "pending_update_count": 0,
        "allowed_updates": ["message"],
    })
    assert rows["webhook"][0] == smoke.WARN
    assert "polling" in rows["webhook"][1]


# --- the round trip --------------------------------------------------------

def test_a_diagnostic_is_not_an_answer(monkeypatch):
    """The empty-response diagnostic starts with a known prefix. An
    answer that starts with it is a failed turn, and the script has to
    say so instead of reporting a round trip that worked."""
    answer = smoke.EMPTY_RESPONSE_PREFIX + " reasoning=... finish_reason=length"
    _api_returns(monkeypatch, [
        _ok({"message_id": 5}),                       # sendMessage
        _ok([{"message": {"message_id": 6, "from": {"id": 42},
                           "chat": {"id": -100}, "text": answer}}]),
    ])
    report = smoke.Report()
    smoke.check_roundtrip(report, "tester", "-100", 42, "hi", timeout=5)
    assert report.rows[0][1] == smoke.FAIL
    assert "diagnostic" in report.rows[0][2]


def test_a_real_answer_passes(monkeypatch):
    _api_returns(monkeypatch, [
        _ok({"message_id": 5}),
        _ok([{"message": {"message_id": 6, "from": {"id": 42},
                           "chat": {"id": -100}, "text": "привет"}}]),
    ])
    report = smoke.Report()
    smoke.check_roundtrip(report, "tester", "-100", 42, "hi", timeout=5)
    assert report.rows[0][1] == smoke.PASS
    assert "привет" in report.rows[0][2]


def test_a_tester_that_cannot_send_fails(monkeypatch):
    """The usual reason: the tester bot is not in the chat."""
    _api_returns(monkeypatch, [
        {"ok": False, "description": "Forbidden: bot is not a member"},
    ])
    report = smoke.Report()
    smoke.check_roundtrip(report, "tester", "-100", 42, "hi", timeout=5)
    assert report.rows[0][1] == smoke.FAIL
    assert "not a member" in report.rows[0][2]


def test_no_answer_in_time_fails(monkeypatch):
    _api_returns(monkeypatch, [
        _ok({"message_id": 5}),
        _ok([]),
    ])
    report = smoke.Report()
    smoke.check_roundtrip(report, "tester", "-100", 42, "hi", timeout=1)
    assert report.rows[0][1] == smoke.FAIL


def test_getupdates_on_a_bot_with_a_webhook_fails(monkeypatch):
    """A bot with a webhook cannot use getUpdates. The script has to say
    that instead of timing out."""
    _api_returns(monkeypatch, [
        _ok({"message_id": 5}),
        {"ok": False, "description": "can't use getUpdates while webhook "
                                     "is active"},
    ])
    report = smoke.Report()
    smoke.check_roundtrip(report, "tester", "-100", 42, "hi", timeout=5)
    assert report.rows[0][1] == smoke.FAIL
    assert "getUpdates" in report.rows[0][2]


# --- the database ----------------------------------------------------------

def _db(tmp_path, content):
    path = tmp_path / "conversations.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, "
                 "chat_id INTEGER, thread_id TEXT, role TEXT, "
                 "content TEXT, created_at REAL)")
    conn.execute("INSERT INTO messages (chat_id, thread_id, role, content, "
                 "created_at) VALUES (?, ?, 'assistant', ?, 0)",
                 (-100, "main", json.dumps({"role": "assistant",
                                            "content": content})))
    conn.commit()
    conn.close()
    return str(path)


def test_a_persisted_answer_passes(tmp_path):
    path = _db(tmp_path, "the answer")
    report = smoke.Report()
    smoke.check_database(report, path, "-100")
    assert report.rows[0][1] == smoke.PASS
    assert "10 chars" in report.rows[0][2]


def test_an_empty_assistant_turn_fails(tmp_path):
    path = _db(tmp_path, "")
    report = smoke.Report()
    smoke.check_database(report, path, "-100")
    assert report.rows[0][1] == smoke.FAIL


def test_a_missing_database_fails(tmp_path):
    report = smoke.Report()
    smoke.check_database(report, str(tmp_path / "nope.db"), "-100")
    assert report.rows[0][1] == smoke.FAIL


# --- the log ---------------------------------------------------------------

def test_a_clean_log_passes(tmp_path):
    path = tmp_path / "bot.log"
    path.write_text("[handle_text] ok\n[dispatch] processed\n", encoding="utf-8")
    report = smoke.Report()
    smoke.check_log(report, str(path))
    assert report.rows[0][1] == smoke.PASS


def test_a_fatal_line_fails(tmp_path):
    path = tmp_path / "bot.log"
    path.write_text("[ERR photo] TimeoutError: too slow\n", encoding="utf-8")
    report = smoke.Report()
    smoke.check_log(report, str(path))
    assert report.rows[0][1] == smoke.FAIL
    assert "ERR photo" in report.rows[0][2]


def test_a_message_too_long_fails(tmp_path):
    """The exact symptom this whole change is about."""
    path = tmp_path / "bot.log"
    path.write_text("telegram.error.BadRequest: Message_too_long\n",
                    encoding="utf-8")
    report = smoke.Report()
    smoke.check_log(report, str(path))
    assert report.rows[0][1] == smoke.FAIL


def test_a_fatal_line_from_a_previous_run_does_not_fail(tmp_path):
    """A log file is a bind mount: it outlives the container.

    The production log on 2026-10-24 still carried a traceback from a
    synthetic update an operator had POSTed by hand the day before. The
    check looked at the last 2000 lines, found that old traceback and
    reported FAIL -- on a deployment whose current process had not
    written a single error. A check that is always red after the first
    incident is a check nobody reads, so the window is the current run.
    """
    path = tmp_path / "bot.log"
    path.write_text(
        "[webhook] listening on http://0.0.0.0:8443/tg-webhook/\n"
        "Traceback (most recent call last):\n"
        "AttributeError: 'NoneType' object has no attribute 'id'\n"
        "🤖 LlamaBot v2 started...\n"
        "[main] webhook mode: aiohttp on http://0.0.0.0:8443/tg-webhook/\n"
        "[dispatch] processed update_id=42\n",
        encoding="utf-8")
    report = smoke.Report()
    smoke.check_log(report, str(path))
    assert report.rows[0][1] == smoke.PASS
    assert "since the last start" in report.rows[0][2]


def test_a_fatal_line_from_the_current_run_still_fails(tmp_path):
    """The other half of the rule: the window must not hide new failures."""
    path = tmp_path / "bot.log"
    path.write_text(
        "🤖 LlamaBot v2 started...\n"
        "[dispatch] processed update_id=42\n"
        "Traceback (most recent call last):\n"
        "AttributeError: 'NoneType' object has no attribute 'id'\n",
        encoding="utf-8")
    report = smoke.Report()
    smoke.check_log(report, str(path))
    assert report.rows[0][1] == smoke.FAIL
    assert "since the last start" in report.rows[0][2]


def test_a_log_without_a_start_banner_is_scanned_whole(tmp_path):
    """No banner means we cannot tell which run is which -- scan it all."""
    path = tmp_path / "bot.log"
    path.write_text("[ERR text] UnboundLocalError: boom\n", encoding="utf-8")
    report = smoke.Report()
    smoke.check_log(report, str(path))
    assert report.rows[0][1] == smoke.FAIL


def test_current_run_lines_cuts_at_the_last_banner():
    lines = [
        "old\n",
        "🤖 LlamaBot v2 started...\n",
        "run one\n",
        "🤖 LlamaBot v2 started...\n",
        "run two\n",
    ]
    assert smoke.current_run_lines(lines) == [
        "🤖 LlamaBot v2 started...\n", "run two\n",
    ]


# --- the exit code ---------------------------------------------------------

def test_the_script_exits_1_when_a_check_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["smoke_test.py", "--token", "t",
                                      "--log", str(tmp_path / "missing.log")])
    assert smoke.main([]) == 1


def test_the_script_exits_2_without_a_token(monkeypatch):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["smoke_test.py"])
    assert smoke.main([]) == 2


def test_the_script_never_prints_the_token(monkeypatch, capsys):
    """A token in the output is a token in the operator's scrollback."""
    monkeypatch.setattr(sys, "argv", ["smoke_test.py", "--token", "SECRET"])
    monkeypatch.setattr(smoke, "api", lambda *a, **k: (False, "no network"))
    smoke.main([])
    assert "SECRET" not in capsys.readouterr().out


# --- the sandbox -----------------------------------------------------------


def _sandbox_returns(monkeypatch, payload, error=None):
    """The side-car's answer, or the failure of the call itself."""
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["url"] = request.full_url
        seen["auth"] = request.get_header("Authorization")
        seen["body"] = request.data
        if error is not None:
            raise error
        return _Response(payload)

    monkeypatch.setattr(smoke.urllib.request, "urlopen", fake_urlopen)
    return seen


def test_the_shell_answers_and_the_check_passes(monkeypatch):
    seen = _sandbox_returns(monkeypatch, {
        "stdout": "smoke-ok", "stderr": "", "exit_code": 0,
        "timed_out": False, "duration_ms": 6})
    report = smoke.Report()
    smoke.check_sandbox(report, "http://127.0.0.1:8090", "the-token")
    assert report.rows[0][0] == "sandbox"
    assert report.rows[0][1] == smoke.PASS
    assert seen["url"] == "http://127.0.0.1:8090/bash"
    assert seen["auth"] == "Bearer the-token"


def test_a_dead_sandbox_fails(monkeypatch):
    """The agent that crash-looped for hours answered nobody."""
    _sandbox_returns(monkeypatch, None, error=OSError("name resolution"))
    report = smoke.Report()
    smoke.check_sandbox(report, "http://127.0.0.1:8090", "the-token")
    assert report.rows[0][1] == smoke.FAIL
    assert "not answering" in report.rows[0][2]


def test_a_sandbox_whose_command_failed_fails(monkeypatch):
    _sandbox_returns(monkeypatch, {
        "stdout": "", "stderr": "boom", "exit_code": 2,
        "timed_out": False, "duration_ms": 3})
    report = smoke.Report()
    smoke.check_sandbox(report, "http://127.0.0.1:8090", "the-token")
    assert report.rows[0][1] == smoke.FAIL
    assert "exit_code=2" in report.rows[0][2]


def test_a_sandbox_that_said_nothing_fails(monkeypatch):
    """A command that ran and printed no marker is not an answer."""
    _sandbox_returns(monkeypatch, {
        "stdout": "", "stderr": "", "exit_code": 0,
        "timed_out": False, "duration_ms": 3})
    report = smoke.Report()
    smoke.check_sandbox(report, "http://127.0.0.1:8090", "the-token")
    assert report.rows[0][1] == smoke.FAIL
    assert "said nothing" in report.rows[0][2]


def test_the_sandbox_check_never_prints_the_token(monkeypatch, capsys):
    _sandbox_returns(monkeypatch, None, error=OSError("down"))
    report = smoke.Report()
    smoke.check_sandbox(report, "http://127.0.0.1:8090", "secret-token-value")
    out = capsys.readouterr().out
    assert "secret-token-value" not in out
    assert "secret-token-value" not in report.rows[0][2]


def test_the_sandbox_is_read_from_the_bot_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("BOT_TOKEN=x\nAGENT_STACK_URL=http://127.0.0.1:8090\n"
                   "AGENT_STACK_TOKEN=abc123\n", encoding="utf-8")
    assert smoke.sandbox_config(None, None, str(env)) == (
        "http://127.0.0.1:8090", "abc123")


def test_the_environment_wins_over_the_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("AGENT_STACK_URL=http://from-file:8090\n"
                   "AGENT_STACK_TOKEN=from-file\n", encoding="utf-8")
    assert smoke.sandbox_config("http://from-env:8090", "from-env",
                                 str(env)) == ("http://from-env:8090",
                                                "from-env")


def test_a_host_without_a_sandbox_is_not_an_error(tmp_path):
    assert smoke.sandbox_config(None, None, str(tmp_path / "nope.env")) == (
        None, None)


def test_the_address_comes_from_the_compose_file_when_the_env_has_none(
        tmp_path):
    """The .env carries the token; the compose file carries the address.

    Measured on the production host, 2026-12-06: the .env had
    AGENT_STACK_TOKEN and said nothing about where the side-car is, and
    the compose file said it once, as a default -- and the bot container
    runs with that default. A check that read the .env alone reported
    SKIP on the one host that HAS a sandbox, which is the one thing a
    guard must not do.
    """
    env = tmp_path / ".env"
    env.write_text("AGENT_STACK_TOKEN=abc123\n", encoding="utf-8")
    compose = tmp_path / "docker-compose.production.yml"
    compose.write_text(
        "    environment:\n"
        "      - AGENT_STACK_URL=${AGENT_STACK_URL:-http://127.0.0.1:8090}\n",
        encoding="utf-8")
    assert smoke.sandbox_config(None, None, str(env), str(compose)) == (
        "http://127.0.0.1:8090", "abc123")


def test_the_environment_still_wins_over_the_compose_file(tmp_path):
    compose = tmp_path / "docker-compose.production.yml"
    compose.write_text(
        "      - AGENT_STACK_URL=${AGENT_STACK_URL:-http://from-compose:8090}\n",
        encoding="utf-8")
    assert smoke.sandbox_config("http://from-env:8090", "tok", None,
                                 str(compose)) == ("http://from-env:8090", "tok")


def test_a_compose_file_without_a_sandbox_is_not_an_error(tmp_path):
    compose = tmp_path / "docker-compose.production.yml"
    compose.write_text("services:\n  bot:\n    image: telegram-bot\n",
                       encoding="utf-8")
    assert smoke.sandbox_config(None, None, str(tmp_path / "nope.env"),
                                 str(compose)) == (None, None)

def _api_stub(monkeypatch):
    """The Telegram side of main(): a bot that answers."""
    def fake_api(token, method, payload=None, timeout=20.0):
        if method == "getMe":
            return True, {"id": 1, "username": "bot"}
        return True, {"url": "https://example.invalid/hook",
                      "allowed_updates": ["message"],
                      "pending_update_count": 0}
    monkeypatch.setattr(smoke, "api", fake_api)


def _reports(monkeypatch):
    """The reports main() built, so the rows can be looked at."""
    made = []
    real = smoke.Report
    def spy():
        report = real()
        made.append(report)
        return report
    monkeypatch.setattr(smoke, "Report", spy)
    return made


def test_the_smoke_test_asks_the_sandbox_when_it_is_configured(monkeypatch):
    """The check has to be wired into the script, not only into a test.

    A check that a test can call but the script never calls is a check
    that does not run at the moment it is needed -- which is the whole
    reason this one exists.
    """
    asked = {}

    def fake_check(report, url, token, *a, **k):
        asked["url"] = url
        asked["token"] = token
        report.add("sandbox", smoke.PASS, "asked")

    _api_stub(monkeypatch)
    monkeypatch.setattr(smoke, "check_sandbox", fake_check)
    smoke.main(["--token", "t",
               "--sandbox-url", "http://side-car:8090",
               "--sandbox-token", "tok"])
    assert asked["url"] == "http://side-car:8090"
    assert asked["token"] == "tok"


def test_the_smoke_test_asks_who_owns_the_ceiling(monkeypatch):
    """The check has to be wired into the script, not only into a test.

    A check that a test can call but the script never calls is a check
    that does not run at the moment it is needed -- and the moment it
    is needed is a deploy, on a host whose ceiling may have lost its
    owner at the last reboot.
    """
    monkeypatch.delenv("AGENT_STACK_URL", raising=False)
    monkeypatch.delenv("AGENT_STACK_TOKEN", raising=False)
    _api_stub(monkeypatch)
    made = _reports(monkeypatch)
    smoke.main(["--token", "t", "--env-file", "/nonexistent/.env",
                "--compose-file",
                "/nonexistent/docker-compose.production.yml",
                "--sandbox-env-file", "/nonexistent/.env.sandbox"])
    rows = [row for report in made for row in report.rows
            if row[0] == "ceiling"]
    assert rows, "the smoke test said nothing at all about the ceiling"


def test_the_smoke_test_says_so_when_there_is_no_sandbox(monkeypatch):
    """A visible skip, not a check that quietly did not run.

    The incident this check was written for was invisible: the chat
    worked, the model worked, and only the shell was gone. A check that
    says nothing is a check nobody reads.
    """
    monkeypatch.delenv("AGENT_STACK_URL", raising=False)
    monkeypatch.delenv("AGENT_STACK_TOKEN", raising=False)
    _api_stub(monkeypatch)
    made = _reports(monkeypatch)
    smoke.main(["--token", "t", "--env-file", "/nonexistent/.env",
               "--compose-file", "/nonexistent/docker-compose.production.yml"])
    rows = [row for report in made for row in report.rows
            if row[0] == "sandbox"]
    assert rows, "the smoke test said nothing at all about the sandbox"
    assert rows[0][1] == smoke.SKIP, (
        f"the sandbox row says {rows[0][1]}, not SKIP: {rows[0][2]}")


class _Runner:
    """A fake for the commands the ceiling check runs.

    Three questions, three answers: is the owner enabled, does it run
    before the daemon, is the workspace a mount point.
    """

    def __init__(self, enabled=True, ordered=True, mounted=True):
        self.enabled = enabled
        self.ordered = ordered
        self.mounted = mounted
        self.calls = []

    def __call__(self, args):
        self.calls.append(args)
        if args[:2] == ["systemctl", "is-enabled"]:
            return (0, "enabled\n") if self.enabled else (1, "disabled\n")
        if args[:2] == ["systemctl", "cat"]:
            text = ("[Unit]\nBefore=docker.service\n" if self.ordered
                    else "[Unit]\nAfter=docker.service\n")
            return (0, text)
        if args[0] == "findmnt":
            return (0, "/dev/loop23\n") if self.mounted else (1, "")
        return (1, "")


def _sandbox_env_file(tmp_path, body=None):
    """The sandbox stack's own environment file, as the host carries it."""
    if body is None:
        body = ("AGENT_WORKSPACE_PATH=/opt/telegrambot/sandbox-workspace\n"
                "AGENT_WORKSPACE_UNIT=owbs-workspace-telegrambot.service\n")
    path = tmp_path / ".env.sandbox"
    path.write_text(body, encoding="utf-8")
    return str(path)


def test_the_owner_is_named_after_the_workspace_path():
    """The stack names its unit after the path it owns.

    Two deployments on one host get two units, and neither can take the
    other's away (the stack's own history, 2026-12-05). The deploy has
    to be able to name the owner even when the stack's installer has
    not written the name into the environment file yet.
    """
    assert smoke.workspace_owner_name(
        "/opt/telegrambot/sandbox-workspace"
    ) == "owbs-workspace-telegrambot.service"
    assert smoke.workspace_owner_name(
        "/opt/openwebui/sandbox-workspace"
    ) == "owbs-workspace-openwebui.service"


def test_the_ceiling_passes_when_the_owner_is_enabled_and_the_workspace_is_mounted(
        tmp_path):
    """The good case: an owner, before the daemon, and a real mount."""
    report = smoke.Report()
    runner = _Runner()
    smoke.check_ceiling(report, _sandbox_env_file(tmp_path), run=runner)
    rows = [row for row in report.rows if row[0] == "ceiling"]
    assert rows, "the check said nothing at all"
    assert rows[0][1] == smoke.PASS, f"the ceiling row says {rows[0][1]}: {rows[0][2]}"
    assert "owbs-workspace-telegrambot.service" in rows[0][2]


def test_a_ceiling_without_an_enabled_owner_fails(tmp_path):
    """A unit that is not enabled loses the ceiling at the next boot."""
    report = smoke.Report()
    smoke.check_ceiling(report, _sandbox_env_file(tmp_path),
                        run=_Runner(enabled=False))
    rows = [row for row in report.rows if row[0] == "ceiling"]
    assert rows and rows[0][1] == smoke.FAIL, (
        f"the ceiling row says {rows[0][1] if rows else 'nothing'}")


def test_an_owner_that_does_not_run_before_the_daemon_fails(tmp_path):
    """The owner has to mount the ceiling BEFORE the daemon.

    Without the ordering the daemon brings the containers up against a
    plain directory, and the bind captures it for good.
    """
    report = smoke.Report()
    smoke.check_ceiling(report, _sandbox_env_file(tmp_path),
                        run=_Runner(ordered=False))
    rows = [row for row in report.rows if row[0] == "ceiling"]
    assert rows and rows[0][1] == smoke.FAIL, (
        f"the ceiling row says {rows[0][1] if rows else 'nothing'}")


def test_a_workspace_that_is_not_a_mount_point_fails(tmp_path):
    """A promise is not a fact: the path has to be a mount point."""
    report = smoke.Report()
    smoke.check_ceiling(report, _sandbox_env_file(tmp_path),
                        run=_Runner(mounted=False))
    rows = [row for row in report.rows if row[0] == "ceiling"]
    assert rows and rows[0][1] == smoke.FAIL, (
        f"the ceiling row says {rows[0][1] if rows else 'nothing'}")


def test_a_host_without_a_sandbox_stack_has_no_ceiling_to_check(tmp_path):
    """A visible skip: this host has no sandbox stack at all."""
    report = smoke.Report()
    smoke.check_ceiling(report, str(tmp_path / "nope.env"), run=_Runner())
    rows = [row for row in report.rows if row[0] == "ceiling"]
    assert rows, "the check said nothing at all"
    assert rows[0][1] == smoke.SKIP, (
        f"the ceiling row says {rows[0][1]}, not SKIP: {rows[0][2]}")


def test_the_ceiling_check_never_prints_a_token(tmp_path, capsys):
    """The token is the sandbox's business, and it is never printed."""
    report = smoke.Report()
    smoke.check_ceiling(report, _sandbox_env_file(tmp_path), run=_Runner())
    printed = capsys.readouterr().out
    for secret in ("AGENT_STACK_TOKEN", "AGENT_INBOUND_TOKEN"):
        assert secret not in printed


# --- the deployment policy ------------------------------------------------
#
# The bot believes in four numbers about the side-car; the deployment
# states them in its own files. Nothing compared the two, so a belief
# could be right about the pinned code and wrong about the deployment
# that actually runs -- and the bot would keep telling the user a
# ceiling the deployment had moved.


def _contract():
    """The bot's own belief, loaded the way the script loads it."""
    module, _path = smoke.load_contract(str(CONTRACT))
    assert module is not None, (
        f"the contract is not at {CONTRACT} -- the check has nothing to "
        "compare the deployment with")
    return module


def _as_size(value: int) -> str:
    """Bytes the way the deployment writes them: 50m, 1m, a plain number."""
    if value % (1024 * 1024) == 0:
        return f"{value // (1024 * 1024)}m"
    if value % 1024 == 0:
        return f"{value // 1024}k"
    return str(value)


def _policy_env_file(tmp_path, **overrides) -> str:
    """The stack's environment file, with the knobs it sets.

    The token is in it too, because the real one is: a file the check
    reads is a file that carries secrets, and the check must not print
    what it finds there.
    """
    contract = _contract()
    body = {
        "AGENT_STACK_TOKEN": "the-secret-value",
        "AGENT_BINARY_LIMIT": _as_size(contract.SANDBOX_FILE_POLICY_BYTES),
        "AGENT_UPLOAD_MAX_BYTES": _as_size(contract.SANDBOX_UPLOAD_MAX_BYTES),
        "AGENT_EXEC_TIMEOUT": str(contract.EXEC_TIMEOUT_SECONDS),
        "AGENT_MCP_MAX_READ_BYTES": _as_size(contract.MCP_MAX_READ_BYTES),
    }
    body.update(overrides)
    path = tmp_path / ".env.sandbox"
    path.write_text("".join(f"{key}={value}\n" for key, value in body.items()),
                    encoding="utf-8")
    return str(path)


def _policy_compose_file(tmp_path, **overrides) -> str:
    """The stack's compose file, with the defaults it states."""
    contract = _contract()
    body = {
        "AGENT_BINARY_LIMIT": "2048k",
        "AGENT_UPLOAD_MAX_BYTES": _as_size(contract.SANDBOX_UPLOAD_MAX_BYTES),
        "OPENAPI_PROXY_UPLOAD_MAX_BYTES": str(contract.SANDBOX_UPLOAD_MAX_BYTES),
        "AGENT_EXEC_TIMEOUT": "60",
        "AGENT_MCP_MAX_READ_BYTES": _as_size(contract.MCP_MAX_READ_BYTES),
    }
    body.update(overrides)
    text = "services:\n  sandbox-agent:\n    environment:\n"
    for key, value in body.items():
        text += f"      - {key}=${{{key}:-{value}}}\n"
    path = tmp_path / "docker-compose.production.yml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _policy_rows(report):
    return [row for row in report.rows if row[0].startswith("policy: ")]


def test_the_deployment_policy_passes_when_the_deployment_says_the_same_numbers(
        tmp_path):
    """The good case: the deployment and the bot agree."""
    report = smoke.Report()
    smoke.check_deployment_policy(report, contract=_contract(),
                                 env_file=_policy_env_file(tmp_path),
                                 compose_file=_policy_compose_file(tmp_path))
    rows = _policy_rows(report)
    assert rows, "the check said nothing at all"
    wrong = [(row[0], row[1], row[2]) for row in rows if row[1] != smoke.PASS]
    assert not wrong, f"the deployment and the bot disagree: {wrong}"


def test_a_knob_the_deployment_disagrees_with_fails(tmp_path):
    """A deployment that moved a knob the bot did not move is a FAIL.

    The bot's file policy is 50 MiB; a deployment that keeps 2 MiB will
    refuse a file the bot promised to take, with a 413 from a service
    the user never named.
    """
    report = smoke.Report()
    smoke.check_deployment_policy(report, contract=_contract(),
                                 env_file=_policy_env_file(
                                     tmp_path, AGENT_BINARY_LIMIT="2m"),
                                 compose_file=_policy_compose_file(tmp_path))
    rows = [row for row in report.rows if row[0] == "policy: file policy"]
    assert rows and rows[0][1] == smoke.FAIL, (
        f"the file policy row says {rows[0][1] if rows else 'nothing'}")
    detail = rows[0][2]
    assert "AGENT_BINARY_LIMIT" in detail, detail
    assert str(_contract().SANDBOX_FILE_POLICY_BYTES) in detail, detail


def test_a_knob_the_deployment_does_not_state_is_a_visible_skip(tmp_path):
    """A host with no sandbox stack says so -- it does not pass quietly."""
    report = smoke.Report()
    smoke.check_deployment_policy(report, contract=_contract(),
                                 env_file=str(tmp_path / "nope.env"),
                                 compose_file=str(tmp_path / "nope.yml"))
    rows = _policy_rows(report)
    assert rows, "the check said nothing at all"
    assert all(row[1] == smoke.SKIP for row in rows), (
        "a knob the deployment does not state is a visible skip, not a "
        f"pass: {[(row[0], row[1]) for row in rows]}")


def test_the_check_never_passes_without_a_contract(tmp_path):
    """No contract, no belief to compare with -- and it says so."""
    report = smoke.Report()
    smoke.check_deployment_policy(
        report, contract_path=str(tmp_path / "nope.py"),
        env_file=_policy_env_file(tmp_path),
        compose_file=_policy_compose_file(tmp_path))
    rows = report.rows
    assert rows, "the check said nothing at all"
    assert all(row[1] == smoke.SKIP for row in rows), (
        "without the contract the check cannot pass: "
        f"{[(row[0], row[1]) for row in rows]}")
    assert "contract" in rows[0][2], rows[0][2]


def test_the_environment_file_wins_over_the_compose_default(tmp_path):
    """The operator's file is what the containers run with."""
    report = smoke.Report()
    smoke.check_deployment_policy(
        report, contract=_contract(),
        env_file=_policy_env_file(tmp_path),
        compose_file=_policy_compose_file(
            tmp_path, AGENT_UPLOAD_MAX_BYTES="1m"))
    rows = [row for row in report.rows
            if row[0] == "policy: upload ceiling (agent)"]
    assert rows and rows[0][1] == smoke.PASS, (
        f"the row says {rows[0][1] if rows else 'nothing'}: {rows[0][2]}")
    assert "the environment file" in rows[0][2], rows[0][2]


def test_the_compose_default_is_used_when_the_environment_says_nothing(tmp_path):
    """A knob the operator does not override is the stack's default."""
    report = smoke.Report()
    smoke.check_deployment_policy(
        report, contract=_contract(),
        env_file=_policy_env_file(tmp_path),
        compose_file=_policy_compose_file(tmp_path))
    rows = [row for row in report.rows
            if row[0] == "policy: upload ceiling (proxy)"]
    assert rows and rows[0][1] == smoke.PASS, (
        f"the row says {rows[0][1] if rows else 'nothing'}: {rows[0][2]}")
    assert "the compose file's default" in rows[0][2], rows[0][2]


def test_the_check_reads_the_numbers_from_the_contract_and_does_not_copy_them():
    """One number, one place.

    The check compares the deployment with the contract, so the numbers
    are READ. A copy inside the script would be a second copy -- and a
    second copy is how a number drifts away from the thing it
    describes.
    """
    import ast

    contract = _contract()
    numbers = {contract.SANDBOX_FILE_POLICY_BYTES,
               contract.SANDBOX_UPLOAD_MAX_BYTES,
               contract.EXEC_TIMEOUT_SECONDS,
               contract.MCP_MAX_READ_BYTES}
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    literals = {node.value for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, int)
                and not isinstance(node.value, bool)}
    copied = sorted(numbers & literals)
    assert not copied, (
        f"the smoke test hardcodes {copied} -- the numbers belong to the "
        "contract, and the check has to read them from there")


def test_the_smoke_test_asks_the_deployment_what_it_says(monkeypatch):
    """The check has to be wired into the script, not only into a test.

    A check a test can call but the script never calls is a check that
    does not run at the moment it is needed -- and the moment it is
    needed is a deploy, on a host whose deployment may have moved a
    knob the bot never heard of.
    """
    asked = {}

    def spy(report, **kwargs):
        asked.update(kwargs)
        return None

    monkeypatch.delenv("AGENT_STACK_URL", raising=False)
    monkeypatch.delenv("AGENT_STACK_TOKEN", raising=False)
    _api_stub(monkeypatch)
    monkeypatch.setattr(smoke, "check_deployment_policy", spy)
    smoke.main(["--token", "t",
                "--env-file", "/nonexistent/.env",
                "--compose-file", "/nonexistent/docker-compose.production.yml",
                "--sandbox-env-file", "/nonexistent/.env.sandbox",
                "--sandbox-compose-file", "/nonexistent/compose.yml"])
    assert asked.get("env_file") == "/nonexistent/.env.sandbox", asked
    assert asked.get("compose_file") == "/nonexistent/compose.yml", asked


def test_the_policy_check_never_prints_a_token(tmp_path, capsys):
    """The token is the deployment's business, and it is never printed."""
    report = smoke.Report()
    smoke.check_deployment_policy(report, contract=_contract(),
                                 env_file=_policy_env_file(tmp_path),
                                 compose_file=_policy_compose_file(tmp_path))
    printed = capsys.readouterr().out
    assert "the-secret-value" not in printed, (
        "the check printed the token it read from the environment file")
    for secret in ("AGENT_STACK_TOKEN", "AGENT_INBOUND_TOKEN"):
        assert secret not in printed
