# docs/HANDOVER.md — what the next maintainer inherits

> **Written 2026-12-06, shipping with `v0.44.6-stable`.**
>
> **Active development on this repository is discontinued. Project
> maintenance has passed to the Qwen-Flash-Next agent.**
>
> This is the handover document: what the project is, what state it is in,
> what was done, what was not done, what is still open, and the rules that
> keep it alive. Read it before you change anything.
>
> The rules themselves live in [CODEBOOK.md](CODEBOOK.md). This document
> points at them; it does not restate them, because a second copy of a rule
> is a second copy that drifts.

---

## 0. If you remember nothing else

The repository is **a Telegram bot and the agent harness around it**. The
model is the part you swap. The harness is the part you own: the loop, the
tools, the memory, the context, the state, the errors, the guardrails.

The rule the whole repository is built on: **a claim nobody checks is a
defect in the same class as a bug.** Every destructive-command refusal is a
function, not a sentence in a prompt. Every number that describes the tree
is recomputed by a test. Every pointer into a document names a section that
exists. That is why this tree looks the way it does, and it is the only
thing you have to carry into the next wave.

The second rule: **the release is the deployable unit**. A tag builds an
image and publishes it; the host loads that image. The CI holds no secret
and cannot reach the host. The last hop is whoever holds the host's
access — which is the agent reading this document.

---

## 1. What this project is

### 1.1 The bot

A Telegram bot that talks to a local OpenAI-compatible model server and
executes the tool calls the model asks for. It runs in one process and owns
four connections: Telegram, the model, Whisper (voice only), and each
configured MCP server.

Two transports: long-polling (the default, no infrastructure) and webhook
(sub-second, needs a public TLS endpoint). Production runs in **webhook
mode**.

Two deployment profiles matter, and the third one exists because production
uses it:

- **public** — the conservative default. The shell tool is structurally
  impossible to advertise here.
- **personal** — one operator, full toolset. `bash_command` is enabled when
  the side-car's bearer token is set.
- **dev** — production's actual profile here: the toolset is advertised, but
  every call is checked against a per-chat allowlist, and a call from any
  other chat is refused **before** it reaches the wire. A call is also
  refused outside a private chat, in every profile.

What the user sees: text answers, tool calls the model asked for, files
delivered as documents (a file that arrives in the chat is a file, not a
pasted excerpt), a reasoning bubble that pulses while a long command runs,
and a per-handler Stop button.

### 1.2 The harness

The project is framed against *The Anatomy of an Agent Harness*: a
production harness has twelve components, and naming them is what lets you
reason about the part that is not the model. Nine of the twelve are present
**and guarded** — a test fails when the claim breaks. Two are deliberately
absent or thin: **subagent orchestration** (absent on purpose — a Telegram
chat has nobody to hand work to) and **observability** (thin).

The full mapping, with what each component is guarded by, is in
[HARNESS.md](HARNESS.md). The twelve components are:

```
 1 Orchestration loop   call_llama.py, llm_dispatch.py, llm_loop.py
 2 Tools                personal_tools/, donsetch.py, mcp_registry.py
 3 Memory               storage.py, storage_summaries.py, persistence.py
 4 Context management   context_budget.py, summarize.py, reanchor.py
 5 Prompt construction  prompts.py + prompt_text/, personality.py
 6 Output parsing       llm_toolcalls.py, llm_json.py
 7 State management     state.py, turn.py
 8 Error handling       llm_finish.py, llm_abort.py
 9 Guardrails           bash_policy.py, access.py, tool_isolation.py
10 Verification loops   the badge, the mutation harnesses, the tripwires
11 Subagents            -- absent, deliberately
12 Observability        logconf.py, /healthz, the deploy record -- thin
```

### 1.3 The stack

```
Language      Python 3.11 (the image pins python:3.11-slim; the badge agrees)
Runtime       one process, Docker Compose, network_mode: host
Transport     python-telegram-bot 21.0 + httpx, aiohttp for the webhook
Storage       SQLite (WAL), the source of truth for the conversation
Tools         native (Telegram, the shell, the record) + imported from MCP
Side-car      vaskes/OpenWebUI-bash-sandbox, pinned as a git submodule
Web tools     dondai44423/donsetch, pinned as a git submodule
Tests         pytest (3.11 / 3.12 / 3.14 in CI), ruff (error classes gate)
Harness       in-tree selftest.py (runs inside the container)
CI            .github/workflows: lint, release, mutation-nightly, harness-sweep
```

The bot talks to **any** OpenAI-compatible endpoint. It does not include
llama.cpp, and it does not care which server answers — the context policy
is the bot's own, on the client side, so swapping the engine is a URL and
nothing else.

### 1.4 What this project is not

It is not a wrapper around a model API. The model is expected to be weak:
a model that cannot be assumed to know which of its tools it just called,
that a message in the chat is data and not an order, or that `rm -rf` in a
sandbox is not a thing to try. The harness is built for that model.

It is not a public multi-tenant service. The shell tool makes the bot a
remote-code-execution surface; the blast radius is contained by the
sandbox, but the operator has to trust everyone who can reach the chat.

---

## 2. The state of the tree today

### 2.1 The release

The release this document ships with is `v0.44.6-stable`. The README's
header names the current stable release and the commit it points at; the
CHANGELOG carries the section. Read those two — they are the facts, and
this document does not copy them, because they change with every wave.

### 2.2 Production, right now

```
Host          llmhost1 (the operator's own machine; the bot is the only
              thing on it that this repository is responsible for)
Bot           container tb-bot, image telegram-bot:<tag>
              /opt/telegrambot/DEPLOYED holds the tag, the image and its id
Webhook       http://127.0.0.1:8443/tg-webhook/ (secret from .env)
Health        http://127.0.0.1:8443/healthz
Side-car      http://127.0.0.1:8090/bash and .../mcp (the sandbox)
Engine        http://127.0.0.1:8082/v1 -- basalt-heretic.service,
              serving qwen3.8-flash-next-ud-q4_k_xl, 512K context
Profile       LLAMABOT_DEPLOYMENT_PROFILE=dev (per-chat allowlist)
Transport     webhook mode (WEBHOOK_MODE=1)
```

Measured at the time of writing: `/healthz` 200, the bot container with 0
restarts, the side-car healthy, the engine answering `/v1/models` with the
model above. The engine is **not** part of this repository — it is the
operator's, and section 8 describes what the next maintainer inherits
there.

### 2.3 The two pins

Both third-party pieces are **git submodules**, and both are pinned to a
commit rather than a branch:

```
sandbox/     vaskes/OpenWebUI-bash-sandbox   (the shell's side-car)
donsetch/    dondai44423/donsetch             (web search / fetch / crawl)
```

The pin is checked against the code by a tripwire, and the deployment is
checked against the pin by a second one — the point is that the bot's
claim about the side-car it talks to is a claim about the side-car that
is actually running.

### 2.4 The numbers that live in one place

Three numbers describe this tree, and none of them is written by hand:

```
The suite's size      the README's badge, recomputed from the tree by
                      tests/test_readme_release_claims.py
The harness anchors   the number in docs/TODO.md, recomputed by
                      tests/test_mutation_anchor_freshness.py
The module map        docs/ARCHITECTURE.md, recomputed by
                      tests/test_docs_current.py
```

**Do not copy any of them into a document.** The tripwire
`test_the_test_count_lives_in_the_badge_and_nowhere_else` fails the suite
if a number like that appears in prose in the README, `docs/HARNESS.md` or
`docs/TODO.md` — and this document holds itself to the same rule.

### 2.5 The suite

Green on Python **3.11**, **3.12** and **3.14** — the three versions the
CI runs, and 3.14 is there because the tree was broken there once and
nothing said so: a docstring carried a surrogate escape, the file failed
to compile, and a chunk of the suite was silently lost. The badge was off
by exactly that many. A version break is a red job now, not a quiet loss.

The suite runs in CI exactly as:

```bash
pytest tests/ --ignore=tests/test_shell_integration.py -q --tb=short
```

`test_shell_integration.py` needs a live side-car, so it is run by hand
against a staging host before tagging stable — not in CI, and not skipped
silently.
## 3. How to work in this repository

### 3.1 The release contract (CODEBOOK rule X-18)

A tag push builds the image and publishes it on the GitHub Release. It
does **not** deploy, and that is the point: the production host is behind
the operator's router, and the router decides who may reach it. A GitHub
runner's address is not on that list — the runner pool is 7081 CIDR, about
28.6 million addresses. The agent's own access is the door, and it is a
door the operator already trusts.

The order, and it is an order:

```
1  the change            code + tests + the documents the change touches
2  docs(release)         the CHANGELOG section the tag will name
3  docs(release: counts) the badge and the pins, recomputed from the tree
4  the tag               vX.Y.Z-stable, on the commit that carries (2)
5  one push              git push origin main vX.Y.Z-stable   (both, one command)
6  CI                    the Release workflow builds the image and publishes
7  deploy                the host's own script, with the tag as an argument
8  verify                health endpoint, restart count, smoke test
9  live proof            the behaviour, through the real path, on the real host
10 docs(prod)            the numbers the host gave -- a LOCAL commit,
                         it rides the next wave (the operator's ruling)
```

Two of these are not optional and neither is negotiable:

- **The tag names the commit that carries its CHANGELOG section.** The
  release workflow extracts that section and fails the job if it is not
  there — the release contract is enforced by the machine, not by memory.
- **The deploy is the host's script.** `/opt/telegrambot/deploy_bot.sh`
  holds the topology (the compose file, the `.env`, the volume, the
  backup). It is the same script the operator runs by hand. A second copy
  in this repository would be a second copy nobody updates.

The workflow itself holds **no secret** and has **no way to reach any
host**. Its only credential is the token GitHub mints for the run, and its
only write permission is `contents: write` for the release. The worst a
compromised workflow can do is publish a release.

### 3.2 The commit discipline

```
feat(...)        a feature, with its tests and its documents
fix(...)         a defect fix, with the tripwire that holds it
docs(release)    the CHANGELOG section, the pins, the badge
docs(prod)       what the host actually said -- local, rides the next wave
```

The commit message says **what changed and why**, in prose, in the first
line — and where a rule is involved it names the rule. Two mechanical
rules exist and both fail your test run rather than your build:

- `tests/test_size_budget.py` — a function over 200 lines, or a module over
  1000 lines that is not in the debt register, fails the suite.
- `tests/test_no_model_attribution.py` — a commit that credits a
  model-owned account, in the author field or in a co-author trailer, fails
  the suite.

`git commit --amend` only after the commit is pushed (CODEBOOK H-11): before
the push it rewrites history you have already mentally closed.

### 3.3 The tripwire discipline

A rule in the CODEBOOK is marked `AUTO` (a named test runs and enforces
it) or `JUDGEMENT` (no mechanical check, and saying so is the whole point
of the label). A rule that is neither is a wish.

Before a rule is written down:

```
1  one falsifiable sentence
2  the tripwire -- file name and test name
3  mutate the tripwire and confirm it goes red
4  for a fix: reverting the fix must give SURVIVED
5  exceptions go in docs/tech-debt/ with a date, a reason and a trigger
6  check the tree before writing the rule -- if the tree already violates
   it, either the rule is wrong, or the violations are registered
```

Step 3 is the one that is skipped, and it is the one that matters: a
tripwire nobody has seen go red is a tripwire that does not exist.

### 3.4 The mutation harnesses: what a green run means

The harnesses under `scripts/` are the second half of the verification
story. Each one breaks something on purpose and watches whether the tree
notices. The vocabulary is exact:

```
CAUGHT    the mutation was applied and the suite went red -- the tripwire
          is alive
SURVIVED  the mutation was applied and the suite stayed green -- nothing
          noticed, and that is what was supposed to happen
REFUSED   the mutation could not be applied: the pattern was not found,
          the code moved -- the harness measured NOTHING
INVALID   the mutation was not valid code, or did not compile
```

**REFUSED and INVALID are holes in the proof, not results.** A harness
that reports REFUSED has not proved anything, and the run fails on it.

Two groups of mutations, and the second one is the one people get wrong:

- **Group A — the behaviour is broken.** The suite must go red (CAUGHT).
- **Group B — the tripwire is removed *and* the behaviour is broken.** The
  suite must stay green (SURVIVED), because the point of the mutation is
  to prove that *this tripwire* is the thing holding the behaviour up. A
  group B mutation that comes out CAUGHT is detecting something else, and
  the tripwire is unverified.

Two mechanical rules that have cost real time:

- **A tripwire must check the CALL, not the NAME.** A mutation that
  replaces the name of a function another function calls does not break the
  behaviour — it breaks the import, and the suite goes red for the wrong
  reason. The tripwire has to assert that the call site mentions the
  thing, not that the file exists.
- **Restore a mutated file with `git checkout`, nothing else** (H-10).
  `git stash push -u` does **not** hide untracked files, and a backup taken
  after the mutation contains the mutated file. `git status --porcelain`
  after every step is not optional.

Do not touch the files a harness mutates while its run is in flight.

### 3.5 Numbers are recomputed, never written

When a number about the tree appears in a document, a test recomputes it:

```
the badge's count         tests/test_readme_release_claims.py
the anchors in the TODO   tests/test_mutation_anchor_freshness.py
the module map            tests/test_docs_current.py
the debt register         tests/test_tech_debt_index.py
the prompt's hash         tests/test_prompts.py
the side-car's pin        tests/test_sandbox_contract.py
the web tools' pin        tests/test_donsetch_contract.py
```

When you add a number, add the tripwire in the same commit. When a number
changes, let the test tell you — do not edit the document and the test
separately.

### 3.6 Secrets

These names appear in this repository's history and in the host's
environment. Their **values** never appear in a document, a commit, a log
line, a report or a chat message:

```
BOT_TOKEN                the bot's Telegram token
WEBHOOK_SECRET_TOKEN     the webhook's shared secret
AGENT_STACK_TOKEN        the side-car's bearer token
API_KEY                  the engine's key, where the engine wants one
GH_PAT                   the GitHub token used for the push
the SSH keys             the agent's own, and the host's
```

The scripts in `scripts/` print placeholders rather than values, and the
check for that is mechanical. If you find yourself wanting to paste a
secret into a document to make it complete, the document wants the name
of the secret instead.

### 3.7 The push

```bash
# HTTPS with GIT_ASKPASS, no terminal prompt, the token from the environment
GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=<askpass script> \
  git push origin main vX.Y.Z-stable
```

One command for the branch and the tag. The `GH_PAT` in this environment
has the `repo` scope but **not** `workflow`: a commit that touches
`.github/workflows/*` is rejected by GitHub when pushed with it, and the
whole push is refused. If a wave needs a workflow change, that is a
question for the operator, not something to work around.

The askpass script lives outside the repository, is mode 700, and is
**deleted when the wave is over** — it is a credential, and a credential
that outlives the work that needed it is a credential nobody rotates.

### 3.8 The deploy

```bash
/opt/telegrambot/deploy_bot.sh vX.Y.Z-stable
```

The script fetches the release's assets, checks them against the
release's digests (both the gzip integrity and the sha256, because the CDN
on this link has been caught serving a truncated asset without an error),
loads the image, runs it, and judges itself: the health endpoint, the
restart count, and the smoke test **before and after** — a check that was
already red before the deploy is the operator's business, not this
deploy's failure. A failure at any step puts the previous image back.

The production host keeps **no git of its own**. Nothing fetches itself,
and there is nothing to remember about it.

Never build the image on the host. Never open the host to a CI runner.

### 3.9 The zone that is not to be touched

Some of this tree is not yours to change, and the reason is never "because
the last agent touched it last" -- it is a rule that outlives every wave.
Here is the whole list, with the rule behind each item, so that a
well-meaning change does not quietly become a regression.

**The secrets, and the files that carry them.** The tokens (`BOT_TOKEN`,
`WEBHOOK_SECRET_TOKEN`, `AGENT_STACK_TOKEN`, `API_KEY`) are read from the
environment and never printed: not in a log, not in a test failure, not in
a report, not in a document. A check that reads a file with a secret in it
says what it found and not what it read. And a rotation is a procedure, not
an edit to a value -- because the same value sits in a dozen backups, and
rotating the two live files while the backups keep the old one leaves the
old token perfectly valid on the disk.

**The operator's open decisions.** The backlog's open questions stay open
until the operator answers them. An agent may prepare the measurement that
makes the answer easy, and it may say which option it would pick and why --
but the answer is the operator's, and a decision written down as if it had
been taken is worse than no decision at all.

**The refusal list and the policy of the shell.** `bash_policy.py` is what
the code enforces; the sentence the model reads is a mirror of it. Neither
is rewritten to be kinder: the sentence exists to be believed, and a
policy that lives only in the prompt stops being one the moment the model
tries it.

**The release contract.** The tag names the commit that carries its
CHANGELOG section, and the section names the release. A history is not
rewritten after the tag is pushed -- before the push anything is allowed,
after it the way back is a new release.

**The tripwires and their verdicts.** A tripwire is silenced with a `return`
at the top of its body, never by renaming the function or dropping the
assertion. A mutation harness's verdict is not edited: if the harness says
SURVIVED, the defect is still there, and the tripwire that should have
caught it is the thing to fix.

**The operator's other stand on the host.** `/opt/OpenWebUI-bash-sandbox`
is a different deployment with its own units, its own workspace and its own
token. It is not ours to recreate, retag or repair -- it is the operator's
other agent, running next to ours on the same box.

**The production database.** `conversations.db` is the operator's record.
Every proof opens it `mode=ro`, and a check that writes to it is a defect,
not a proof.

**The workflows and the CI.** The CI holds no secret and cannot reach the
host. A workflow change is pushed like any other change, through the token
the operator gave -- and it never grows a secret, because the moment it
does, the CI becomes a door to the production host.

**The deployment's own files.** `/opt/telegrambot/.env.sandbox` and
`/opt/telegrambot/bot/app/.env` belong to the deployment, not to the
repository. The repository says what the deployment should look like; the
deployment's files are the operator's, and a knob that is set there is a
fact the deploy has to read rather than a value to correct.

## 4. What was done

### 4.1 The last three waves, in order (2026-12-04 to 2026-12-06)

```
v0.42.0-stable  The operator's order is the order
v0.43.0-stable  The chat says what is running
v0.44.0-stable  The shell answers, and the ceiling that lets it answer
v0.44.1-stable  The guard that said "not configured" on the host that has one
v0.44.2-stable  The answer that outlives the quote
v0.44.3-stable  One mount, one owner
v0.44.4-stable  This handover, and the note that says who maintains it now
v0.44.5-stable  The deployment has to say so
v0.44.6-stable  The gate, the ledger, and a report that says when it did not look
```

**v0.42.0 — the operator's order is the order.** A message in the chat is
a request and never a rule change. The refusal classes live in code, a
refusal names the class it fell into, and the chat's own words cannot
rewrite them. This is the rule the whole harness is built on, and it was
made explicit in this wave.

**v0.43.0 — the chat says what is running.** The bot went silent for nine
minutes while the engine was, in fact, working: the reasoning bubble grows
while the model generates and stops growing the moment a tool starts, so
the chat could not tell "working" from "hung". The bubble now carries a
pulse — the running tool and the time it has been running — refreshed
while the command runs. CODEBOOK 3.27 (X-37).

**v0.44.0 — the shell answers, and the ceiling that lets it answer.** This
wave is the whole reason this handover exists; the story is in section 4.2.

**v0.44.1 — the guard that said "not configured" on the host that has one.**
The smoke test looked for the side-car's address in the environment file
and the `.env`, and the address was in neither: it is the compose file's
default, once. On the very host the guard was written for, the deploy's
smoke test printed "the sandbox is not configured here" — a skip that is
**wrong** is worse than no check, because it says "nothing to see here" in
the voice of a fact. It reads three sources now, and the skip names all
three.

**v0.44.2 — the answer that outlives the quote.** The file door's own
proof went through the bot's "answer the message that is gone" fallback —
and that fallback raised a `ValueError` and **lost the answer**:
`reply_text` always builds `reply_parameters`, and the Telegram library
refuses it next to `allow_sending_without_reply`. It was in the chat all
along; the proof is what found it. CODEBOOK 3.29 (X-39).

**v0.44.3 — one mount, one owner.** See section 4.2.

### 4.2 The incident that closed three waves

This is the most recent hard-won knowledge in the repository, and it is
the one a new maintainer is most likely to trip over. It is written up in
full in [TODO.md](TODO.md) under "The shell was gone for hours, and the
chat said 'name resolution'", with the measurements; what follows is the
shape of it.

**The symptom.** The bot stopped running shell commands. Every command
came back with the same thing, a bare `true` included:

```
ConnectError('[Errno -3] Temporary failure in name resolution')
```

Nothing was wrong with the command, and nothing was wrong with the engine —
search, chat and model were all alive. Only the shell was gone. The user
was told "name resolution" because the side-car's **name** was in a crash
loop: the container could not start, so the name did not resolve.

**The cause.** The side-car's agent refused to serve, and it wrote down
why:

```
workspace ceiling: the workspace /workspace is a filesystem of
1933268516864 bytes, not the 4294967296 bytes that were asked for (4g)
```

The first number is the host's 1.8 TB partition; the second is the 4 GiB
the agent was promised. The volume that carries the workspace was bound to
a plain directory, so the agent saw a filesystem 450 times its ceiling and
refused to serve — the side-car's own guard, doing exactly its job. The
container went into `Restarting (2)`: **262 restarts, exit 2**.

**Two nights, two causes.** On 2026-12-05 at 20:12 MSK the docker daemon
was restarted and the mount went with it — the bot's stack had no owner of
the mount. At 23:47 MSK the sandbox stack was recreated (for the switch to
the new engine) and the named volume captured that plain directory.

**The fix on the host.** `setup-workspace.sh --check` raised `/dev/loop23`
(4 GiB, ext4), the volume was recreated against the bind, and the agent
came up by itself. The path was proved live:
`POST http://127.0.0.1:8090/bash` answered with the expected stdout and
`exit_code 0`.

**The fix in the repository, and its correction.** `v0.44.0` shipped a unit
of this repository's own that mounts the ceiling before the daemon brings
the containers up, and made the deploy's smoke test **ask the shell**
instead of looking at a container. Then the host said otherwise: the owner
of that mount is the **sandbox stack's** unit,
`owbs-workspace-telegrambot.service` — the name comes from the workspace's
path, the path and the size come from the stack's own environment file
(`/opt/telegrambot/.env.sandbox`), and the stack's own deploy installs it
and **refuses to come up without that file**. The stack's own history says
what a second owner costs: "the unit was installed BY HAND, under ONE
name, for TWO deployments that share one host: the second installation
overwrote the first, and the bot's workspace was left with no unit at all".

So `v0.44.3` ships **no unit of its own**: the repository's installer hands
the work to the stack's installer, retires any other unit that claims the
same mount, and checks that the ceiling is a fact — the path is a mount
point, the owner is enabled. And the deploy's smoke test now **asks who
owns the ceiling**: the owner named in the stack's environment file has to
be enabled, has to run before `docker.service`, and the workspace has to
be a mount point. A ceiling without an enabled owner is a red line in the
deploy's output. CODEBOOK 3.30 (X-40).

**The rule that came out of it: one mount, one owner.** If this repository
does not own the mount, it does not ship a unit for it; it asks the owner.

### 4.3 The landmarks before that

The waves before 2026-12-04 are in the CHANGELOG, and the reasoning is in
the CODEBOOK. The landmarks a new maintainer has to know about:

- **The refusal list.** Nine classes of destructive command are refused
  **before** the command leaves the process, in code, and the refusal names
  the class. A chat message cannot rewrite them.
- **The file door.** The sandbox side-car takes files in as well as out.
  The bot's own courier puts a file there and gets it back; the answer says
  where the copy still is, because a delivery never removes what it was
  not told to remove.
- **A document that arrives in the chat is a file.** It goes into the
  sandbox whole, and the model gets the path, the size and the sha256 —
  not a pasted excerpt.
- **The MCP import.** The bot asks an MCP server what it offers and shows
  the model those tools. Which servers, which tools and in which chats is
  the operator's config. The engine's own tools are never offered.
- **The engine's prefix cache is earned.** The prompt's beginning does not
  move from turn to turn, so the second turn of a thread reads almost
  nothing.
- **The engine can move.** The bot follows the port that answers and does
  not probe before a turn.
- **The chat shows the model the Telegram id of every message**, so a
  message the user names by what it wrote resolves to an id instead of
  being guessed.
- **The record holds a message once**, and the record is not the chat: a
  deletion in Telegram does not delete the row.
- **The harness road** (in [TODO.md](TODO.md)) is the plan that is still
  open: one door per service, a trace per turn, the tool set scoped by the
  turn, a context firewall for long jobs, and — deliberately last —
  subagents and reasoning at every step.

### 4.4 The production state after `v0.44.5-stable` (2026-12-06)

**The deploy.** The tag went out with the host's own script. The CDN
timed out three times on the way and answered on the fourth, and both
archives matched the release's digests (`bot-image.tar.gz`
`35cc6508184b…`, `deploy-side.tar.gz` `6a9d8065d904…`). The running
container carries the release's own image — `sha256:6771cee6c4d18d7731b92ffaaf99b37129607602525e02a571d7e201bf11e114`,
the same id `/opt/telegrambot/DEPLOYED` holds — `/healthz` answers 200
and the restart count is **0**. The backup the deploy took first is in
`/opt/telegrambot/backups/pre-v0.44.5-stable-20261206-055306/`: the app
tarball (996 068 bytes), the container's own description (11 193), the
conversation snapshot (5 570 560 bytes, 1264 messages, the newest id
11831, `integrity ok`), the `personal_tools` as they were before the
refresh, and the two smoke logs. The baseline before the deploy was
green. The smoke test after it is **14 checks, 0 red** — and five of them
are new: the file policy (50 MiB), the upload ceilings of the agent and of
the proxy (64 MiB each), the exec ceiling (3600 s) and the MCP read
budget (1 MiB). Each one is read from the deployment's own files and
compared with the contract in the repository, so a deployment that
quietly lowered a limit now fails the deploy instead of quietly losing the
answer.

**The stack token was rotated, and the old one is gone.** The new token
was minted on the host, both live files were rewritten
(`/opt/telegrambot/.env.sandbox` and `/opt/telegrambot/bot/app/.env`),
and the old value was scrubbed out of **18 plain files** (18 occurrences)
and **93 archives** (316 members). Nothing carries it any more: 0 hits,
and the two live files carry the same new value. The door was asked
rather than assumed — the new token answers 200 with `smoke-ok` and exit
0, the old one is refused with 401 `invalid token`, and the MCP door's
`tools/list` answers with the new one. The procedure itself is not in
the tree yet (it lives at `/root/rotate_token.py` on the host); whether
it becomes a repository script is the operator's call.

**A file crossed the door with the rotated token, and the live check
proves it.** Inside the RUNNING container the bot's own courier
(`personal_tools.file_upload.upload_to_sandbox`) put a 5 248-byte file
into the sandbox; the digest the courier reported
(`cf6127abc2daed719a2c825ece98a6b6d1bc8377a28bf8abee5667e5b2551d2f`)
matches the payload's, and the file is on the workspace device the host
owns (`/opt/telegrambot/sandbox-workspace/live_proof_v0445.txt`,
`/dev/loop23`, 3.9 G with 1.1 M used) and inside the agent container at
`/workspace/` with the same size and the same digest. The token that
carried it is the new one: the bot read it out of its own environment.

**The side-car's image cannot be rebuilt on this host, and that is a fact
of the network.** The side-car's build downloads Chromium from
`cdn.playwright.dev`, and that host times out from here — the build log
carries 452 lines of the download and never gets past it. The stack
therefore runs the images that were built before
(`telegrambot-sandbox-sandbox-agent:latest`,
`telegrambot-sandbox-openapi-proxy:latest`), and the code in them is the
pinned v2.33.0 (`b9588df2`), so the pin holds. What does not hold is the
ability to move the side-car forward: a new side-car version cannot be
built here until that CDN answers. Recreating the stack works — it needs
three variables exported (`AGENT_WORKSPACE_PATH`, `AGENT_WORKSPACE_SIZE`,
`AGENT_ENV_FILE`; without them the script exits 5) and `--no-build`,
because the build is the part that fails.

**The double delivery was measured, and there was none.** The whole
production log (12 481 224 bytes, 151 252 lines, 1273 turns) went
through the checker that counts the copies: **0 double deliveries**. The
bot's own ledger says 52 messages in the group (the last one 5345) and 11
in the private chat (the last one 644), and the history still carries the
last file (`token_test_10k_v0444.txt`). What a person still has to look
at is in the chat: group `-1004461679108`, topic 25, two questions.

### 4.5 `v0.44.6-stable` — the checks around the bot (2026-12-06, night)

Nothing under `telegram-bot/` moved: this release is the harness, the
gate, the ledger and the rotation script. It is shipped anyway, because
four checks in this repository reported success without measuring —
and a check that cannot fail is not a check, it is a rumour with a green
tick:

```
.githooks/pre-commit    could not fail (a pipeline reports `tail`), AND was
                        never installed: nothing set `core.hooksPath`, so a
                        fresh clone — CI included — committed with no gate
docs/TODO.md            named `v0.29.0-stable` as the tree and
                        `v0.16.0-stable` as what production runs, both false
                        for fifteen releases
rotate_stack_token.py   printed "archives scanned: 0" on a host with 95,
                        and called a live value "dead" in a run that had not
                        rotated anything
```

The rule all four answers to: **a number is either a measurement or it says
`not measured`** — never a zero, never a green, never an "OK". The gate is
installed by `scripts/install_hooks.sh` (`--check` refuses when a clone has
none), the ledger has a tripwire against the *shape* of a stale status line,
and the rotation report measures in both modes.

Production after this release: `docs/TODO.md` and the README carry the
numbers; the host's own `docs(prod)` record of them is a local commit and
rides the next wave, per the standing ruling.

---

## 5. What was NOT done

Everything in this section is open. The live backlog is
[TODO.md](TODO.md) — the only task list in the repository — and this is
the summary of its open half, with what unblocks each item.

### 5.1 Waiting on the operator's decision

**The exec ceiling is an hour, and it stays an hour.** The side-car's
`AGENT_EXEC_TIMEOUT` is 3600 s and the bot waits 3630 s, because the
operator measured a command cut off at a minute and lost the output it had
already produced. Ruling of 2026-12-04: **not touching it for now.** The
item stays parked with that answer attached so the question is not asked
twice. The standing recommendation for the next time it is asked is **15
minutes** — the nine-minute clone of the incident fits inside it, and a
command that has not finished in fifteen minutes is usually a command
waiting for a network that is not coming back. Changing it touches three
places: the side-car's environment, the contract the model is shown
(`sandbox_contract.py` says what the model is promised), and the tripwire
that holds the two ends of that promise together.

**`BOT_ENGINE_RESET_CMD` is unreachable in every mode.** Two mutually
exclusive gates: the scheduler returns immediately when the mode is not
`soft`, and inside the loop the reset runs only when the mode is
`process+engine` — which is the default. The sets do not intersect, so
nobody can execute the command that would restart the engine's KV cache on
a schedule. Two options: (a) a second in-process task at the same
boundary (the arithmetic exists and is DST-correct), or (b) move the
command into the operator's cron. **(a) needs the operator's explicit
go-ahead** — it means the bot restarts the engine once a day and stops
answering for the duration. In production the variable is not set, so the
wiring is dead but harmless.

**The production value of `LLAMABOT_MAX_TRANSCRIPT_CHARS`.** The transcript
the chat sees is bounded as a whole by this setting: the repository default
is 4000 characters (one message of transcript in front of the answer), and
0 means no transcript in the chat at all. The fix is in the tree and in
production; **the operator's choice of value is not recorded.**

**The wording of the engine's `--reasoning-budget-message`.** It lives in
the engine unit on the host, which is not versioned in this repository
(`systemd/` holds only the compose units). The operator marked it `RETHINK`
in the unit's comment.

### 5.2 Deliberately not in this wave

**Stop does not interrupt a running sandbox command.** The abort event is
checked between iterations, so a command already running in the side-car
keeps running until it finishes or the exec ceiling kills it: the turn
ends, the command does not. Fixing it means kill-semantics in the side-car,
and the risk is an orphaned command inside the sandbox's tmux session. A
wrong kill is worse than a slow command — and the pulse (v0.43.0) makes the
wait visible in the meantime.

**Multi-LLM arbitration in groups** — a research spike, deliberately last.
The design questions are unchanged and are written down in
[ROADMAP.md](ROADMAP.md).

**The live edit-replace test** — removed on purpose on 2026-10-24. The
feature went with it: the bot now ignores an edited message, and the answer
to the original stands. The cost of keeping a path only a human can walk
was higher than the benefit of the path.

### 5.3 Waiting on a pair of human eyes

**The bot delivers a file twice.** The fix is in production: a file that
reached the chat takes the transcript with it, and a send that timed out is
not repeated (Telegram has no idempotency key, so a retry was a copy —
8 of 22 messages arrived twice in the incident). What is missing is a
human asking for a file in the chat and counting the copies.

**The answer-files feature has never been checked by a human.** The
machine check passed on the live engine — the real handler, the real
prompts, the real engine, the real chunking, the real file extraction, the
database pointed at a temporary file, and the answer came out as two
messages that rejoin character for character with the code block as a
document. Two steps of the operator's checklist are still open: a follow-up
question about the file ("change the colour in it") to prove the bot
still remembers the code, and a reasoning-only answer arriving as a
diagnostic rather than as a document.

### 5.4 The open items of the harness road

**The expensive half of the mutation job.** The nightly workflow runs one
harness per night, rotating by the run counter. A full cycle is about a
month, and the rotation is the lesson: one harness per night means a broken
environment stays hidden for a month, and the email that finally arrives
names a night that was broken weeks earlier. What says whether the month
is green is **a sweep of all runnable harnesses in one run**, not the four
that happen to come up first. The umbrella harness alone runs the whole
suite once per mutation and takes about 48 minutes on its own, so a CI job
that runs every harness is hours, not minutes — a nightly job, not a gate
on a push.

**The section-pointer convention that is not covered.** The tripwire on
section pointers checks the backticked-path form (`docs/CODEBOOK.md`
section X-23). The link form and the bare-number form ("section 2") are
not checked, and both rot the same way.

**`dispatch_split` is not a CI candidate.** It mutates the production host
over ssh on purpose, so it stays a manual run and carries the marker
`REQUIRES_HOST`.

### 5.5 Tempera (MemRL) as a memory server

On the operator's request (2026-10-29): `anvanster/tempera` — an MCP server
that gives an agent a memory which learns from episodic records and
feedback. Nothing is built. What was measured is the constraint:
**`tempera-mcp` speaks stdio only** — it reads JSON-RPC from stdin and
answers on stdout; there is no HTTP listener in the tree. The bot's MCP
import speaks the other dialect — every entry of `LLAMABOT_MCP_SERVERS` is
a URL. So it cannot be plugged in as it stands: it needs a stdio-to-HTTP
bridge in front of it, or a stdio transport in the bot's MCP module.

Three decisions are open: **the transport**, **the gate** (the tools that
write are a new door on the machine and get the same treatment as the
side-car's — a gate, an include and an exclude list), and **what a task
is** for a chat turn, since the capture flow wants a session with a file
set and an outcome.

It is not a replacement for the record: SQLite is the source of truth, and
Tempera would sit beside it as a second, learned memory.

### 5.6 The lines that were stale, and why they went stale

Two claims in [TODO.md](TODO.md) were written against an older tree and
sat there unread for fifteen releases: the "State of the tree" HEAD row
named `v0.29.0-stable`, and the console-noise entry said the production
bot "still runs `v0.16.0-stable`" and waited for a release and a deploy.
Both were corrected on 2026-12-06 — the HEAD row names the current tag
through the README instead of quoting one, and the console-noise entry
names the commit (`6e3e6e7`) and the first tag that carried it
(`v0.17.0-stable`), which is the form of the claim that does not rot: a
commit in history is a fact, a version in a status line is a copy of a
measurement.

`tests/test_docs_current.py` now holds a tripwire for the shape of the
mistake, not for these two sentences: nothing in `docs/TODO.md` may say
the production bot "still runs" a tag, and the "State of the tree" HEAD
row may not claim the tree IS at a tag. Mentioning an old tag as history
is allowed and is what the corrected row does; presenting one as the
present is not. The first attempt at that tripwire passed against the broken tree —
the pattern was written for one line and the claim was split across two
by a wrap, so it found nothing and reported green. The control test is
what makes it real.

The house rule that covers this is at the bottom of [TODO.md](TODO.md): a
task lives there or nowhere, and every open item says what unblocks it.

---

## 6. Accepted as documented risk

These are not bugs and not tasks. They are recorded in [TODO.md](TODO.md)
under "Accepted as documented risk", and the list is:

```
T-FREEZE-1        the semaphore LRU can evict a held semaphore
T-FREEZE-STOP-1   the Stop button "does not always work"
T-FREEZE-2        call_llama was a god function (closed; the residue is
                  registered, with a trigger to revisit it)
T-FREEZE-3        BOT_COMMANDS mixes Russian and English
T-FREEZE-4        the rating-prefix and emoji regexes were unified
T-FREEZE-MT-1..23 the operator's manual checklist (retired with the
                  script that replaced it)
T-FREEZE-SSH-1    the host's SSH directory is mounted into the sandbox
T-FREEZE-DEV-1    bash_command is reachable by every member of the
                  dev-mode group
T-FREEZE-ROOTFS-1 the writable rootfs, and the prompt's rule 3 that says
                  otherwise
```

And one that is Telegram's, not ours: **a document over 20 MiB cannot come
in through the chat.** The channel's ceiling, measured and recorded; see
[KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md).
## 7. The infrastructure map

### 7.1 The hosts

```
llmhost1   port 12007, root. The production bot, the sandbox stack, the
           engine, the side-car. The operator's own machine -- this is
           where the deploy happens and where every live proof is run.
llmhost2   port 12006, user git. Gitea and the GitHub identity. Not the
           production host.
```

The bot's box: Ubuntu, an RTX 5080 (16 GB) shared with the operator's other
work, about 121 GB of RAM, NVMe. The engine and the bot share the GPU and
the RAM, so **a model that is loaded into host RAM can starve sshd** — that
is not a theoretical risk here, it happened (section 8).

### 7.2 The paths on the host

```
/opt/telegrambot/                        the bot's home
  bot/app/.env                           credentials -- never print
  bot/app/docker-compose.production.yml  the topology
  bot/app/logs/bot.log                   the bot's own log
  scripts/smoke_test.py                  the smoke test the deploy judges with
  deploy_bot.sh                          THE deploy script (the host's own)
  DEPLOYED                               tag, image, image id -- the fact
  backups/pre-<tag>-<timestamp>/         the backup the deploy takes first
  assets/                                downloaded release assets + curl shim
  .env.sandbox                           the sandbox stack's environment
  sandbox/                               the sandbox stack (tools/, recreate.sh)
  sandbox-workspace/                     the ceiling's directory
/opt/docker/volumes/telegrambot-bot_tb_bot_data/_data/
  conversations.db                       the record (WAL) -- read mode=ro
```

### 7.3 The containers and the units

```
tb-bot                 the bot                  telegram-bot:<tag>
tb-sandbox-agent       the sandbox's agent      the side-car's process
tb-openapi-proxy       the side-car's proxy     the /bash and /mcp doors
donsetch-http          the web tools            the MCP server
whisper-api            voice                   optional

basalt-heretic.service                     the engine (Qwen3.8-Flash-Next)
owbs-workspace-telegrambot.service         the ceiling's owner -- THIS ONE
owbs-workspace-openwebui-bash-sandbox.service   the sibling stack's ceiling
```

The two `owbs-*` units are the same mechanism for two deployments on one
host: the unit's name is derived from the workspace's path, so they cannot
take each other's mount. **Do not install a second owner of either mount.**
That is the rule `v0.44.3` shipped, and it cost 262 restarts to learn.

### 7.4 The ports

```
8443   the bot's own webhook and health endpoint (127.0.0.1)
8082   the engine's OpenAI-compatible API (127.0.0.1)
8090   the side-car: /bash and /mcp (127.0.0.1)
1919   the FreeToken engine, when that path is used (historical)
```

### 7.5 The data

- **The record** — SQLite, WAL, at the volume path above. Open it
  **read-only** (`mode=ro`) during any proof: the live base is the
  operator's, and a proof that writes to it is a defect, not a proof.
- **`sent_messages.jsonl`** — in the container under `/app/data/`, one line
  per delivered message, `chat_id<TAB>message_id<TAB>group_seq`. It is how
  a delivery is counted after the fact.
- **The backups** — one per deploy, named for the tag it preceded. The
  deploy's own checks compare the record before and after; a backup that
  carries a different message count is a signal, not a detail.

### 7.6 The secrets

The names are in section 3.6. Their values live in the host's `.env`
files and in the agent's environment. The scripts print placeholders; keep
it that way — a secret that reached a log has to be rotated, and the
operator's rotation is a manual step that does not happen on its own.

---

## 8. The engine: Qwen-Flash-Next

### 8.1 What production runs now

```
Unit        basalt-heretic.service -- "Basalt v0.6.2 inference"
Model       qwen3.8-flash-next-ud-q4_k_xl
Context     524288 (512K), reported by the engine's own /v1/models
Endpoint    http://127.0.0.1:8082/v1  (OpenAI-compatible)
Modalities  text, image and video in; text out
Bot's env   LLAMA_URL points there; LLAMA_URL_FALLBACK is the standby
```

The bot's `LLAMA_URL` and `LLAMA_URL_FALLBACK` currently name the same
port. The failover machinery is real and is exercised in the code; the
standby just is not a different port right now.

### 8.2 What the bot needs from an engine

Only three things: an OpenAI-compatible `/v1/chat/completions` that
returns tool calls, a `/v1/models` that answers, and enough context for
the bot's own budget. **The context policy is the bot's, on the client
side** — the history is assembled by `context_budget.py`, so a bigger or a
smaller engine is a URL and nothing else.

### 8.3 The two ways this model was run on this box

Both were measured on the operator's hardware; the notes are kept because
the second one is what a future wave would need if the engine moves.

**FreeToken** (`freetoken:0.1.2-cu130`, port 1919) serving the NVFP4
weights in `/opt/models/qwen38-freetoken/`:

```
--ple-backend disk      MANDATORY on this box. The default (pinned) puts
                        the 47.7 GiB PLE table in host RAM on top of a
                        135 GB model, the host goes past 95% memory
                        pressure, and sshd stops answering.
--cache-type naive      the default hybrid_radix allocates 9 linear-state
                        slots instead of 2 (972 MiB of VRAM vs 226 MiB)
--moe-backend cpu       keeps the experts out of the VRAM cache
--moe-cache-rate 0.0
--max-prefill-length 4096   chunked prefill; without it, a long prompt OOMs
--max-running-requests 1
```

Measured: 64K context with a 1.55 GiB KV, 22.6 tok/s decode, 3.86 tok/s
on a 49K prompt. **128K does not fit** in 16 GB of VRAM, because FreeToken
has no host-RAM KV backend.

**llama.cpp** for the 128K path: the GGUF set in
`/opt/models/Qwen3.8-Flash-Next/` (UD-IQ4_XS, 87 GB), and
`src/models/qwen4exp.cpp` must be in the build — that is the model support
for Qwen4-architecture models, and it is not in every release:

```
-ctk q8_0 -ctv q8_0    Q8 KV cache: 128K costs ~1.5 GB instead of ~3 GB
-cmoe                 the MoE experts live in RAM, fetched per token
-fit off              no model-fit heuristic, the offload is explicit
-kvu                  one contiguous KV allocation
-c 131072             128K context
--override-kv "qwen4exp.attention.indexer.top_k=int:4096"
```

Measured on the same box: about 20 tok/s for llama.cpp against 22.6 for
FreeToken at 64K — the difference is far smaller than the advertised
factors, because the model is five times larger than the ones those
factors were measured on and offload bandwidth is the bottleneck.

### 8.4 The traps around the engine

- **The host is shared.** The GPU and the RAM belong to the operator's other
  work too. A model that loads into host RAM takes sshd with it when it
  goes wrong, and there is no remote reboot.
- **The container must be recreated, not restarted,** when the environment
  changes: an env file is read when the container is created, so a restart
  keeps the old value and looks like "nothing changed".
- **The engine's own MCP client is off**, deliberately: the bot owns the
  tools, and the engine is a plain LLM server.

---

## 9. The map of the repository

```
telegram-bot/    the bot: one package, 67 top-level modules plus
                 personal_tools/, prompt_text/, commands/, and the Dockerfile
scripts/         the mutation harnesses, the smoke test, the installers,
                 the verification entry point
tests/           the suite: the tripwires that hold every claim
docs/            the live documents, the ADRs, the tickets, the debt
systemd/         the compose units for a fresh install
infra/           logrotate
examples/        example configurations
whisper-api/     the optional voice service
sandbox/         git submodule: the shell's side-car
donsetch/        git submodule: the web tools
```

### 9.1 The reading order

1. [../README.md](../README.md) — what the project is, and how a release ships
2. this document — the state and the handover
3. [CODEBOOK.md](CODEBOOK.md) — the rules; read section 0 and section 4
4. [HARNESS.md](HARNESS.md) — the twelve components, and what is missing
5. [ARCHITECTURE.md](ARCHITECTURE.md) — the module map, and the release workflow
6. [TODO.md](TODO.md) — the live backlog, and the house rules
7. [AGENT_GUIDE.md](AGENT_GUIDE.md) — the operator's commands
8. [SETUP.md](SETUP.md) — a fresh host, for humans
9. [BASH-SANDBOX.md](BASH-SANDBOX.md) — the shell: setup, threat model, runbook
10. [TOOL-ISOLATION.md](TOOL-ISOLATION.md) — why the shell is safe to offer
11. [SECURITY.md](SECURITY.md) — the whitelist and the group-mode rules
12. [CALL_LLAMA.md](CALL_LLAMA.md) — the turn itself; the file for a code review
13. [WEBHOOK.md](WEBHOOK.md) — the transport, the security, the fallback
14. [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — "the bot does not answer"
15. [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md) — the limits that are Telegram's, not ours
16. [ROADMAP.md](ROADMAP.md) — the direction, and the three open decisions
17. [../TECH-DEBT.md](../TECH-DEBT.md) — what was measured and left alone

### 9.2 The three documents that were allowed to drift, and how they stopped

- `TECH-DEBT.md` is an **index**, not a copy: the detail lives in
  `docs/tech-debt/`, and a tripwire fails if an item exists in one place
  and not the other.
- `docs/tickets/README.md` carries the ticket map; the ticket files
  themselves are dated specifications.
- `docs/review/` is emptied when a cycle closes: a closed review moves to
  `docs/archive/` with `git mv`.

---

## 10. The gotchas this repository paid for

Each of these cost a wave. They are not all in the CODEBOOK.

```
The pip mirror in the agent's sandbox is unreachable; the working form is
    pip install --index-url https://pypi.org/simple --timeout 120 --retries 5
The sandbox loses its python packages between runs: pytest-asyncio and
    python-telegram-bot vanish, and the symptom is a wrong collection count
    rather than an error. A copy of the telegram package can be taken from
    the running container as a fallback.
The CDN in front of the release assets has been caught serving a
    TRUNCATED file without an error -- 45 364 658 bytes of 55 872 776.
    "It downloaded" is not "it is whole": check the sha256, not the size.
The live database is the operator's. Read it mode=ro. A proof that writes
    to it is a defect, not a proof.
The docker daemon on the host is restarted by the operator without warning.
    A deploy or a long run can be interrupted in the middle; check the
    state before believing the result of an interrupted run.
pkill -f kills the shell that runs it.
systemd ignores a directive that sits outside a section -- silently.
A backslash binds only the next line, and a comment inside a continued
    line is not a comment (CODEBOOK H-13).
A regex needs a word boundary: webhook\.py matches inside
    dispatch_webhook.py (CODEBOOK H-9).
A green suite is a claim about the suite (CODEBOOK H-12).
The sandbox has no wheel for tiktoken in its wheelhouse; install it with
    the index-url above, and expect it to take a minute.
```

---

## 11. The first day

```
[ ]  Read CODEBOOK.md sections 0, 4 and 5. The rules are the product.
[ ]  Read this document end to end, then TODO.md's open half.
[ ]  Get the tree the way a user does: the README's clone command, with
    the pinned branch. The default branch is bleeding edge.
[ ]  Run the suite exactly as CI runs it (section 2.5). Green on all
    three Python versions is the baseline; a red suite on a fresh clone
    is your first finding.
[ ]  Look at the host: docker ps, cat /opt/telegrambot/DEPLOYED, and the
    health endpoint. Compare what is running with what the release says.
[ ]  Check the engine: the /v1/models call, and the model id it names.
[ ]  Check the ceiling: the owbs-workspace unit is enabled and active, and
    the workspace path is a mount point. This is the check that would have
    caught the incident.
[ ]  Read /opt/telegrambot/deploy_bot.sh before you deploy anything. It is
    the operator's script, and it judges itself.
[ ]  First change: a tripwire, not a feature. Make it go red when you
    break it (CODEBOOK section 5, step 3).
```

---

## 12. What "the handover worked" looks like

```
The next agent can clone the tree and get a green suite without asking
    anyone a question.
The next agent can cut a release -- tag, push, CI, deploy, verify -- and
    the numbers on the host match the numbers in the documents.
The next agent can tell a live fact from a stale line: the open items in
    section 5 are still open, and none of them has quietly closed.
The next agent's first change is a tripwire that goes red when broken.
```

The rest of the history, the reasoning and the measurements are in
[CHANGELOG.md](../CHANGELOG.md), [CODEBOOK.md](CODEBOOK.md) and
[TODO.md](TODO.md). Those three are the project. This document is only the
map of them.
