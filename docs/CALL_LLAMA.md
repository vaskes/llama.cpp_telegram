# `call_llama` and friends — design notes for code review

This document explains **what** is in the `call_llama` path, **why** each piece is
the way it is, and **what** failure modes we hit that led to the
current shape. It is intentionally opinionated: where a design choice
was forced by a specific incident, the incident is named.

> **Freshness.** The four stop conditions below (§3), the tool-intent
> detector (§2), the `ensure_ascii` mutation (§6) and the MIME table (§5)
> were re-checked against the tree. The section title used to say
> "abort ladder", which was wrong: the guards are not ordered by cost.
> (§2), the `ensure_ascii` mutation (§6) and the MIME table (§5) were
> re-checked against the tree and still match. The signature (§1), the
> handler table (§8), the persistence note (§9) and the schema (§11) did
> not, and were corrected on 2026-10-21. If you find another section that
> disagrees with the code, believe the code and fix it here --
> `tests/test_docs_call_llama_freshness.py` pins the parts that have
> already bitten someone.

If you are doing a code review, the recommended order is:
1. The **two branches** of `call_llama` (streaming vs non-streaming).
2. The **tool-intent detector** (`_detect_tool_intent` + `_TOOL_KEYWORDS`).
3. The **stop conditions** (`max_iter`, identical-call, wall-clock,
   hallucination) -- see §3 for the real order, which is not cost-ordered.
4. The **polling loop** at the bottom of the file (PTB 21.0 workaround).
5. **Image MIME detection** in `handle_photo`.
6. **Config block** + auto-discover.
7. The four `handle_*` dispatchers.

Everything else (whitelist, IPv4 patch, disabled tools) is already
documented in [ARCHITECTURE.md](ARCHITECTURE.md) and [SECURITY.md](SECURITY.md).

---

## 1. `call_llama` — two completely different code paths

The function signature is:

```python
async def call_llama(
    messages,
    max_tokens=limits.MAX_TOKENS_CALL_LLAMA_DEFAULT,
    user_text="",
    thinking_msg=None,
    use_stream=True,
    shutdown_event=None,      # falls back to config.SHUTDOWN_EVENT
    rating_active=False,      # tool loop only when the rating is enabled
    abort_event=None,         # per-update cancel, owned by the caller
    bot=None,                 # needed by tools that call Telegram
    chat_id=None,
    current_message_id=None,
    *,
    chat_type: str,           # keyword-only and REQUIRED -- see below
    silent: bool = False,     # T65.1: answer another human, say nothing
    reply_to_message_id=None, # the message the user replied to, for delete_messages
)
```

`chat_type` is keyword-only with no default, and raises immediately when
missing. It is required because a caller that forgets it would otherwise
enable `bash_command` in a context that should be locked down (T52 #H1,
T53 #R4). The T52 commit wired `chat_type` through four handlers and
forgot it in the signature, and that shipped. If you are adding a
parameter, add it here too --
tests/test_docs_call_llama_freshness.py fails when this block and the
real signature disagree.

Internally it splits into two **disjoint** code paths. They share the
function signature and the return contract (string), but inside they
have **nothing** in common.

### 1.1 `use_stream=True` (default — text chat, voice, document)

Streaming SSE from llama-server, full tool-calling loop, live
`push_thinking` updates to Telegram. This is the path that does
the real work.

What it does, per iteration:
1. Build `req_body` (system + messages + optional tools).
2. `client.stream("POST", ...)` — `httpx` SSE iterator.
3. Accumulate `reasoning_buf`, `content_buf`, and `tool_calls_buf`
   (the last keyed by `index` from the tool-call delta).
4. Every ~5 s, push the accumulated reasoning tail to a Telegram
   message via `push_thinking(reasoning, force=False)`. The final
   iteration calls `force=True` so the last chunk lands.
5. When the stream ends, build the assistant `msg` object and the
   `tool_calls` list, decide what to do:
   - if `tool_calls` and `req_tools` → execute, append `tool` role
     messages, `continue` to the next iteration.
   - if `tool_calls` and `req_tools is None` → **hallucination abort**
     (see §3.4).
   - if no `tool_calls` → return `content_buf` (or reasoning tail if
     content is empty).
6. Outer guard: `max_iter=15`, `wall_clock_budget=7200s`,
   `identical_call_detector`, `last_empty>=3` hard-abort.

### 1.2 `use_stream=False` (vision — `handle_photo`)

A **single** `httpx.post()`, `r.json()`, return content. No tool
loop, no reasoning streaming, no stop conditions.

This is not laziness. The streaming path on a vision payload was
**hanging** in production: `iter=1`, `iter=2`, `iter=3`, ... would
start, but the `finish=...` log line was never printed, the bot
returned "exceeded tool-calling iteration limit" after 15 iterations,
and we could not localize the raise (the inner `except` did not
fire either — the `for iteration in range(max_iter)` loop just kept
spinning past the line that should have logged the result).

**Possible cause (unconfirmed):** `data["choices"][0]["message"]` may
have a non-dict shape when an `mmproj` multimodal payload is in play,
or the accumulated `accumulated_reasoning += reasoning_buf` line
got a non-string somewhere. We did not bisect it because:

- vision tasks do not use the tool-calling loop in practice
- a simpler code path is easier to reason about
- the loss of features (no tool loop, no live reasoning updates) on
  vision tasks is acceptable — the user mostly sends photos with
  short captions and expects a one-shot answer

**When this changes:** if someone wants tool calling on vision
("OCR this screenshot and then search for …"), revisit the streaming
path and add a proper `try/except` around the `data["choices"]` block
with `traceback.print_exc()` and a clean return.

### 1.3 Why the split is at the `use_stream` parameter, not at a higher level

The split is **inside** `call_llama` so that `handle_photo`,
`handle_voice`, `handle_document`, `handle_text` all share the same
return contract and the same conversation-state machinery. If we
ever fix the streaming path for vision, the change is local to
`call_llama` and the callers do not move.

---

## 2. Tool-intent detector — only pass `tools` when the user wants them

```python
req_tools = all_tools if _detect_tool_intent(user_text) else None
```

`all_tools` is the list fetched once from `GET /tools` on llama-server
(filtered through `DISABLED_TOOLS`).

`_detect_tool_intent(text)` does a **substring** match against
`_TOOL_KEYWORDS` — Russian and English, weather/web/search vocabulary.

### 2.1 Why this exists

Two reasons, in order of importance:

1. **Without this, the model hallucinates tool calls.** On a prompt
   like "проверь математику" (check the math) with `tools=[]`
   in the request, Ornith-1.5 would emit `tool_calls` to a non-existent
   function and refuse to produce content. The output came back as
   empty `content` and a `tool_calls` field pointing at nothing.
   That was the "exceeded tool-calling iteration limit" symptom from
   §1.2, but for **text**, not vision.

2. **Latency.** Tool definitions in the system prompt are a few
   hundred tokens. Skipping them saves time and, more importantly,
   keeps the model focused on the actual question.

### 2.2 What the keywords look like

```python
_TOOL_KEYWORDS = [
    # weather
    'погод', 'температур', 'осадк',
    # web search
    'найди в интернет', 'найди в сети', 'погугли', 'загугли',
    'поищи в гугл', 'поищи в интернет', 'search the web',
    'web search', 'news about', 'latest on',
    # fetch / screenshot
    'открой сайт', 'скриншот', 'fetch the page', 'screenshot',
]
```

The list is **intentionally narrow**. "проверь" is **not** in it — we
tried, and it caused `req_tools=all_tools` for almost every "проверь
математику" / "проверь что" / "проверь, пожалуйста" message, which
made the model take the wrong branch and never answer.

### 2.3 Failure mode: model still hallucinates tool calls without `tools`

Even with `req_tools=None` and no `tools` field in the body, Ornith
sometimes returns `tool_calls` anyway (it "knows" the format from
training). When that happens, the **hallucination abort** (§3.4)
kicks in: we return `content_buf` if it is non-empty, else the
`reasoning_buf` tail, else a `[bot: empty response, model returned
tool_calls but no tools were sent]` marker.

---

## 3. The four stop conditions — `llm_loop_guard.py`

The streaming path has **four** ways to stop. They are layered, not
alternatives — any one of them is sufficient. All four live in
`LoopGuard.tick` in `llm_loop_guard.py`; the loop body only reads the
outcome and returns.

**They are not a ladder.** An earlier version of this document called
them one, and the name stuck. The evaluation order is fixed and is not
cheapest-first:

| Order | Condition | Source | Returns |
|---|---|---|---|
| 1 | same tool + args as the previous iteration | `llm_loop_guard.py:105` | `Abort` |
| 2 | wall-clock budget exceeded | `llm_loop_guard.py:117` | `Abort` |
| 3 | two empty iterations in a row | `llm_loop_guard.py:140` | `Nudge` |
| 4 | three empty iterations in a row | `llm_loop_guard.py:132` | `Abort` |

Order matters and is not arbitrary. The stuck-call check reads
`prev_calls`, which condition 3's success path rewrites — running it
after the empty-iteration state has been touched would compare against
the wrong thing. Sorting these by cost would change the message the
user sees whenever two of them are true at once, which is exactly the
situation where the message has to be the right one.

`Nudge` is not an abort. It returns a message telling the model to try
something else and the loop continues.

**On the empty counter.** `last_empty` is zeroed by the success path of
condition 3, and the three rejection sites that increment it are then
overwritten by that zeroing whenever the iteration produced a real
result. That looks like a bug and is not — the zero is correct, because
an iteration with a real result is not empty. `tests/test_c3_loop_guard.py`
pins it so a future reader does not "fix" it.

### 3.1 `max_iter=15`

Hard cap on iterations of the for loop. A model that genuinely needs
15 tool calls to answer a single user message is broken; the cap
prevents infinite spirals.

### 3.2 Identical-call detector

```python
if last_tool_signature == current_tool_signature:
    abort()
```

The "signature" is `name + json(arguments, sort_keys=True)`. If the
model calls the same tool with the same args twice in a row, it is
looping, not thinking. Bail.

### 3.3 Wall-clock budget: 7200 s

```python
t0 = time.monotonic()
...
guard = LoopGuard(limits.LOOP_BUDGET_SEC)   # 7200 by default
...
if elapsed > guard.budget_sec:
    abort()
```

A two-hour wall-clock cap. It was raised to two hours on 2026-10-27,
and the reason is in `limits.py`: the sandbox command limit is an hour
(`AGENT_EXEC_TIMEOUT=3600` in the production deployment), and a turn
whose budget is not longer than the command it runs loses the answer --
the guard aborts the turn the moment the command returns, and the user
gets "time budget exceeded" instead of the answer.

### 3.4 Hallucination abort

```python
if tool_calls and req_tools is None:
    print("[abort] model returned tool_calls but req_tools is None")
    return content_buf or reasoning_tail or "[bot: empty response]"
```

This is the **fourth** guard, the newest, and the most specific. It
exists because the keyword detector (§2) is not perfect: there are
prompts that the model decides need tools even when the user did
not ask for any. Without this guard, the loop would run 15 times,
then die at the `max_iter` cap with a confusing error message.

### 3.5 `last_empty>=3` hard abort

`LoopGuard.tick` owns the counter. Two thresholds, not one:

- **2 empty iterations** → `Nudge`: the model is told to try something
  else and the loop continues.
- **3 empty iterations** → `Abort`: something is structurally wrong
  (template mismatch, an image the server did not parse). Bail.

Both are `llm_loop_guard.py:132` and `:140`. The counter lives on the
guard, not as a variable in the loop body, which is why the third
section below no longer shows it.

---

## 4. The polling loop at the bottom of the file

**This is one of two modes, and it is not the one production runs.**
`config.WEBHOOK_MODE` selects: `0` (the config default) takes the
hand-rolled `getUpdates` loop below, `1` serves an aiohttp endpoint on
`WEBHOOK_HOST:WEBHOOK_PORT` (default `0.0.0.0:8443`) behind
nginx/MikroKit. The production container sets `WEBHOOK_MODE=1` and logs
`[main] webhook mode: aiohttp on ...`. An earlier version of this section
implied the loop was the only path; it is a fallback, and it is still
here for forks that do not run nginx in front.

**Why this exists:** python-telegram-bot 21.0's `Application.run_polling()`
keeps a second keep-alive connection open across cycles, and Telegram's
Bot API returns `409 Conflict` ("terminated by other getUpdates request")
roughly every other cycle. We saw this in production: 30 % of cycles
were 409s, the rest succeeded, and there was no pattern in timing.

The fix is to **bypass** `Application.run_polling()` entirely and run
a hand-rolled polling loop:

```python
async with httpx.AsyncClient(
    timeout=httpx.Timeout(35.0, read=35.0),
    limits=httpx.Limits(max_keepalive_connections=0, max_connections=1),
) as client:
    while not shutdown_event.is_set():
        try:
            r = await client.get(f"{TELEGRAM_API}/getUpdates",
                                 params={"timeout": 30, "offset": next_offset})
            for upd in r.json()["result"]:
                next_offset = max(next_offset, upd["update_id"] + 1)
                await _dispatch_update(upd, ...)
        except httpx.HTTPError as e:
            print(f"[poll] {type(e).__name__}: {e}")
            await asyncio.sleep(2)
```

**Key points:**

- `max_keepalive_connections=0` — no pool. Every request opens a new
  TCP connection, sends, and closes. This is the actual fix for the
  409 Conflict: Telegram's Bot API is fine with that, and the bot
  never accumulates an extra idle connection.
- `timeout=35` (5 s over Telegram's `long_polling_timeout=30`) so a
  hung connection surfaces as an exception, not a silent block.
- `offset` is tracked **locally** and bumped past every seen
  `update_id`. We do not rely on PTB's persistence.
- `drop_pending=True` on first iteration drops everything that piled
  up while the bot was down. This is intentional: catching up on
  1000 messages from 3 days ago is a worse user experience than
  starting fresh.

**What we lose:** PTB's built-in retry, exponential backoff, and
webhook support. We do not need any of those for this deployment.

**What we keep:** `Application.process_update(update)` for handlers.
We still build a real `Application` lazily and dispatch into it, so
all the handler code (`handle_text`, `handle_photo`, etc.) is
unmodified PTB 21.0 idioms.

---

## 5. Image MIME detection in `handle_photo`

**The problem:** Telegram photos from Android are **WebP**, not JPEG.
Sending `data:image/jpeg;base64,...` to llama-server triggers:

```
400 invalid_request_error: Failed to load image or audio file
```

**The fix:** sniff the first 8 bytes of the downloaded file and pick
the right MIME:

| Magic bytes           | MIME     |
|-----------------------|----------|
| `\x89PNG\r\n\x1a\n`   | `image/png`    |
| `\xff\xd8\xff`        | `image/jpeg`   |
| `RIFF....WEBP`        | `image/webp`   |
| `GIF87a` / `GIF89a`   | `image/gif`    |
| anything else         | `image/jpeg` (fallback) |

The fallback is JPEG because the older PTB versions sent JPEG for
"photo" messages; if the magic-byte check fails for some reason,
JPEG is the lowest-risk bet (llama-server's mmproj is more permissive
with JPEG than with WebP).

**Why not trust `file.mime_type`?** Telegram's `file.mime_type` field
on the `PhotoSize` object is often missing or wrong. Magic bytes are
authoritative.

---

## 6. The `httpx ensure_ascii=True` mutation bug

**The bug:** `r = await client.post(url, json=req_body, ...)` — but
inside `call_llama` we sometimes call `client.post(url, content=payload_bytes)`
where `payload_bytes = json.dumps(req_body, ensure_ascii=False).encode()`.
A debug `print(f"[debug] req={json.dumps(req_body)}")` would then
**mutate** `req_body` because `ensure_ascii=True` (the default in
`json.dumps`) replaces non-ASCII characters with `\uXXXX` escapes
**in the dict itself**, not in the string representation.

We hit this on Russian captions: the first debug log printed
`"text": "\u043f\u0440\u043e\u0432\u0435\u0440\u044c"`, and the
**same** dict then went into the POST body. The image_url field was
also corrupted in the same call (the `data:` URL ended up with
`\u002f` instead of `/` in places, llama-server rejected it as 400).

**The fix:** never `json.dumps` the live `req_body` for logging. Use
`copy.deepcopy(req_body)` first, or write the bytes to disk **before**
the POST and log from disk.

```python
safe_body = copy.deepcopy(req_body)
print(f"[debug] {json.dumps(safe_body, ensure_ascii=False)[:300]}")
# req_body is untouched
```

---

## 7. Config block + auto-discover

```python
BOT_TOKEN = os.environ['BOT_TOKEN']  # required, no default
LLAMA_URL = os.environ.get('LLAMA_URL', 'http://localhost:8080/v1')
WHISPER_URL = os.environ.get('WHISPER_URL', 'http://localhost:8001')
API_KEY = os.environ.get('API_KEY', 'sk-no-key')  # convention
MODEL = os.environ.get('MODEL', '').strip()
if not MODEL:
    MODEL = _discover_default_model(LLAMA_URL, API_KEY)
```

**Why each default:**

| Variable     | Default                | Why                                                                 |
|--------------|------------------------|---------------------------------------------------------------------|
| `BOT_TOKEN`  | (none, required)        | No token = no bot. Fail fast.                                       |
| `LLAMA_URL`  | `http://localhost:8080/v1` | Standard llama-server port. `localhost`, not a private IP.         |
| `WHISPER_URL`| `http://localhost:8001` | The deployment's whisper port. The server's own default, 8000, is left to the UE MCP plugin's auto-start listener on the prod host. |
| `API_KEY`    | `sk-no-key`             | Open-source convention. llama-server without `--api-key` accepts any non-empty bearer; this is a placeholder, not a real token. |
| `MODEL`      | (empty → auto-discover) | If the user does not set it, the bot `GET`s `/v1/models` and uses the first `id`. Removes any hardcoded model name from the repo. |

**Why auto-discover for MODEL:** the previous default was
`'Qwen3.6-35B-A3B-Heretic'`, which is a model name that exists
on someone else's server. Hardcoding it was a footgun: a fresh
deployer who did not override `MODEL` would see the bot try to
call a non-existent model and get cryptic 404s. Auto-discover
is one network round-trip at startup, but it removes a class
of misconfiguration.

**`_discover_default_model` details:**

- Hits `LLAMA_URL.removesuffix('/v1') + '/v1/models'`
- Looks at `data[0]` if the response is OpenAI-shaped, else `models[0]`
- Raises `RuntimeError` with the URL if the list is empty — better
  than silently using `""` and getting a 400 from the chat endpoint

---

## 8. The four dispatchers

`handle_text`, `handle_photo`, `handle_voice`, `handle_document` all
follow the same pattern:

1. Whitelist check (`reject_if_unauthorized`).
2. Persist the user message into `conversations[user_id]`.
3. Trim to last 20 messages.
4. Send a "💭 думаю…" placeholder.
5. Call `call_llama(...)` with appropriate `use_stream` and
   `max_tokens`.
6. If `call_llama` returns empty, send a "🤷 empty" placeholder.
7. Delete the placeholder, send the real answer.

Differences:

| Handler          | `use_stream` | `max_tokens`                | Special preprocessing       |
|------------------|--------------|-----------------------------|-----------------------------|
| `handle_text`    | `True`       | `limits.MAX_TOKENS_DEFAULT` | —                           |
| `handle_photo`   | `False`      | `limits.MAX_TOKENS_CAPTION` | MIME sniffing, base64 encode |
| `handle_voice`   | `True`       | `limits.MAX_TOKENS_CAPTION` | Whisper transcription first |
| `handle_document`| `True`       | `limits.MAX_TOKENS_CAPTION` | File → text (first 16 KB)   |

`max_tokens` is **no longer written at the call sites**. Every value comes
from `limits.py`, which resolves `LLAMABOT_MAX_TOKENS*` env vars against a
profile default. The old table hardcoded 32768 / 16384 here; those numbers
moved when the limits module landed, and a doc that still quotes them is
worse than one that quotes nothing.

`use_stream=False` appears at exactly 2 production call sites: the
primary POST in `handle_photo` and the empty-response retry next to it.
Every other handler streams. Counted, not listed by line -- line numbers
here went stale the first time the retry moved.

---

## 9. What we still do not have

For a future reviewer / contributor:

- **No backpressure on the polling loop.** If a single update takes
  two hours to process, all subsequent updates queue up.
  Acceptable for our 2-user whitelist; would be a problem for
  higher traffic.
- ~~**No conversation persistence across restarts.**~~ **Wrong since
  T70.** History lives in SQLite (`storage.py`), keyed by
  `(chat_id, thread_id)`, and survives restarts. The policy is a
  time-based window (`BOT_REMEMBER_DAYS`, default 7) with daily re-anchor
  and summarization on the same model, not a count or token ceiling. An
  older revision of this document claimed an in-memory `conversations`
  dict; there has not been one since.
- **No image caching.** Every photo is downloaded fresh, re-encoded
  to base64, and sent. Telegram's `getFile` returns a URL valid
  for an hour, so caching by `file_id` would be cheap and friendly.
- **Tool execution is sequential.** A `parallel_tool_calls=true`
  model that emits 4 calls at once will wait for each one in turn.
  Fine for HTTP-bound tools; would matter for slow tools.

---

## 10. What was deleted and why

Some code that used to be in `bot.py` is gone. Worth recording so a
reviewer does not "fix" it back:

- **SearXNG executor.** Replaced with donsetch-http MCP. SearXNG
  engines CAPTCHAd Russian IPs reliably; donsetch routes through
  real Chromium and is not captcha-blocked.
- **`-n -1` / `--keep -1` in llama-server command line.** This
  allows the model to self-loop forever on complex tasks. Use
  `-n 8192` and `--keep 0` instead. See
  [vaskes/llama.cpp-rocm-780m](https://github.com/vaskes/llama.cpp-rocm-780m)
  for the start script.
- **Streaming path's tool_calls_buf from `data["choices"][0]["message"]`**
  in the non-streaming branch. Replaced with a single POST + return.
  See §1.2.
- **Old PTB 21.0 `Application.run_polling()` call.** Replaced with
  the direct-httpx loop in §4.

## 11. Sub-talks and persistent storage

Sub-talks are **named, per-user conversation threads** that the
user creates with `/newsub <name>`, switches between with
`/sub <name>`, lists with `/subs`, and removes with `/delsub <name>`.
The "active" sub-talk is per-user; a fresh message goes into
whichever sub-talk the user has currently selected. Default
sub-talk is `main`, auto-created on the first message.

State lives in SQLite (`telegram-bot/storage.py`, default
`/app/data/conversations.db`, persisted via the
`./data:/app/data` bind-mount in `docker-compose.yml`):

```
chat_threads(chat_id, thread_id, created_at, last_used)  PK(chat_id, thread_id)
messages(id, chat_id, thread_id, role, content, sender_name, created_at, rating)
active_thread(chat_id PK, thread_id)
known_topics(chat_id, message_thread_id, name, created_at)
```

**The isolation key is `(chat_id, thread_id)`, not `(user_id, name)`.**
An earlier revision of this section described `sub_talks(user_id, name)`
and `active_sub_talk`. That is not what the schema is: per-sub-talk context
must be isolated per chat as well as per user, or two users in one
supergroup share a thread. `known_topics` exists for forum groups and was
missing from the older table entirely.

### Why sub-talks at all

Without sub-talks, conversation history is one undifferentiated
stream — every topic you ever discussed with the bot bleeds into
every new conversation's context window. With sub-talks, the
model sees only the recent messages of the active thread, which
is what you want when you ask it to "проверь математику" inside
`research` while your casual chat in `main` is unrelated. Sub-talks
also give the user a way to keep multiple work-streams in parallel
without losing context in any of them.

### Storage is sync, handlers are async

`Storage` is a class with sync methods. Callers inside the asyncio
event loop wrap calls in `asyncio.to_thread(...)` so the DB never
blocks the loop. Internally `Storage` keeps one SQLite connection
per thread (`threading.local`); SQLite's own locking serialises
writes, and `journal_mode=WAL` lets readers proceed while a writer
is active.

### The four-step handler pattern

Every message handler follows the same shape:

```python
sub_talk = await _resolve_active(user_id)        # auto-create 'main' if needed
await _persist_message(user_id, sub_talk, "user", user_content)
history = await _load_history(user_id, sub_talk)  # up to CONTEXT_MESSAGES
bot_response = await call_llama(history, ...)
await _persist_message(user_id, sub_talk, "assistant", bot_response)
```

This is the entire contract between handlers and storage. Adding
a new handler (e.g. for stickers) means writing the same four
steps; no new state, no new locks, no race conditions.

### `reset` semantics

`/reset` clears the **messages** in the current sub-talk and
keeps the sub-talk itself (re-creates it empty + re-activates).
It does NOT wipe all sub-talks. To remove a whole thread, the
user runs `/delsub <name>`.

### What this commit removed

The previous in-memory `conversations = {}` global dict was
removed in the same commit that wired up the SQLite store. The
dict had three problems that the new design fixes:

1. Lost on every bot restart (no persistence)
2. Single conversation per user — no way to separate topics
3. No way to see the history other than scrolling

`/reset` used to mean "wipe everything for this user"; now it
means "wipe this sub-talk only, keep the rest".

## Tunable limits (limits.py)

As of 2026-10-13, all hardcoded LLM-gateway limits have been
moved to a dedicated `telegram-bot/limits.py` module. Every
value is overridable via environment variable without code
changes.

### Why a separate module

These are *model-facing* limits (tokens, timeouts, tool-loop
wall clock), distinct from the *Telegram-facing* limits in
`config.py` (BOT_TOKEN, MAX_PHOTO_BYTES, allowed user IDs).
Operators tune them in tight feedback loops while debugging a
particular prompt class. Keeping them in one place lets an
operator look at a single file and see "what can I make
bigger or smaller to fix this behaviour".

### Defaults

The defaults are per **deployment profile** (`LLAMABOT_DEPLOYMENT_PROFILE`).
The table shows the `dev` profile — the operator's own box, and the one
this deployment runs. `public` (the shipped default) is deliberately
conservative; `personal` is the private-assistant variant. All three
live in [`telegram-bot/limits.py`](../telegram-bot/limits.py), and the
env var always wins over the profile.

| constant | dev default | env var | meaning |
|---|---|---|---|
| `MAX_TOKENS_DEFAULT` | 131072 | `LLAMABOT_MAX_TOKENS` | max_tokens for plain text (handle_text) |
| `MAX_TOKENS_CAPTION` | 98304 | `LLAMABOT_MAX_TOKENS_CAPTION` | max_tokens for photo/voice/document captions |
| `LOOP_BUDGET_SEC` | 7200 | `LLAMABOT_LOOP_BUDGET_SEC` | tool-loop wall clock, 120 min |
| `LLAMA_HTTP_TIMEOUT_SEC` | 7920.0 | `LLAMABOT_LLAMA_HTTP_TIMEOUT` | httpx timeout to llama-server |
| `LLAMA_MODELS_TIMEOUT_SEC` | 30.0 | `LLAMABOT_LLAMA_MODELS_TIMEOUT` | httpx timeout for /v1/models discovery |
| `TRANSCRIBE_TIMEOUT_SEC` | 300.0 | `LLAMABOT_TRANSCRIBE_TIMEOUT` | httpx timeout for whisper |

**The engine owns the thinking budget, the bot owns the answer room.**
`llama-server --reasoning-budget 65536` caps the reasoning block on
the engine side, where llama.cpp actually enforces it. The answer is
generated *after* that cap and draws from the same `max_tokens`, so
every per-path cap above must stay above the engine's thinking
budget. When the two were equal (65536 vs 65536 on a text turn), the
thinking consumed the whole budget and the user got no text at all —
observed 2026-10-23, twice.

**The other wall is `--ctx-size`, and the bot stays far from it.** The dev
box runs llama-server with `--ctx-size 262144` and one slot, so the
budget for the whole turn is 262144 tokens: prompt + thinking + answer.
Measured 2026-10-23: a request with a 140016-token prompt and
`max_tokens=131072` (271K together) is *accepted* -- the engine does not
reject it and does not clamp the request; the generation is what runs
into the wall. The bot's prompt is 20 messages plus at most one 16 KB
document, so it is nowhere near that; but if you raise
`MAX_TOKENS_DEFAULT` further, check prompt + 65536 + answer against
262144.

There is deliberately **no bot-side reasoning-ratio knob**: it was
declared, validated, documented and enforced nowhere (T70.6), so it
was removed instead of left looking like a live guard. `tests/test_limits.py`
keeps it from coming back.

### Operational policy

The defaults are the *max* the current llama-server can
handle, not arbitrary safe-floor values. That way out of
the box the bot does the same thing the underlying model
would do, which is what the operator asked for
("Ограничением для бота должны быть параметры llama,
если лама не смогла бот - не смог.").

If the operator wants a bigger window, set the env var and
restart, no code change.

### SELFTEST_MAX_TOKENS

`limits.SELFTEST_MAX_TOKENS = 2048` is intentionally NOT
env-overridable. The in-tree selftest must be deterministic
across deployments.
