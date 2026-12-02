"""A 404 on the engine's /tools is an ANSWER, and the bot pays for it once.

The bot asks the engine for its tool list before every turn. The engine
that answers on the production host (strata-heretic on 8082) does not
serve /tools at all, and it says so with a 404.

The probe treated that 404 like a failure: three attempts with 1s/2s/4s
backoff, then "giving up after 3 attempts", then the bot's own list. The
answer was the same every time, so the cost was pure loss -- seven
seconds of the USER'S WAIT, on every single turn.

Measured on the production host, 2026-12-02: one turn's log carries

    [tools] attempt 1/3 failed: HTTPStatusError: 404 .../tools
    [tools] giving up after 3 attempts, last error: ... 404 ...

and the next turn carries the same three lines.

So this file holds the fix in place:

  * a 404 is asked once, and never slept on;
  * the engine that answered it is remembered, and the next turn does
    not ask it at all;
  * a DEAD engine is still retried -- llama-server may still be booting,
    and that is the case the backoff was for;
  * the bot's own tools still reach the model (the engine's list is
    optional; the bot's is not);
  * an engine that MOVES is asked again: the memory is per engine, not
    a global "no engine serves /tools".
"""
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "telegram-bot"

if str(BOT) not in sys.path:
    sys.path.insert(0, str(BOT))

import llm_endpoint  # noqa: E402
import llm_tools  # noqa: E402

#: The engine the fake answers for. Its ORIGIN is what the bot remembers.
ENGINE = "http://127.0.0.1:9/v1"


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    """The memory is module state: every test starts without it."""
    monkeypatch.setattr(llm_tools, "_TOOLS_CACHE", None)
    monkeypatch.setattr(llm_tools, "_NO_TOOLS_ENDPOINTS", set())
    monkeypatch.setattr(llm_endpoint, "_ENDPOINTS", (ENGINE,))
    monkeypatch.setattr(llm_endpoint, "_ACTIVE", 0)


def _answers(status: int, calls: list):
    """A fake engine_get that answers with `status` and records the ask."""

    async def fake_engine_get(client, path, at_server_root=False, **kwargs):
        calls.append(path)
        url = llm_endpoint.active_url().rstrip("/") + path
        request = httpx.Request("GET", url)
        response = httpx.Response(status, request=request)
        raise httpx.HTTPStatusError(f"{status}", request=request,
                                    response=response)

    return fake_engine_get


@pytest.mark.asyncio
async def test_a_404_is_asked_once_and_never_slept_on(monkeypatch):
    """The answer cannot change, so asking again is pure loss."""
    calls: list = []
    sleeps: list = []

    async def fake_sleep(delay, *args, **kwargs):
        sleeps.append(delay)

    monkeypatch.setattr(llm_tools, "engine_get", _answers(404, calls))
    monkeypatch.setattr(llm_tools.asyncio, "sleep", fake_sleep)

    tools = await llm_tools.fetch_tools_from_llama()

    assert tools == []
    assert calls == ["/tools"], (
        f"the engine was asked {len(calls)} times for an answer that cannot "
        f"change")
    assert sleeps == [], (
        f"the bot slept {sleeps} on a 404 -- that is the user's wait")


@pytest.mark.asyncio
async def test_the_next_turn_does_not_ask_the_engine_again(monkeypatch):
    """The second turn must cost nothing at all."""
    calls: list = []
    monkeypatch.setattr(llm_tools, "engine_get", _answers(404, calls))

    await llm_tools.fetch_tools_from_llama()
    await llm_tools.fetch_tools_from_llama()

    assert calls == ["/tools"], (
        "the engine answered 404 once and was asked again: the answer is "
        "remembered per engine, and the second turn has to be free")


@pytest.mark.asyncio
async def test_a_dead_engine_is_still_retried(monkeypatch):
    """The other direction, and the one that matters for a cold start.

    llama-server may take a few seconds to bind /tools after
    `docker compose up`. That is a transport failure, not an answer,
    and the backoff exists for it.
    """
    calls: list = []
    sleeps: list = []

    async def fake_engine_get(client, path, at_server_root=False, **kwargs):
        calls.append(path)
        raise httpx.ConnectError("connection refused")

    async def fake_sleep(delay, *args, **kwargs):
        sleeps.append(delay)

    monkeypatch.setattr(llm_tools, "engine_get", fake_engine_get)
    monkeypatch.setattr(llm_tools.asyncio, "sleep", fake_sleep)

    tools = await llm_tools.fetch_tools_from_llama()

    assert tools == []
    assert len(calls) == 3, (
        f"a dead engine was asked {len(calls)} times: the cold-start retry "
        f"is what covers a server that is still booting")
    assert sleeps == [1.0, 2.0], (
        f"the cold-start backoff changed: {sleeps}")


@pytest.mark.asyncio
async def test_the_bot_tools_still_reach_the_model(monkeypatch):
    """The engine's list is optional; the bot's is not.

    An engine with no /tools leaves the bot's own tools as the whole
    list -- and the search tool has to be in it, or the model loses the
    door the search wave just opened.
    """
    calls: list = []
    monkeypatch.setattr(llm_tools, "engine_get", _answers(404, calls))

    engine_tools = await llm_tools.fetch_tools_from_llama()
    shown = llm_tools.merge_tools(engine_tools,
                                  llm_tools.DONSETCH_WEB_TOOL_DEFS)
    names = {t.get("function", {}).get("name") for t in shown}

    assert "donsetch_web_search" in names, (
        f"the model is shown {sorted(names)}: the search tool is gone")


@pytest.mark.asyncio
async def test_an_engine_that_moves_is_asked_again(monkeypatch):
    """The memory is per engine, not a global "no engine serves /tools".

    The operator runs one engine at a time and keeps the other standing
    by; when the active one moves, the new one may be a llama-server
    that DOES serve /tools. A global memory would keep the bot from
    ever seeing its tools again.
    """
    calls: list = []
    monkeypatch.setattr(llm_tools, "engine_get", _answers(404, calls))

    await llm_tools.fetch_tools_from_llama()

    monkeypatch.setattr(llm_endpoint, "_ENDPOINTS",
                        (ENGINE, "http://127.0.0.1:8083/v1"))
    monkeypatch.setattr(llm_endpoint, "_ACTIVE", 1)
    await llm_tools.fetch_tools_from_llama()

    assert len(calls) == 2, (
        f"the moved engine was asked {len(calls) - 1} times: the memory is "
        f"per engine, so the new one has to be asked")
