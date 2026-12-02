"""The tool the model is shown must be the server's schema.

The bot has a hand-written MCP client for donsetch's four web tools
(`telegram-bot/donsetch.py`) and it SHOWS the model a schema of its
own (`telegram-bot/llm_tools.py`). Two schemas for one tool is the trap
the bot's own docstring names: the model saw the engine's
`donsetch_web_search` with `intent` and `deadline_ms`, and the bot's
with `query` and `max_results`, and could send arguments that one of
them did not have.

The server does not shrug at an unknown argument: its schema says
`additionalProperties: false`, so a parameter the server does not know
is a REJECTED CALL -- a message in a chat, and a turn spent.

So this file checks the bot's schema against two things, and both of them
are facts rather than opinions:

  * the pinned server's own schema, read out of the submodule
    (`donsetch/tests/fixtures/tools_list.json`), so the bot cannot
    quietly drop a parameter the server has always had;
  * the DEPLOYED server's schema, measured on the production host on
    2026-12-02 (`tests/fixtures/donsetch_web_search_prod_2026-12-02.json`),
    so the bot cannot advertise a parameter the running server would
    reject.

The first is a contract that moves with the pin. The second is a
MEASUREMENT with a date on it -- re-measure it when the deployed
donsetch is upgraded, or it starts describing a server that is no
longer there.

Since the pin moved to 5.7.7 the two name the SAME server: the pinned
source's own schema and the deployed server's measured schema agree
parameter for parameter. A third check holds them to it -- the version
the snapshot says it measured has to be the version the tree pins, or
the snapshot is a dated fact about a server that has been replaced.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "telegram-bot"

if str(BOT) not in sys.path:
    sys.path.insert(0, str(BOT))

from personal_tools.donsetch_contract import DONSETCH_PINNED_VERSION  # noqa: E402

#: The pinned server's own `tools/list` -- the schema the submodule ships.
PINNED_SCHEMA = ROOT / "donsetch" / "tests" / "fixtures" / "tools_list.json"

#: The deployed server's schema, measured on the production host.
PROD_SNAPSHOT = (ROOT / "tests" / "fixtures"
                 / "donsetch_web_search_prod_2026-12-02.json")


def _bot_search_tool() -> dict:
    """The tool ENTRY the MODEL is shown -- the whole one, type included."""
    import llm_tools
    for tool in llm_tools.DONSETCH_WEB_TOOL_DEFS:
        if tool.get("function", {}).get("name") == "donsetch_web_search":
            return tool
    raise AssertionError("the bot does not offer a tool named donsetch_web_search")


def _bot_search_function() -> dict:
    """The function part of that entry: name, description, parameters."""
    return _bot_search_tool()["function"]


def _pinned_search_schema() -> dict:
    """The pinned server's `web_search` input schema, from the pin."""
    assert PINNED_SCHEMA.is_file(), (
        "the pinned donsetch has no tests/fixtures/tools_list.json -- the "
        "schema this check reads has moved, and the check has to follow it")
    data = json.loads(PINNED_SCHEMA.read_text(encoding="utf-8"))
    tools = data["tools"] if isinstance(data, dict) else data
    for tool in tools:
        if tool.get("name") == "web_search":
            return tool["inputSchema"]
    raise AssertionError("the pinned tools_list has no web_search in it")


def _prod_search_schema() -> dict:
    """The deployed server's `web_search` input schema, as measured."""
    assert PROD_SNAPSHOT.is_file(), (
        f"the measurement of the deployed server is missing: {PROD_SNAPSHOT}")
    data = json.loads(PROD_SNAPSHOT.read_text(encoding="utf-8"))
    for key in ("measured_at", "server"):
        assert key in data, (
            f"the snapshot does not say when it was measured ({key}); an "
            "undated measurement is a claim with nothing behind it")
    return data["web_search"]


def test_the_bot_offers_every_parameter_the_pinned_server_declares():
    """The bot's schema cannot be a subset of the server's -- it has to
    cover it.

    A parameter the server has always had and the bot does not show is
    a capability the model cannot use: it does not know the vertical
    exists, so it never asks for a technical search in the first place.
    That is the whole point of `intent`.
    """
    bot = _bot_search_function()["parameters"]
    server = _pinned_search_schema()
    missing = sorted(set(server["properties"]) - set(bot["properties"]))
    assert not missing, (
        f"the pinned server's web_search takes {missing}, and the bot does "
        f"not offer them. The model cannot ask for what it cannot see; "
        f"the server offers {sorted(server['properties'])}.")
    for name, spec in server["properties"].items():
        got = bot["properties"][name]
        assert got.get("type") == spec["type"], (
            f"the bot offers {name} as {got.get('type')!r}, the server "
            f"takes {spec['type']!r}")
        if "enum" in spec:
            assert got.get("enum") == spec["enum"], (
                f"the bot's {name} values are {got.get('enum')}, the "
                f"server's are {spec['enum']}")
        if "maxItems" in spec:
            assert got.get("maxItems") == spec["maxItems"], (
                f"the bot offers {name} with maxItems "
                f"{got.get('maxItems')}, the server with {spec['maxItems']}")
    assert bot.get("required") == server.get("required"), (
        f"the bot asks for {bot.get('required')}, the server for "
        f"{server.get('required')}")


def test_the_bot_offers_nothing_the_pinned_server_does_not_have():
    """The other direction, and the one that costs a turn.

    The bot may not advertise a parameter the server does not declare:
    the server's schema is `additionalProperties: false`, so the call
    is rejected rather than ignored.
    """
    bot = _bot_search_function()["parameters"]
    server = _pinned_search_schema()
    extra = sorted(set(bot["properties"]) - set(server["properties"]))
    assert not extra, (
        f"the bot offers {extra}, and the pinned server's web_search does "
        f"not declare them: the server rejects an unknown argument "
        f"(additionalProperties: false), so the model would spend a turn "
        f"on an error.")


def test_the_bot_offers_nothing_the_deployed_server_would_reject():
    """The schema the RUNNING server takes, measured.

    The pin and the deployed server are the same version now (5.7.7,
    measured 2026-12-02), and this check still runs against the
    deployed server's own schema rather than against the pin: a
    parameter the deployed server renamed or dropped is a rejected call
    in production, and the pin would never have said so.
    """
    bot = _bot_search_function()["parameters"]
    prod = _prod_search_schema()
    unknown = sorted(set(bot["properties"]) - set(prod["properties"]))
    assert not unknown, (
        f"the bot offers {unknown}, and the DEPLOYED server's web_search "
        f"does not declare them. A call carrying them is rejected, not "
        f"ignored (measured: see the snapshot's 'measured_at').")
    for name, spec in bot["properties"].items():
        deployed = prod["properties"][name]
        assert spec.get("type") == deployed.get("type"), (
            f"the bot offers {name} as {spec.get('type')!r}; the deployed "
            f"server takes {deployed.get('type')!r}")
        if "enum" in spec:
            assert set(spec["enum"]) <= set(deployed.get("enum", [])), (
                f"the bot's {name} values {spec['enum']} are not all "
                f"accepted by the deployed server: {deployed.get('enum')}")


def test_the_description_names_what_the_model_can_now_ask_for():
    """A schema the model is not told about is dead weight.

    The parameters exist; what makes them useful is the model knowing
    when to reach for them. So the description has to name them.
    """
    description = _bot_search_function()["description"]
    for name in ("intent", "query_variants", "lang", "read",
                 "contact_sheet"):
        assert name in description, (
            f"the web_search description never mentions {name}: the "
            "parameter is in the schema, but the model is not told what "
            "it is for, so it never sends one.")


#: The version the deployed server named in the snapshot. The
#: snapshot says which server it measured, in its own `server` field.
DEPLOYED_VERSION = re.compile(r"DonSeTch\s+(\d+\.\d+\.\d+)")


def test_the_deployed_server_is_the_version_we_pin():
    """The snapshot and the pin have to name the same server.

    The snapshot is a MEASUREMENT with a date on it, and the date is
    what makes it a fact. But a dated measurement of a server that has
    since been replaced is a fact about a server that is no longer
    there -- so the version the snapshot says it measured is checked
    against the pin.

    This is the check that holds the pin and the deployment together:
    the tree pins 5.7.7, production runs 5.7.7, and this snapshot is
    the proof of the second half of that sentence. When the deployment
    moves, this goes red and the snapshot has to be re-measured.
    """
    data = json.loads(PROD_SNAPSHOT.read_text(encoding="utf-8"))
    m = DEPLOYED_VERSION.search(data.get("server", ""))
    assert m, (
        f"the snapshot does not name the version of the server it "
        f"measured: {data.get('server')!r}. An unnamed measurement is a "
        "claim with nothing behind it.")
    deployed = m.group(1)
    assert deployed == DONSETCH_PINNED_VERSION, (
        f"the tree pins {DONSETCH_PINNED_VERSION}, and the deployed "
        f"server the snapshot measured says {deployed}. The snapshot "
        "has to be re-measured when the deployment moves, or it "
        "describes a server that is no longer there.")


def test_the_arguments_reach_the_server_unchanged():
    """The hop between the schema and the call must not eat anything.

    The bot's client hands the model's arguments to the server as they
    came. If the client filtered them down to the two parameters it used
    to know, the schema would be a promise the wire does not keep.
    """
    import asyncio

    import donsetch

    seen = {}

    async def fake_call(tool_name, arguments):
        seen["tool"] = tool_name
        seen["arguments"] = arguments
        return "ok"

    args = {
        "query": "tokio select! macro",
        "intent": "code",
        "query_variants": ["tokio select macro", "tokio::select! macro await"],
        "max_results": 5,
    }
    original = donsetch.donsetch_call
    donsetch.donsetch_call = fake_call
    try:
        out = asyncio.run(donsetch.execute_donsetch_web_search(args))
    finally:
        donsetch.donsetch_call = original
    assert out == "ok"
    assert seen["tool"] == "web_search"
    assert seen["arguments"] == args, (
        f"the server was called with {seen['arguments']}, the model sent "
        f"{args}: something was eaten between the schema and the wire")


def test_the_search_tool_is_a_function_the_engine_can_take():
    """The shape itself: a function definition with an object schema.

    Small, and it is the shape the engine's `tools` array is read in --
    a malformed definition is a tool the model never sees.
    """
    entry = _bot_search_tool()
    assert entry.get("type") == "function"
    parameters = _bot_search_function()["parameters"]
    assert parameters.get("type") == "object"
    assert "query" in parameters["properties"]
    assert parameters.get("required") == ["query"]
