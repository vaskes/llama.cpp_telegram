"""Tool registry for the LLM call. TECH-DEBT #3, Block B2.

fetch_tools_from_llama and _bash_command_tool_enabled, moved verbatim.

The cache moved with the function. _TOOLS_CACHE was imported from config
by call_llama and by dispatch, but neither ever read its own binding --
dispatch imports it on line 63 and never uses it. So rebinding it here
changes nothing observable; leaving a dead `from config import
_TOOLS_CACHE` behind would have been the confusing option.

Both names are re-exported by call_llama: dispatch.py imports
fetch_tools_from_llama from there, and tests/test_t39_integration.py
calls call_llama._bash_command_tool_enabled() directly.
"""
import asyncio
from urllib.parse import urlparse, urlunparse

import httpx

import mcp_registry
from config import DISABLED_TOOLS
from llm_endpoint import active_url, engine_get
from logconf import get_logger

log = get_logger(__name__)

# The cache this module owns. Used to be config._TOOLS_CACHE, imported
# into call_llama and read there; nobody outside the function read it.
_TOOLS_CACHE = None

#: The engines that answered 404 on /tools, by origin.
#:
#: A 404 is an ANSWER: the engine is there and does not serve that
#: endpoint. The retry loop used to treat it as a failure and sleep
#: 1+2+4 seconds -- seven seconds of the user's wait, on EVERY turn,
#: for a request whose answer cannot change. Measured on the production
#: host on 2026-12-02: the engine was asked three times per turn, and
#: the answer was the same every time.
#:
#: The memory is per ENGINE, not global: an engine that moves is a
#: different origin, and a different origin is asked again.
_NO_TOOLS_ENDPOINTS: set[str] = set()


def _origin(url: str) -> str:
    """Which engine a URL points at: the scheme and the host, no path.

    The port is part of the host, so two engines on one machine are two
    origins -- which is the point: the memory says "this engine does
    not serve /tools", not "no engine serves /tools".
    """
    parsed = urlparse(url or "")
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))


def _bash_command_tool_enabled() -> bool:
    """True iff the bash_command tool should be advertised to
    llama-server in this run. Gated by:
      - LLAMABOT_DEPLOYMENT_PROFILE=personal
      - AGENT_STACK_TOKEN is set (non-empty)
    See telegram-bot/personal_tools/bash_command.py for the
    single source of truth on this check; this wrapper is just
    a try/except so a missing module (very old deploys) doesn't
    take the whole bot down.
    """
    try:
        from personal_tools import bash_command as _bc
    except Exception:
        return False
    return _bc.is_enabled_for_active_profile()


def merge_tools(engine_tools: list, bot_tools: list) -> list:
    """The bot's list is the whole truth about what the model may call.

    llama-server has tools of its own: its built-ins (read_file,
    exec_shell_command, ...) and whatever MCP servers IT was configured
    with. Two of those facts are traps, and both were measured on the
    live engine on 2026-10-27:

      * a built-in the bot cannot execute is a tool the model may call
        and the bot must refuse. The engine advertised
        `exec_shell_command`; the bot soft-rejected it; the model had
        spent a turn for nothing, and a shell on the engine's host is
        not something to offer in the first place;
      * the same name from two sources is TWO definitions of one name.
        The engine's `donsetch_web_search` offered `intent` and
        `deadline_ms`; the bot's offered `query` and `max_results`.
        The model saw two schemas for one tool and could send
        arguments that one of them did not have.

    So an engine tool is kept only when the bot can execute it AND the
    bot does not define it itself.
    """
    from tool_isolation import known_tool_names
    known = known_tool_names()
    bot_names = {t.get("function", {}).get("name") for t in bot_tools}
    kept = [t for t in engine_tools
            if t.get("function", {}).get("name") in known
            and t.get("function", {}).get("name") not in bot_names]
    return kept + list(bot_tools)


async def fetch_tools_from_llama():
    """Получить список tools с llama-server и отфильтровать доступные.

    Cold-start retry: llama-server may take a few seconds after `docker
    compose up` to bind the /tools endpoint. Three attempts with 1s/2s/4s
    backoff before giving up. Caches the result so we only fetch once.

    A 404 is NOT that case. A 404 says the engine does not serve
    /tools at all, and it says it once: the answer cannot change, so
    the retry only bought seven seconds of the user's wait on every
    single turn (measured on production, 2026-12-02). The engine is
    remembered, and the next turn does not ask it at all.
    """
    global _TOOLS_CACHE
    if _TOOLS_CACHE is not None:
        return _TOOLS_CACHE
    engine = _origin(active_url())
    if engine and engine in _NO_TOOLS_ENDPOINTS:
        log.info(f"[tools] {engine} does not serve /tools (already known) "
                 "-- the bot's own tools are the list")
        return []
    last_err = None
    for attempt, backoff in enumerate((1.0, 2.0, 4.0), start=1):
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                # v0.10.2 (Qwen wave-3): robust URL construction.
                # Old LLAMA_URL.replace('/v1', '') broke on trailing
                # slashes, multiple /v1, or non-/v1 paths. The endpoint
                # is now the one the bot is using right now, and the
                # failover inside engine_get means a dead engine is not
                # the end of the story: the other endpoint is asked.
                r = await engine_get(client, "/tools", at_server_root=True)
                all_tools = r.json()
            openai_tools = []
            for t in all_tools:
                name = t.get('tool', '')
                if name in DISABLED_TOOLS:
                    continue
                defn = t.get('definition', {}).get('function', {})
                if not defn:
                    continue
                openai_tools.append({
                    'type': 'function',
                    'function': {
                        'name': defn.get('name', name),
                        'description': defn.get('description', '')[:1500],
                        'parameters': defn.get('parameters', {'type': 'object', 'properties': {}}),
                    }
                })
            _TOOLS_CACHE = openai_tools
            log.info(f"[tools] loaded {len(openai_tools)} enabled tools (from {len(all_tools)} total) on attempt {attempt}")
            return openai_tools
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                # The engine answered: it does not serve /tools. Asking
                # again cannot change the answer, and the backoff was
                # the user's wait -- seven seconds, every turn.
                _NO_TOOLS_ENDPOINTS.add(_origin(str(e.request.url)))
                log.info(f"[tools] {e.request.url} answered 404 -- this "
                         "engine does not serve /tools; the bot's own "
                         "tools are the list")
                return []
            last_err = e
            log.info(f"[tools] attempt {attempt}/3 failed: {type(e).__name__}: {e}")
            if attempt < 3:
                await asyncio.sleep(backoff)
        except Exception as e:
            last_err = e
            log.info(f"[tools] attempt {attempt}/3 failed: {type(e).__name__}: {e}")
            if attempt < 3:
                await asyncio.sleep(backoff)
    log.info(f"[tools] giving up after 3 attempts, last error: {last_err}")
    return []


#: The four web tools, as the model is shown them.
#:
#: They live in a constant, and not inline in the builder, because the
#: description is a CLAIM about the server's interface: the search
#: result carries a handle, the fetch takes one. A claim that cannot be
#: read cannot be checked -- and the version of this text that said
#: "Returns titles + snippets + URLs" is what cost a production turn
#: fifteen guessed URLs (2026-10-28).
#:
#: The PARAMETERS are a claim of the same kind, and a stricter one: the
#: server rejects an argument it does not declare (additionalProperties:
#: false), so a parameter the model sends but the server does not know is
#: a rejected call. And a parameter the server has and the model cannot
#: see is a capability nobody ever uses -- the model does not know the
#: vertical exists, so it never asks for it.
#: `tests/test_web_tools_schema.py` holds both ends of that claim: the
#: pinned server's own schema, and the deployed server's, measured.
DONSETCH_WEB_TOOL_DEFS: list = [
    {
        'type': 'function',
        'function': {
            'name': 'donsetch_web_search',
            'description': 'Web search: aggregated results from 10+ keyless engines (DuckDuckGo, Brave, Startpage, etc.), reranked. Use when the user asks about news, current events, prices, technical docs, anything requiring fresh data. Each result comes back as a compact HANDLE (e.g. S7wfjEZlQ) plus its title, its domain and a snippet. The HANDLE is how you read the page: pass it to donsetch_web_fetch as "@S7wfjEZlQ" (the bare handle works too). Do NOT invent a URL from the title: the paths are unguessable, a guessed URL 404s, and a run of guesses burns the turn. If the first wording misses, send up to two query_variants -- other wordings of the same question, searched in parallel -- and set intent when you know the kind of source you need: code (a library, an API, an error message), news, paper, entity (a person, a product, a place), image (ranked image URLs -- add contact_sheet for a PNG grid of the top hits), or web for the general web. Set lang when the question is not in English, and read when the snippets are too thin to choose between the results.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'query': {'type': 'string', 'description': 'Search query, e.g. "bitcoin price today"'},
                    'query_variants': {
                        'type': 'array',
                        'items': {'type': 'string'},
                        'maxItems': 2,
                        'description': 'Up to two OTHER wordings of the SAME question, searched in parallel and returned as separate result sets. Keep the entities and the hard constraints, change the vocabulary, the terminology or the language. Use it when the question is ambiguous, hard to recall, or phrased in a language the first wording is not. Omit it when one wording is enough.',
                    },
                    'max_results': {'type': 'integer', 'description': 'Max results to return (default 7, max 12). Use only when default is insufficient.'},
                    'deadline_ms': {'type': 'integer', 'description': 'Hard time budget in ms for the whole call (500-600000). Per-backend timeouts stay below it; on expiry the server says so instead of hanging. Raise it only for a broad or slow question.'},
                    'intent': {
                        'type': 'string',
                        'enum': ['auto', 'web', 'code', 'paper', 'news', 'entity', 'image'],
                        'description': 'Which kind of source to search. auto (default) reads the query and picks. code adds GitHub, Hacker News, StackExchange and MDN -- use it for a library, an API, a runtime error. paper adds the academic sources. news adds the news wires and the recent windows. entity adds Wikipedia -- use it for a person, a product, a place. image is explicit-only (Bing Images, DuckDuckGo Images, Wikimedia Commons) and returns ranked image URLs -- pair it with contact_sheet for a PNG grid. web is the general web only.',
                    },
                    'lang': {
                        'type': 'string',
                        'description': "BCP-47 language tag for the answer language (en, uk, ne, pt-BR). A region subtag is the only way to select a market. Use it when the question is not in English; omit it for the English default.",
                    },
                    'read': {
                        'type': 'integer',
                        'description': "Read the top N results (max 3, default 0) inside the call's deadline: their snippets become the page's own passage for the query, and a follow-up web_fetch of them is served warm. Use it when the snippets are too thin to choose.",
                    },
                    'contact_sheet': {
                        'type': 'boolean',
                        'description': "With intent=\"image\", fetch the top thumbnails (SSRF-guarded) and return an inline rank-badged 3-column contact-sheet PNG. The picture arrives as a marker (its type and its size), not as something you can look at -- so use it to shortlist candidates, not to judge the picture itself.",
                    },
                },
                'required': ['query']
            }
        }
    },
    {
        'type': 'function',
        'function': {
            'name': 'donsetch_web_fetch',
            'description': 'Read one page (or up to 12 at once) as clean markdown. Use after web_search to read a specific page. The "url" argument takes the HANDLE the search returned (with or without a leading @) or an http(s) URL; prefer the handle, it is the exact page the search found. Returns title, body text, and source URL. The VIEWS are the cheap way to read: must_contain (is this phrase there?), focus (the passages that answer this question), toc (the outline), section (one part of it), since_last (what changed since my last read). A cut-off answer ends with next_offset -- send it back as offset to continue the same read. Omit the views when you want the whole page.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'url': {
                        'anyOf': [
                            {'type': 'string'},
                            {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 12},
                        ],
                        'description': 'An http(s) URL, or a handle from web_search ("@S7wfjEZlQ" or "S7wfjEZlQ"). An array of up to 12 reads them in parallel with the same view.',
                    },
                    'max_chars': {'type': 'integer', 'description': 'Most characters returned (default 16000, about 4 per token). A longer result ends with next_offset; for an array of urls it is the total for the batch (default 48000).'},
                    'must_contain': {
                        'anyOf': [
                            {'type': 'string'},
                            {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 8},
                        ],
                        'description': 'Presence check: a phrase (case, spacing and emphasis ignored), a /regex/, or up to 8 of them. Answers with the verdict (match / partial / no_match), the section ids and the excerpts -- about 60 tokens instead of the page.',
                    },
                    'focus': {'type': 'string', 'description': 'A question or keywords: only the passages that answer it, best first, under their section path, naming the query words the page lacks. A miss returns the outline instead.'},
                    'toc': {'type': 'boolean', 'description': 'Return the heading outline: [sN] ids with sizes, no body. With section, that part\'s outline only.'},
                    'section': {'type': 'string', 'description': 'One part of the page: an sN id from the toc, or the heading text (exact match first, else the first heading containing it). Includes subsections; no match returns the outline.'},
                    'offset': {'type': 'integer', 'description': 'Continue a cut-off response: pass its next_offset back with the same url and the same view arguments.'},
                    'since_last': {'type': 'boolean', 'description': 'Change check against your previous read of this url: an unchanged line, or only the changed sections. Not with the view arguments.'},
                    'links': {
                        'anyOf': [
                            {'type': 'boolean'},
                            {'type': 'string', 'enum': ['urls', 'handles']},
                        ],
                        'description': 'Keep the links: true or "urls" for the real URLs, "handles" for short handles (about half the tokens, usable as a url). Off by default: anchor text only, about 30% fewer tokens.',
                    },
                    'tier2': {'type': 'string', 'enum': ['auto', 'force', 'off'], 'description': 'Browser render: auto (only for a wall or an empty shell), force, or off (local only).'},
                    'image_text': {'type': 'boolean', 'description': "OCR the first 4 content images into an image-text section that every view searches. Slower; use it only when the evidence is in an image."},
                    'transcript': {
                        'anyOf': [{'type': 'boolean'}, {'type': 'string'}],
                        'description': 'YouTube videos: append the timestamped transcript (true, or a language code like "es"). Off by default to save tokens; the views search it.',
                    },
                    'lang': {'type': 'string', 'description': 'Explicit BCP-47 locale for the page (e.g. "en-US", "de-DE").'},
                    'deadline_ms': {'type': 'integer', 'description': 'Hard time limit in ms for the call (500-600000). On expiry the server says so instead of hanging. Per URL in a batch.'},
                },
                'required': ['url']
            }
        }
    },
    {
        'type': 'function',
        'function': {
            'name': 'donsetch_web_crawl',
            'description': 'Read many pages of ONE site as a site model, a plan, or a bounded crawl. Use it when you need breadth (all the docs, all the products, one subject across many pages) -- it is slower than fetch. mode picks the operation: full (default) plans and runs the crawl and returns a digest; map returns the site model (sections, page families, counts) without reading a page; plan returns the pages to fetch first, each with a reason; run executes a plan you were shown; get reads what a job or a pN handle stored; diff reports what changed; sites lists the known sites; forget drops a site dossier. A crawl that was stopped gives you a resume token -- send it as "resume" (without url) to continue the saved progress, never invent or change it. The result carries pN handles; read one page with web_fetch.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'url': {'type': 'string', 'description': 'The seed http(s) URL to crawl from. Omit it when you continue with resume, or when you read a stored job.'},
                    'mode': {
                        'type': 'string',
                        'enum': ['full', 'map', 'plan', 'run', 'get', 'diff', 'sites', 'forget'],
                        'description': 'The operation: full (default) plans and executes the crawl; map returns the site model without reading a page; plan returns the pages to fetch first; run executes a plan; get reads a stored job or page; diff reports what changed; sites lists known sites; forget drops a dossier.',
                    },
                    'focus': {'type': 'string', 'description': 'Topic or question for picking the relevant pages and passages. Set it when the request targets one subject; omit it only when the whole site is relevant.'},
                    'max_pages': {'type': 'integer', 'description': 'Max pages to fetch and extract (default 10, cap 200). In plan mode: how many pages to plan.'},
                    'max_depth': {'type': 'integer', 'description': 'Max link depth from the seed (default 2). 0 = the seed page only.'},
                    'per_page_max': {'type': 'integer', 'description': 'Max markdown chars per page (default 8000, range 1-40000).'},
                    'max_total_chars': {'type': 'integer', 'description': 'Total extracted-char budget across all pages (default 60000, range 1-500000).'},
                    'map_limit': {'type': 'integer', 'description': 'Max URLs in the map flat list (default 120). The model still covers the whole inventory; a capped list is incomplete.'},
                    'include_paths': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Path globs to include (e.g. ["/docs/*"]). Empty = all.'},
                    'exclude_paths': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Path globs to exclude (e.g. ["*/tags/*", "*/archive/*"]).'},
                    'same_host': {'type': 'boolean', 'description': 'Stay on the seed host (default true). false = follow the cross-domain links too.'},
                    'respect_robots': {'type': 'boolean', 'description': 'Obey robots.txt Disallow and crawl-delay (default true).'},
                    'deadline_s': {'type': 'integer', 'description': 'Hard crawl deadline in seconds (default 120, range 1-600). Partial results come back after it.'},
                    'dataset': {'type': 'boolean', 'description': 'Dataset mode: return JSON Lines (one JSON object per page) instead of markdown.'},
                    'explain': {'type': 'boolean', 'description': 'Plan mode: include the bounded candidate table that shows why each page family was chosen, reserved or left out.'},
                    'since_last': {'type': 'boolean', 'description': 'Re-fetch the pages and return only the new or changed source fingerprints. Prior crawls or fetches supply the per-URL baselines. Saves output, not the requests.'},
                    'refresh': {'type': 'boolean', 'description': 'Diff mode: revalidate the inventory now. Otherwise the warm dossier may answer within its TTL.'},
                    'resume': {'type': 'string', 'description': 'Opaque token returned by a stopped crawl. Send it instead of url to continue the saved progress; do not invent or alter it. A new crawl needs url and omits resume.'},
                    'job': {'type': 'string', 'description': 'Get mode: the job id. Omit it for the newest job.'},
                    'handle': {'type': 'string', 'description': 'Get mode: a pN handle from a run digest, or job:pN.'},
                    'offset': {'type': 'integer', 'description': 'Get mode: continue at this byte offset.'},
                    'section': {'type': 'string', 'description': 'Get mode: one heading section of the stored page.'},
                    'host': {'type': 'string', 'description': 'Forget mode: the host or URL whose dossier is removed.'},
                },
                'required': []
            }
        }
    },
    {
        'type': 'function',
        'function': {
            'name': 'donsetch_web_screenshot',
            'description': 'Capture a URL as a rendered PNG (headless browser). Use when you need to SEE a page -- the layout, a chart, a form -- rather than read its text. full_page captures the whole page height instead of the viewport, wait_ms waits a little longer after the load. The picture arrives as a marker (its type and its size), so say what is on it in your answer.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'url': {'type': 'string', 'description': 'The http(s) URL to capture.'},
                    'full_page': {'type': 'boolean', 'description': 'Capture the full page height, not just the viewport.'},
                    'wait_ms': {'type': 'integer', 'description': 'Extra milliseconds to wait after load, max 5000.'},
                    'deadline_ms': {'type': 'integer', 'description': 'Hard time budget in ms (500-600000, default 60000). On expiry the server says so instead of hanging.'},
                },
                'required': ['url']
            }
        }
    },
]


def file_door_names(tool_defs: list[dict],
                    chat_id=None) -> tuple[str, ...]:
    """The file doors this turn's tool list actually carries.

    Two questions, and the answer is their INTERSECTION: the registry
    knows which imported tool is the side-car's file door, and the tool
    list knows which of the imported tools this chat is shown. A name
    that is in only one of them is not a door this turn -- the model
    would be told about a tool it cannot call, and a name it cannot
    call is a name it invents.

    Sorted, and therefore stable from turn to turn: the section that
    names these doors lives in the system prompt, and the beginning of
    the prompt must not move (CODEBOOK 3.17).
    """
    shown = {t.get("function", {}).get("name") for t in tool_defs}
    return tuple(
        name for name in
        mcp_registry.get_registry().file_door_public_names(chat_id)
        if name in shown
    )


async def build_tool_defs(*, bot, chat_id, chat_type) -> list[dict]:
    """The tools the model is shown this turn.

    Two classes of tools in one list. The NATIVE ones are the bot's
    own: Telegram, the shell, the bot's own record of the chat. The
    IMPORTED ones are whatever the MCP servers offer -- discovered,
    not declared, and named `<server>_<tool>`. The model calls both
    the same way; the bot does not treat them the same way, and the
    difference is in the names, the dispatch and the policy.

    This lives here, and not inside call_llama, because it is the one
    place that decides what the model may call -- and because a list
    that is built inline cannot be tested without driving a whole
    model call.

    NO PER-TURN ARGUMENTS, and that is deliberate. The engine renders
    the tools block before the system message and the whole history, so
    a tool definition that changes from turn to turn changes the
    beginning of the prompt and the engine's prefix cache never matches:
    measured on the production engine on 2026-11-01, `reused 0` on every
    turn and the whole 20 552-token prompt re-read (41.3 s), against
    `reused 19 826` and 1.1 s for an unchanged body. The ids of the
    turn travel in the turn context block at the end of the user's
    message instead (llm_delete.turn_context_block).
    """
    engine_tools = await fetch_tools_from_llama()
    # Add our bot-side tool implementations (donsetch_web_*).
    # donsetch_web_* talk directly to
    # donsetch-http at 127.0.0.1:8765/mcp. We do NOT rely on llama.cpp's
    # own MCP integration — that path has been broken (playwright works
    # but donsetch doesn't load, see llama.cpp #13845 or similar). Adding
    # the tools here means the model can call them via tool_calls and we
    # dispatch in this Python process.
    bot_side_tool_defs = list(DONSETCH_WEB_TOOL_DEFS) + [
        {
            'type': 'function',
            'function': {
                'name': 'react_to_message',
                'description': (
                    'Set a single-emoji Telegram reaction on a message in the current chat. '
                    'Use this when the user explicitly asks for a reaction ("поставь 👍 на моё сообщение", '
                    '"react to his question with 🤔"), or when you want to acknowledge a message non-verbally. '
                    'Standard Telegram reaction set (use these — other emojis may be rejected by the API): '
                    '👍 👏 ❤️ 🔥 (positive), 😐 🤔 (neutral), 😢 😡 🤮 💩 (negative). '
                    'If message_id is omitted, the bot reacts to the most recent human message in the active thread '
                    '(the one that triggered this turn), which is what you usually want. '
                    'Not available in rating mode (rating mode uses a hardcoded reaction path).'
                ),
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'emoji': {
                            'type': 'string',
                            'description': 'A single emoji. Standard set: 👍 👏 ❤️ 🔥 😐 🤔 😢 😡 🤮 💩.',
                        },
                        'message_id': {
                            'type': 'integer',
                            'description': 'Optional. Telegram message_id of the target message in the current chat. If omitted, reacts to the most recent human message in this thread (the default you usually want).',
                        },
                    },
                    'required': ['emoji']
                }
            }
        },
    ]
    # T39: append the bash_command tool def ONLY when personal profile
    # is active AND the sandbox side-car token is configured. In any
    # other case (public, or personal without token) the LLM never
    # sees the tool at all, so it cannot reach for it.
    if _bash_command_tool_enabled():
        # T57 #D7 (Mavis wave-5): the bash_command tool def
        # is now imported from personal_tools at dispatch time
        # (T52 #M5 was a "claimed" dedup that left two divergent
        # dicts; the actual import happens lazily here). The
        # dispatch function in call_llama never constructs the
        # def directly; the single source of truth is in
        # personal_tools/bash_command.py.
        from personal_tools.bash_command import BASH_COMMAND_TOOL_DEF
        bot_side_tool_defs.append(BASH_COMMAND_TOOL_DEF)
        # send_file reads from the same sandbox, so it is advertised
        # under the same condition: no sandbox, no way to send a file
        # out of it. (2026-10-24: the operator asked for a binary file
        # and the bytes had no way to travel -- the model's text was
        # the only channel.)
        from llm_sendfile import send_file_tool_def
        bot_side_tool_defs.append(send_file_tool_def())
    # delete_messages removes messages from the chat itself, so it does
    # not need the sandbox. It is advertised only where the bot may
    # actually delete something: in a private chat it owns the
    # conversation, and in a group or a channel Telegram only lets an
    # administrator delete other people's messages. The check is
    # Telegram's and it costs an API call, so it is cached for five
    # minutes (llm_delete.bot_may_delete).
    if bot is not None and chat_id is not None:
        from llm_delete import bot_may_delete, delete_messages_tool_def
        rights = await bot_may_delete(bot, chat_id, chat_type)
        if rights.allowed:
            # No arguments: the description of this tool is STATIC, so the
            # tools block is the same bytes on every turn and the engine's
            # prefix cache can match. The turn's ids travel in the turn
            # context block at the end of the user's message instead
            # (llm_delete.turn_context_block). Passing them here is what
            # used to make every prompt different.
            bot_side_tool_defs.append(delete_messages_tool_def())
    # search_messages reads the bot's own record of the chat, so it needs
    # neither the sandbox nor any Telegram rights: the record is there in
    # every chat, and it is the only place a message said hours ago
    # survives with its id attached (the Bot API cannot list a chat's
    # messages). It is advertised always -- a search that finds nothing
    # says so, and the model has to be able to look before it answers.
    from llm_history import search_messages_tool_def
    bot_side_tool_defs.append(search_messages_tool_def())
    # The imported half: the tools the MCP servers offer. Discovered,
    # not declared -- the registry asks the servers what they have,
    # so a server that is down contributes nothing instead of taking
    # the bot down with it.
    imported_defs = await mcp_registry.get_registry().ensure_ready(chat_id)
    bot_side_tool_defs.extend(imported_defs)
    return merge_tools(engine_tools, bot_side_tool_defs)
