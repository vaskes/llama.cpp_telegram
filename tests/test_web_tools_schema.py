"""The tools the model is shown are the server's schemas.

The bot has a hand-written MCP client for donsetch's four web tools
(`telegram-bot/donsetch.py`) and it SHOWS the model a schema of its
own (`telegram-bot/llm_tools.py`). Two schemas for one tool is the trap
the bot's own docstring names: the model saw the engine's
`donsetch_web_search` with `intent` and `deadline_ms`, and the bot's
with `query` and `max_results`, and could send arguments that one of
them did not have.

The server does not shrug at an unknown argument: its schema says
`additionalProperties: false`, so a parameter the server does not know
is a REJECTED CALL -- a message in a chat, and a turn spent. And a
parameter the server has and the model cannot see is a capability
nobody ever uses: the model does not know the vertical exists, so it
never asks for it.

So this file checks the bot's schemas against two things, and both of
them are facts rather than opinions:

  * the pinned server's own schemas, read out of the submodule
    (`donsetch/tests/fixtures/tools_list.json`) -- all FOUR tools, not
    one;
  * the DEPLOYED server's schemas, measured on the production host on
    2026-12-03 (`tests/fixtures/donsetch_web_tools_prod_2026-12-03.json`),
    so the bot cannot advertise a parameter the running server would
    reject.

The first is a contract that moves with the pin. The second is a
MEASUREMENT with a date on it -- re-measure it when the deployed
donsetch is upgraded, or it starts describing a server that is no
longer there.

Why all four, and not just the search: the search was the only tool
the tripwire covered, and the other three were narrow subsets of the
server's schemas the whole time. The model could not ask for
`must_contain`, `focus`, `toc`, `section` or `offset` on a fetch;
could not run a crawl in any mode but the default; could not continue
a crawl at all (the server's `resume` token, `job` and `handle` were
not in the bot's schema -- the model said so in the chat: "in my schema
crawl has two arguments, url and max_pages, so it is a dead end"). A
rule that names "a tool the model is shown" and checks one tool out of
four is a rule that says something else than it says.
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

#: The pinned server's own `tools/list` -- the schemas the submodule ships.
PINNED_SCHEMA = ROOT / "donsetch" / "tests" / "fixtures" / "tools_list.json"

#: The deployed server's schemas, measured on the production host.
PROD_SNAPSHOT = (ROOT / "tests" / "fixtures"
                 / "donsetch_web_tools_prod_2026-12-03.json")

#: The four web tools the bot's native client calls, and the four the
#: server dispatches. A tool that is on one side and not the other is
#: a name the model cannot use or a call the server will not answer.
TOOLS = ("web_search", "web_fetch", "web_crawl", "web_screenshot")

#: The version the deployed server named in the snapshot. The snapshot
#: says which server it measured, in its own `server` field.
DEPLOYED_VERSION = re.compile(r"DonSeTch\s+(\d+\.\d+\.\d+)")


def _bot_tool(name: str) -> dict:
    """The tool ENTRY the MODEL is shown -- the whole one, type included."""
    import llm_tools
    for tool in llm_tools.DONSETCH_WEB_TOOL_DEFS:
        if tool.get("function", {}).get("name") == f"donsetch_{name}":
            return tool
    raise AssertionError(f"the bot does not offer a tool named donsetch_{name}")


def _bot_function(name: str) -> dict:
    """The function part of that entry: name, description, parameters."""
    return _bot_tool(name)["function"]


def _bot_parameters(name: str) -> dict:
    """The bot's parameter schema for one tool."""
    return _bot_function(name)["parameters"]


def _pinned_schema(tool: str) -> dict:
    """The pinned server's input schema for one tool, from the pin."""
    assert PINNED_SCHEMA.is_file(), (
        "the pinned donsetch has no tests/fixtures/tools_list.json -- the "
        "schema this check reads has moved, and the check has to follow it")
    data = json.loads(PINNED_SCHEMA.read_text(encoding="utf-8"))
    tools = data["tools"] if isinstance(data, dict) else data
    for entry in tools:
        if entry.get("name") == tool:
            return entry["inputSchema"]
    raise AssertionError(f"the pinned tools_list has no {tool} in it")


def _prod_snapshot() -> dict:
    """The deployed server's measurement, as it stands on disk."""
    assert PROD_SNAPSHOT.is_file(), (
        f"the measurement of the deployed server is missing: {PROD_SNAPSHOT}")
    data = json.loads(PROD_SNAPSHOT.read_text(encoding="utf-8"))
    for key in ("measured_at", "server"):
        assert key in data, (
            f"the snapshot does not say when it was measured ({key}); an "
            "undated measurement is a claim with nothing behind it")
    return data


def _prod_schema(tool: str) -> dict:
    """The deployed server's input schema for one tool, as measured."""
    return _prod_snapshot()[tool]


def _arms(spec: dict) -> list:
    """The spec as (type, enum, maxItems) triples, unions included.

    The server declares a few parameters as a UNION of types: `url`
    can be a string or an array of up to 12, `links` a boolean or a
    string, `must_contain` a phrase or up to 8 of them. The engine
    carries such a union and the model reads it -- measured on the
    production engine, 2026-12-03: a tool whose one parameter was an
    `anyOf` came back called with the ARRAY arm -- so the bot's
    schema may declare one too, and the check compares the unions
    instead of pretending they do not exist.
    """
    out = []
    for arm in (spec.get("anyOf") or [spec]):
        declared = arm.get("type")
        types = (declared if isinstance(declared, list)
                 else ([declared] if declared else []))
        for one in types:
            out.append((one, arm.get("enum"), arm.get("maxItems")))
    return out


def _mismatch(bot: dict, server: dict) -> str | None:
    """Why the bot's parameter does not fit the server's, or None."""
    server_by_type = {t: (enum, cap) for t, enum, cap in _arms(server)}
    for one, benum, bcap in _arms(bot):
        if one not in server_by_type:
            return (f"the bot offers the type {one!r}, the server does "
                    f"not take it")
        senum, scap = server_by_type[one]
        if senum is not None and benum != senum:
            return f"the bot offers {benum}, the server {senum}"
        if scap is not None and bcap != scap:
            return f"the bot allows {bcap} items, the server {scap}"
    return None


def test_the_bot_offers_every_parameter_the_server_declares():
    """The bot's schema cannot be a subset of the server's -- it has to
    cover it.

    A parameter the server has and the bot does not show is a
    capability the model cannot use: it does not know the vertical
    exists, so it never asks for it. That is the whole point of
    `intent`, of `must_contain`, and of the crawl's modes.
    """
    for tool in TOOLS:
        bot = _bot_parameters(tool)
        server = _pinned_schema(tool)
        missing = sorted(set(server["properties"]) - set(bot["properties"]))
        assert not missing, (
            f"the pinned server's {tool} takes {missing}, and the bot does "
            f"not offer them. The model cannot ask for what it cannot see; "
            f"the server offers {sorted(server['properties'])}.")
        for name, spec in server["properties"].items():
            got = bot["properties"][name]
            why = _mismatch(got, spec)
            assert why is None, (
                f"{tool}.{name}: {why}. A shape the server does not take is "
                "a rejected call, not a default.")
        assert set(bot.get("required", [])) == set(server.get("required", [])), (
            f"{tool}: the bot asks for {bot.get('required')}, the server "
            f"for {server.get('required')}. A required parameter the server "
            "does not require forces the model to send it -- and a "
            "parameter the server requires but the bot does not lets the "
            "model leave it out.")


def test_the_bot_offers_nothing_the_server_does_not_have():
    """The other direction, and the one that costs a turn.

    The bot may not advertise a parameter the server does not declare:
    the server's schema is `additionalProperties: false`, so the call
    is rejected rather than ignored.
    """
    for tool in TOOLS:
        bot = _bot_parameters(tool)
        server = _pinned_schema(tool)
        extra = sorted(set(bot["properties"]) - set(server["properties"]))
        assert not extra, (
            f"the bot offers {extra} on {tool}, and the pinned server's "
            f"{tool} does not declare them: the server rejects an unknown "
            "argument (additionalProperties: false), so the model would "
            "spend a turn on an error.")


def test_the_bot_offers_nothing_the_deployed_server_would_reject():
    """The DEPLOYED server's own schemas, measured.

    The pin and the deployed server are the same version now, and this
    check still runs against the deployed one rather than against the
    pin: a parameter the deployed server renamed or dropped is a
    rejected call in production, and the pin would never have said so.
    """
    for tool in TOOLS:
        bot = _bot_parameters(tool)
        prod = _prod_schema(tool)
        unknown = sorted(set(bot["properties"]) - set(prod["properties"]))
        assert not unknown, (
            f"the bot offers {unknown} on {tool}, and the DEPLOYED "
            f"server's {tool} does not declare them. A call carrying them "
            "is rejected, not ignored (measured: see the snapshot's "
            "'measured_at').")
        for name, spec in bot["properties"].items():
            deployed = prod["properties"][name]
            why = _mismatch(spec, deployed)
            assert why is None, (
                f"{tool}.{name}: {why}. The deployed server would reject "
                "that shape (measured: see the snapshot's 'measured_at').")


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
    server = _prod_snapshot().get("server", "")
    m = DEPLOYED_VERSION.search(server)
    assert m, (
        f"the snapshot does not name the version of the server it "
        f"measured: {server!r}. An unnamed measurement is a claim with "
        "nothing behind it.")
    deployed = m.group(1)
    assert deployed == DONSETCH_PINNED_VERSION, (
        f"the tree pins {DONSETCH_PINNED_VERSION}, and the deployed "
        f"server the snapshot measured says {deployed}. The snapshot has "
        "to be re-measured when the deployment moves, or it describes a "
        "server that is no longer there.")


def test_the_deployed_schemas_are_the_pinned_ones():
    """The pin and the running server describe the same tools.

    Without this, the two checks above could hold while describing
    different servers: the pinned fixture could have drifted from the
    deployment, and the bot would be caught in the middle -- checked
    against a schema nobody serves. Measured on the production host,
    2026-12-03: the four schemas agree parameter for parameter.
    """
    for tool in TOOLS:
        pinned = _pinned_schema(tool)
        deployed = _prod_schema(tool)
        assert sorted(pinned["properties"]) == sorted(deployed["properties"]), (
            f"{tool}: the pin declares {sorted(pinned['properties'])}, the "
            f"deployed server {sorted(deployed['properties'])}. The pin has "
            "to move, or the deployment has to come back to it.")


def test_every_parameter_the_bot_offers_is_described():
    """A parameter with no description is a parameter the model guesses at.

    The server's own schemas describe every parameter, and the bot's
    did not: `web_crawl` had two parameters and neither said what it
    did. Now that the schema covers the server's, the DESCRIPTIONS are
    what turn a name into an action -- and a name the model has to
    guess is a call it will not make.
    """
    for tool in TOOLS:
        for name, spec in _bot_parameters(tool)["properties"].items():
            description = str(spec.get("description", "")).strip()
            assert description, (
                f"{tool}.{name} has no description: the model is shown a "
                "name it cannot act on.")


def test_the_description_names_what_the_model_can_now_ask_for():
    """A schema the model is not told about is dead weight.

    The parameters exist; what makes them useful is the model knowing
    when to reach for them. So the description has to name them.
    """
    named = {
        "web_search": ("intent", "query_variants", "lang", "read",
                       "contact_sheet"),
        "web_fetch": ("must_contain", "focus", "toc", "section", "offset"),
        "web_crawl": ("mode", "resume", "job", "handle"),
        "web_screenshot": ("full_page", "wait_ms"),
    }
    for tool, names in named.items():
        description = _bot_function(tool)["description"]
        for name in names:
            assert name in description, (
                f"the {tool} description never mentions {name}: the "
                "parameter is in the schema, but the model is not told "
                "what it is for, so it never sends one.")


def test_a_crawl_can_be_continued_without_a_url():
    """The dead end the model described, gone.

    The server's crawl takes `resume` (an opaque token from a stopped
    crawl), `job` and `handle` -- and it requires NO url, because a
    continued crawl does not have one. The bot's crawl required `url`,
    so the model could not continue anything: it had no way to send a
    resume token, and the schema told it a url was mandatory. That is
    what the model wrote about in the chat on 2026-12-02: "crawl is a
    dead end, I can only start a new seed".
    """
    bot = _bot_parameters("web_crawl")
    server = _pinned_schema("web_crawl")
    assert not bot.get("required"), (
        f"the bot's crawl still requires {bot.get('required')}: a "
        "continued crawl has no url, and a required url makes every "
        "continuation impossible")
    assert not server.get("required"), (
        "the pinned server's crawl requires a url -- the server changed, "
        "and this check has to follow it")
    for name in ("resume", "job", "handle"):
        assert name in bot["properties"], (
            f"the bot's crawl has no {name}: a stopped crawl cannot be "
            "continued, and a stored job cannot be read")
        assert name in server["properties"], (
            f"the pinned server's crawl has no {name} -- the server "
            "changed, and this check has to follow it")


def test_the_arguments_reach_the_server_unchanged():
    """The hop between the schema and the call must not eat anything.

    The bot's client hands the model's arguments to the server as they
    came. If the client filtered them down to the parameters it used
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


def test_the_tools_are_functions_the_engine_can_take():
    """The shape itself: a function definition with an object schema.

    Small, and it is the shape the engine's `tools` array is read in --
    a malformed definition is a tool the model never sees.
    """
    for tool in TOOLS:
        entry = _bot_tool(tool)
        assert entry.get("type") == "function", (
            f"{tool} is not a function definition: {entry.get('type')!r}")
        parameters = entry["function"]["parameters"]
        assert parameters.get("type") == "object", (
            f"{tool}: the parameters are not an object schema")
        assert parameters.get("properties"), (
            f"{tool}: the schema has no properties -- the model would be "
            "shown a tool it cannot fill in")
