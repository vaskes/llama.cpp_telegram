#!/usr/bin/env python3
"""A real round trip against a real bot -- no mocks, no fixtures.

What this replaces: the manual checklist. "Is the bot alive?" used to
be a phone, a photo, a long question and a Stop button, and it cost a
coffee break per check. This script asks the same questions over the
real Telegram API and prints a checklist.

What it can and cannot do, stated up front -- because a smoke test that
quietly skips half of what it claims to check is worse than none:

  * **Telegram does not let a bot act as a user.** A bot's own messages
    never come back as updates, so a round trip needs a SECOND bot:
    the tester sends the probe into the chat, the bot under test
    answers, and the tester reads the answer with `getUpdates`. Both
    bots have to be in the same chat -- a group, because a bot cannot
    open a private chat with another bot. Without the tester token the
    script still runs every check that does not need a user.
  * **A bot cannot press an inline button**, so the Stop button stays a
    manual click. The script says what to look for in the log and
    checks the log afterwards.
  * **Everything else is checked for real**: the token, the webhook,
    the pending queue, the answer, the document that came with it, what
    the bot remembered, and the log.

Usage:

    # the checks that need nothing but the token
    python3 scripts/smoke_test.py --token $BOT_TOKEN

    # the full round trip (needs a second bot in the same group)
    python3 scripts/smoke_test.py --token $BOT_TOKEN \
        --tester-token $TESTER_BOT_TOKEN --chat -1001234567890

    # on the host, with the bot's own database and log
    python3 scripts/smoke_test.py --token $BOT_TOKEN \
        --db /opt/telegrambot/bot/app/data/conversations.db \
        --log /opt/telegrambot/bot/app/logs/bot.log

Exit code: 0 when every check passed, 1 when one failed, 2 when the
script could not run at all (no token).

Standard library only, on purpose. This script runs on the operator's
host, where `pip install` is not an option (see the system hygiene
rule in the project memory), so it cannot depend on httpx.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://api.telegram.org"

#: The prefix of the diagnostic the bot sends when the model spent its
#: whole budget on reasoning. An answer that starts with it is a
#: failure of the turn, not an answer -- and it is the exact string
#: T-FREEZE-EMPTY-1 is about.
EMPTY_RESPONSE_PREFIX = "[model returned an empty response."

#: Log lines that mean something went wrong. The bot logs real failures
#: at ERROR with the `[ERR ...]` prefix (wave 5 moved them off INFO),
#: so the prefix is the cheap signal; the traceback lines catch the
#: ones that escape the handler.
FATAL_PATTERNS = (
    re.compile(r"\[ERR (photo|doc|text|voice)\]"),
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"Message_too_long"),
    re.compile(r"Message to send is empty"),
    re.compile(r"\[rate_limit\].*window full"),
)

#: The banner every process start writes (dispatch.py). The log file is a
#: bind mount that survives container restarts, so it accumulates the whole
#: history of the box. A smoke test that scans the whole history is a smoke
#: test that is permanently red after the first incident -- and the operator
#: cannot tell "the bot is broken now" from "the bot was broken once". So
#: the log check looks at the CURRENT process only: everything after the
#: last banner. The old lines are not hidden, they are just not this
#: deployment's news.
START_MARKER = "LlamaBot v2 started"

PASS, FAIL, WARN, SKIP = "PASS", "FAIL", "WARN", "SKIP"


class Report:
    """The checklist, and the exit code that comes out of it."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.rows.append((name, status, detail))
        mark = {PASS: "✓", FAIL: "✗", WARN: "!", SKIP: "-"}[status]
        print(f"{mark} {name}" + (f": {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for _, status, _ in self.rows if status == FAIL)

    @property
    def warned(self) -> int:
        return sum(1 for _, status, _ in self.rows if status == WARN)


def api(token: str, method: str, payload: dict | None = None,
        timeout: float = 20.0):
    """One Telegram Bot API call. Returns (ok, result_or_error)."""
    url = f"{API}/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {}
        return False, body.get("description") or f"HTTP {exc.code}"
    except Exception as exc:  # network, DNS, TLS -- all the same here
        return False, f"{type(exc).__name__}: {exc}"
    if not body.get("ok"):
        return False, body.get("description") or "unknown API error"
    return True, body.get("result")


#: The statuses that mean "the request reached the bot". The webhook
#: endpoint refuses a request that carries no secret token with 403
#: (telegram-bot/webhook.py), and refuses a GET with 405. A proxy in front
#: of it answers 502/504 and never gets that far -- and so does a bot
#: that is not running. The status is the difference between "the path is
#: broken now" and "the path works, and the recorded error is history".
WEBHOOK_ALIVE = (401, 403, 405)


def probe_webhook(url: str, timeout: float = 10.0) -> int | None:
    """Ask the registered webhook what it says to a request with no secret.

    The probe carries no secret token, so the bot refuses it (403) before
    it does any work: no update is created, nothing is delivered. The only
    thing measured is whether the request reached the bot. Returns the
    status code, or None when the host did not answer at all.

    urllib raises HTTPError for every status above 399, and 403 is the
    answer we are looking for -- so the error branch is the normal one
    here, not the exception.
    """
    request = urllib.request.Request(
        url, data=b"{}", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except Exception:
        return None


def describe_age(timestamp: int) -> str:
    """How long ago a Unix timestamp was, in words a human reads."""
    if not timestamp:
        return "at an unknown time"
    seconds = max(0, int(time.time()) - int(timestamp))
    if seconds < 90:
        return f"{seconds} s ago"
    minutes = seconds // 60
    if minutes < 90:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} days ago"


def check_token(report: Report, token: str) -> int | None:
    """getMe. The bot's own id, which the round trip needs later."""
    ok, result = api(token, "getMe")
    if not ok:
        report.add("token", FAIL, str(result))
        return None
    report.add("token", PASS,
               f"@{result.get('username')} id={result.get('id')}")
    return result.get("id")


def check_webhook(report: Report, token: str, expect_url: str | None,
                  probe=None) -> None:
    """getWebhookInfo: the transport, the queue, and the subscription.

    `last_error_message` is the LAST RECORDED delivery failure, not the
    current state: it survives a restart and stays until the next
    successful delivery. Reporting it as a live failure is how a smoke
    test goes permanently red over an incident that was fixed hours ago
    -- and then a real regression hides behind the old red. So when an
    error is on record, the path is probed: a bot that refuses the probe
    (403) is alive, and the recorded error is history.
    """
    if probe is None:
        probe = probe_webhook
    ok, info = api(token, "getWebhookInfo")
    if not ok:
        report.add("webhook", FAIL, str(info))
        return
    url = info.get("url") or ""
    if not url:
        report.add("webhook", WARN,
                   "no webhook registered -- the bot is in polling mode")
    elif expect_url and url.rstrip("/") != expect_url.rstrip("/"):
        report.add("webhook", FAIL,
                   f"registered {url!r}, expected {expect_url!r}")
    else:
        report.add("webhook", PASS, url)

    last_error = info.get("last_error_message")
    if not last_error:
        report.add("webhook errors", PASS, "none")
    elif not url:
        report.add("webhook errors", WARN,
                   f"no webhook is registered, so the recorded error is not "
                   f"about the webhook: {last_error}")
    else:
        status = probe(url)
        age = describe_age(info.get("last_error_date") or 0)
        if status in WEBHOOK_ALIVE:
            report.add("webhook errors", WARN,
                       f"a delivery error recorded {age} ({last_error}), but "
                       f"the webhook answers {status} now -- history, not "
                       f"the current state")
        else:
            report.add("webhook errors", FAIL,
                       f"the delivery error recorded {age} ({last_error}) and "
                       f"the webhook does not answer now (status {status})")

    pending = info.get("pending_update_count", 0)
    if pending:
        report.add("pending updates", WARN,
                   f"{pending} waiting -- the bot is behind")
    else:
        report.add("pending updates", PASS, "0")

    allowed = info.get("allowed_updates") or []
    if "edited_message" in allowed:
        # The edit-replace feature was removed on 2026-10-24. The bot
        # ignores edited messages anyway (an explicit guard in the
        # dispatcher), so this is not a defect -- but the subscription
        # is stale, and it survives a bot restart.
        report.add("allowed_updates", WARN,
                   "edited_message is still subscribed; re-register the "
                   "webhook to drop it")
    else:
        report.add("allowed_updates", PASS, ", ".join(allowed) or "default")


#: The command the sandbox check runs. It has to be harmless, it has to
#: work in the agent's shell, and its output has to be something the
#: check can look for.
SANDBOX_PROBE = "printf smoke-ok"
SANDBOX_MARKER = "smoke-ok"

#: Where the bot's own environment file lives on the production host.
#: The deploy runs the smoke test with only BOT_TOKEN in the
#: environment, and the sandbox's address and token live next to it.
DEFAULT_ENV_FILE = "/opt/telegrambot/bot/app/.env"

#: Where the deployment says where the side-car is. The token lives in
#: the .env, but the ADDRESS does not: the compose file states it once,
#: as a default, and the container runs with that default. So the
#: compose file is read for the same reason the .env is read for the
#: token -- it is where the deployment says where the side-car is.
DEFAULT_COMPOSE_FILE = "/opt/telegrambot/bot/app/docker-compose.production.yml"

#: The compose file's own way of saying it:
#: `AGENT_STACK_URL=${AGENT_STACK_URL:-http://127.0.0.1:8090}`
COMPOSE_URL = re.compile(r"AGENT_STACK_URL=\$\{AGENT_STACK_URL:-([^}]+)\}")

#: Where the sandbox stack's own environment file lives on the host. It
#: is the deployment's own knob file: it says where the workspace is,
#: how big it is, and which unit mounts it at boot. The bot's .env is
#: the BOT's file; this one belongs to the stack the bot talks to.
DEFAULT_SANDBOX_ENV_FILE = "/opt/telegrambot/.env.sandbox"

#: Where the bot's sandbox workspace lives when the environment file
#: says nothing about it.
DEFAULT_WORKSPACE_PATH = "/opt/telegrambot/sandbox-workspace"

#: Where the sandbox STACK's own compose file lives on the host. The
#: stack's knobs are stated there -- as defaults the environment file
#: may override -- and that file is the only place the deployment says
#: what its ceilings are.
DEFAULT_SANDBOX_COMPOSE_FILE = (
    "/opt/telegrambot/sandbox/docker-compose.production.yml")

#: Where the contract lives, relative to this script. Two layouts: the
#: repository (scripts/ next to telegram-bot/) and the deployment
#: (scripts/ next to bot/app/, where the deploy puts the release's
#: personal_tools).
CONTRACT_PATHS = (
    "telegram-bot/personal_tools/sandbox_contract.py",
    "personal_tools/sandbox_contract.py",
    "bot/app/personal_tools/sandbox_contract.py",
)

#: And where it lives on the production host, when this script runs
#: from somewhere else entirely.
DEFAULT_CONTRACT_FILE = (
    "/opt/telegrambot/bot/app/personal_tools/sandbox_contract.py")

#: The knobs the bot's claims about the side-car are derived from.
#:
#: The knob is the DEPLOYMENT's; the number is the BOT's belief; the
#: check is that the two are the same thing. The unit says how the
#: deployment writes the knob: sizes with a suffix, seconds without one.
#:
#: The file policy and the transport ceiling are two different things
#: (the rule and the pipe), and the pipe is stated on two services --
#: the agent's own door and the proxy's body guard -- so both are
#: checked: a proxy narrower than the agent would refuse what the agent
#: accepted, and the refusal would talk about bytes on the wire
#: instead of about the file.
POLICY_KNOBS = (
    ("file policy", "AGENT_BINARY_LIMIT",
     "SANDBOX_FILE_POLICY_BYTES", "bytes"),
    ("upload ceiling (agent)", "AGENT_UPLOAD_MAX_BYTES",
     "SANDBOX_UPLOAD_MAX_BYTES", "bytes"),
    ("upload ceiling (proxy)", "OPENAPI_PROXY_UPLOAD_MAX_BYTES",
     "SANDBOX_UPLOAD_MAX_BYTES", "bytes"),
    ("exec ceiling", "AGENT_EXEC_TIMEOUT",
     "EXEC_TIMEOUT_SECONDS", "seconds"),
    ("mcp read budget", "AGENT_MCP_MAX_READ_BYTES",
     "MCP_MAX_READ_BYTES", "bytes"),
)


def read_env_file(path: str) -> dict:
    """KEY=VALUE pairs from a .env file, without executing anything."""
    values: dict = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            body = handle.read()
    except OSError:
        return values
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def compose_default_url(path: str) -> str | None:
    """The side-car's address, as the deployment's own compose file says it.

    Measured on the production host, 2026-12-06: the .env carried the
    sandbox's TOKEN and said nothing about where the side-car is. The
    address is in the compose file, once, as a default -- and the bot
    container runs with that default. A first version of this check read
    the .env alone and reported SKIP on the very host that has a
    sandbox, which is the one thing a guard must not do.
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            body = handle.read()
    except OSError:
        return None
    found = COMPOSE_URL.search(body)
    return found.group(1).strip() if found else None


def sandbox_config(url: str | None, token: str | None,
                   env_file: str | None,
                   compose_file: str | None = None
                   ) -> tuple[str | None, str | None]:
    """Where the sandbox's address and token come from.

    The environment wins: the deploy runs the smoke test with the bot's
    own environment, and an operator who runs it by hand can say which
    sandbox they mean. The bot's .env is the next fallback, because the
    production host's deploy exports only BOT_TOKEN. The compose file
    is the last one, and it is the one that carries the ADDRESS on the
    production host. A file that is not there is not an error -- it
    just means this host has no sandbox to check.
    """
    if not (url and token) and env_file:
        values = read_env_file(env_file)
        url = url or values.get("AGENT_STACK_URL")
        token = token or values.get("AGENT_STACK_TOKEN")
    if not url and compose_file:
        url = compose_default_url(compose_file)
    return url, token


def check_sandbox(report: Report, url: str, token: str,
                  timeout: float = 30.0) -> None:
    """The shell has to answer, not merely to exist.

    The bot's chat keeps working when the sandbox is dead: the search,
    the model, the memory, the answer -- all of it is up. Only the shell
    is gone, and the user finds out by asking for a command. Measured on
    the production host, 2026-12-06: the agent crash-looped for hours
    (262 restarts, exit 2) because its workspace's ceiling was not a
    fact, and nothing in the bot said so.

    So the smoke test asks the side-car itself, the way the bot does:
    the same URL, the same bearer token, the same /bash. A command that
    comes back with exit 0 proves the whole chain -- proxy, agent,
    workspace, command -- is alive.
    """
    payload = json.dumps({"command": SANDBOX_PROBE,
                          "timeout": 30}).encode("utf-8")
    request = urllib.request.Request(
        f"{url.rstrip('/')}/bash", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        report.add("sandbox", FAIL,
                   f"the side-car refused the probe: HTTP {exc.code} "
                   f"{raw[:120]}")
        return
    except Exception as exc:  # network, DNS, TLS -- all the same here
        report.add("sandbox", FAIL,
                   f"the side-car is not answering: {type(exc).__name__}: {exc}")
        return
    if not isinstance(body, dict):
        report.add("sandbox", FAIL,
                   "the side-car answered with something that is not a result")
        return
    if body.get("exit_code") != 0:
        report.add("sandbox", FAIL,
                   f"the command failed: exit_code={body.get('exit_code')} "
                   f"{str(body.get('stderr') or body.get('error') or '')[:120]}")
        return
    if SANDBOX_MARKER not in str(body.get("stdout") or ""):
        report.add("sandbox", FAIL,
                   f"the command ran but said nothing: "
                   f"{str(body.get('stdout'))[:120]!r}")
        return
    report.add("sandbox", PASS,
               f"the shell answered: exit 0, {body.get('duration_ms')} ms")


def workspace_owner_name(workspace_path: str) -> str:
    """The unit that owns a workspace, named after the workspace's path.

    The sandbox stack names its unit after the path it owns, so two
    deployments on one host get two units and neither can take the
    other's away (the stack's own history, 2026-12-05). This is that
    rule, mirrored: the deploy has to be able to name the owner even on
    a host whose environment file the stack's installer has not written
    yet.
    """
    base = workspace_path.rstrip("/")
    if base.endswith("/sandbox-workspace"):
        base = base[: -len("/sandbox-workspace")]
    base = base.rsplit("/", 1)[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")
    return f"owbs-workspace-{slug or 'workspace'}.service"


def _run(args: list[str]) -> tuple[int, str]:
    """Run a command, and give back its code and its output."""
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              timeout=20)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def check_ceiling(report: Report, env_file: str | None = None,
                  run=None) -> None:
    """The workspace's ceiling has an owner, and the owner is a fact.

    The ceiling is a filesystem of a fixed size, mounted on the host and
    bound into the container as a volume. The bind captures whatever is
    at the mount point when the container is created, so the owner has
    to mount it BEFORE the daemon brings the containers up -- and the
    owner has to be ENABLED, or a reboot loses the ceiling and the
    stack comes up against a plain directory on the host's disk.

    Measured on the production host, 2026-12-05 and 2026-12-06: the
    agent crash-looped 262 times against a 1.8 TB directory where a
    4 GiB filesystem had been promised, and the bot said nothing -- the
    chat kept working, only the shell was gone. The deploy is the one
    place that can see the owner, so the deploy asks.
    """
    if run is None:
        if shutil.which("systemctl") is None:
            report.add("ceiling", SKIP, "this host has no systemd")
            return
        run = _run
    path = env_file or DEFAULT_SANDBOX_ENV_FILE
    if not os.path.exists(path):
        report.add("ceiling", SKIP,
                   f"no sandbox environment file at {path} -- this host "
                   "has no sandbox stack to check")
        return
    values = read_env_file(path)
    workspace = (values.get("AGENT_WORKSPACE_PATH")
                 or DEFAULT_WORKSPACE_PATH)
    owner = (values.get("AGENT_WORKSPACE_UNIT")
             or workspace_owner_name(workspace))

    code, _out = run(["systemctl", "is-enabled", owner])
    if code != 0:
        report.add("ceiling", FAIL,
                   f"the ceiling of {workspace} has no enabled owner "
                   f"({owner}) -- a reboot would bring the stack up "
                   "against a plain directory")
        return
    code, unit_text = run(["systemctl", "cat", owner])
    if "Before=docker.service" not in unit_text:
        report.add("ceiling", FAIL,
                   f"{owner} does not run before docker.service -- the "
                   "daemon may bring the containers up against a plain "
                   "directory")
        return
    code, source = run(["findmnt", "-n", "-o", "SOURCE", "--mountpoint",
                         workspace])
    source = (source or "").strip()
    if code != 0 or not source:
        report.add("ceiling", FAIL,
                   f"{workspace} is not a mount point -- the ceiling is "
                   "a promise, not a fact")
        return
    report.add("ceiling", PASS,
               f"{owner} is enabled and runs before docker.service; "
               f"{workspace} is on {source}")


def load_contract(path: str | None = None):
    """The contract the bot believes in, and the file it came from.

    The numbers the bot acts on live in ONE file -- the contract. A
    check that copied them into itself would be a second copy, and a
    second copy is how a number drifts away from the thing it
    describes. So the check reads the contract itself, from wherever
    this script runs.

    The contract is standalone: it imports nothing, so it loads from a
    path without a package around it.
    """
    candidates = []
    if path:
        candidates.append(path)
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        for relative in CONTRACT_PATHS:
            candidates.append(os.path.normpath(os.path.join(here, relative)))
        candidates.append(DEFAULT_CONTRACT_FILE)
    for candidate in candidates:
        if not os.path.isfile(candidate):
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                "sandbox_contract", candidate)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception:
            continue
        return module, candidate
    return None, None


def parse_size(text: str) -> int | None:
    """``"50m"`` -> 52428800; ``"2048k"`` -> 2097152; ``"3600"`` -> 3600.

    The deployment writes its sizes with a suffix and its seconds
    without one, and a reader that only understood one of the two would
    come back empty-handed and blame the file.
    """
    value = str(text).strip().lower().strip('"').strip("'")
    if not value:
        return None
    factor = 1
    if value.endswith("k"):
        factor, value = 1024, value[:-1]
    elif value.endswith("m"):
        factor, value = 1024 * 1024, value[:-1]
    elif value.endswith("g"):
        factor, value = 1024 * 1024 * 1024, value[:-1]
    try:
        return int(value) * factor
    except ValueError:
        return None


#: ``KEY=${KEY:-value}`` -- the compose file's own way of saying a
#: knob's default. A value that is itself a substitution is not a
#: default this check can read, so it is left out.
COMPOSE_KNOB = re.compile(r"\$\{(?P<key>[A-Z0-9_]+):-(?P<value>[^}]+)\}")


def compose_knob_defaults(path: str) -> dict:
    """The defaults the compose file states, as a mapping."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            body = handle.read()
    except OSError:
        return {}
    found: dict = {}
    for match in COMPOSE_KNOB.finditer(body):
        value = match.group("value").strip()
        if "${" in value:
            continue
        found.setdefault(match.group("key"), value)
    return found


def deployment_knob(key: str, env_values: dict,
                    compose_defaults: dict) -> tuple[str | None, str | None]:
    """What the deployment says a knob is, and where it said it.

    The environment file wins -- it is the operator's file, and it is
    what the containers actually run with. The compose file's default
    is the fallback, because that is where the deployment states a knob
    it does not override.
    """
    value = (env_values.get(key) or "").strip()
    if value:
        return value, "the environment file"
    value = (compose_defaults.get(key) or "").strip()
    if value:
        return value, "the compose file's default"
    return None, None


def check_deployment_policy(report: Report, contract=None,
                            contract_path: str | None = None,
                            env_file: str | None = None,
                            compose_file: str | None = None) -> None:
    """The deployment has to say so.

    The bot believes in four numbers about the side-car it talks to: the
    file policy, the transport ceiling, the command's time budget and
    the MCP read budget. They live in the contract -- and the contract
    is the bot's own BELIEF. The deployment states them in its own
    files: the knobs in the stack's environment file, and the defaults
    in the stack's compose file.

    Nothing compared the two. The tripwire in the repository compares
    the contract with the PINNED side-car's source, which is the code
    -- and the code is not what runs on the host: the host runs a
    DEPLOYMENT, and a deployment can set a knob the code does not
    carry. So a belief can be right about the code and wrong about the
    deployment, and the bot would keep telling the user a ceiling that
    the deployment moved.

    So the deploy asks the deployment. A knob the deployment does not
    state is a visible SKIP, never a quiet pass: a host with no sandbox
    stack has nothing to check, and it has to say so out loud.
    """
    if contract is None:
        contract, contract_path = load_contract(contract_path)
    if contract is None:
        report.add("deployment policy", SKIP,
                   "the contract was not found (looked in "
                   + ", ".join(CONTRACT_PATHS)
                   + ") -- the bot's belief about the deployment cannot "
                     "be checked here")
        return
    env_path = env_file or DEFAULT_SANDBOX_ENV_FILE
    compose_path = compose_file or DEFAULT_SANDBOX_COMPOSE_FILE
    env_values = read_env_file(env_path)
    compose_defaults = compose_knob_defaults(compose_path)
    for label, knob, name, unit in POLICY_KNOBS:
        value, where = deployment_knob(knob, env_values, compose_defaults)
        if value is None:
            report.add(f"policy: {label}", SKIP,
                       f"the deployment states no {knob} -- the bot's {name} "
                       "cannot be checked here")
            continue
        actual = parse_size(value)
        expected = getattr(contract, name, None)
        if actual is None or expected is None:
            report.add(f"policy: {label}", SKIP,
                       f"{knob}={value} could not be read as a number -- "
                       f"the bot's {name} cannot be checked here")
            continue
        if actual != expected:
            report.add(f"policy: {label}", FAIL,
                       f"{knob} is {value} ({actual} {unit}) and the bot "
                       f"believes in {expected} {unit} -- the deployment "
                       "and the bot disagree")
            continue
        report.add(f"policy: {label}", PASS,
                   f"{knob}={value} ({actual} {unit}), from {where}")


def check_roundtrip(report: Report, tester_token: str, chat_id: str,
                    bot_id: int | None, probe: str, timeout: float) -> None:
    """The round trip: probe in, answer out, both over the real API.

    The tester sends, the bot under test answers, and the tester reads
    the answer with getUpdates. Only the tester polls: the bot under
    test must not be polled by anybody else, or the script would steal
    its updates.
    """
    ok, sent = api(tester_token, "sendMessage",
                   {"chat_id": chat_id, "text": probe})
    if not ok:
        report.add("round trip", FAIL,
                   f"the tester bot could not send: {sent}. Is it in the "
                   f"chat, and can it talk there?")
        return
    probe_id = sent.get("message_id")

    deadline = time.monotonic() + timeout
    answer = None
    document = None
    while time.monotonic() < deadline:
        ok, updates = api(tester_token, "getUpdates",
                          {"timeout": 20, "allowed_updates": ["message"]})
        if not ok:
            report.add("round trip", FAIL,
                       f"getUpdates failed: {updates}. A bot with a "
                       f"webhook cannot use getUpdates.")
            return
        for update in updates or []:
            message = update.get("message") or {}
            if message.get("message_id") == probe_id:
                continue
            sender = message.get("from") or {}
            if bot_id is not None and sender.get("id") != bot_id:
                continue
            if str(message.get("chat", {}).get("id")) != str(chat_id):
                continue
            if "document" in message:
                document = message["document"]
            if "text" in message:
                answer = message["text"]
                break
        if answer is not None:
            break
    if answer is None:
        report.add("round trip", FAIL,
                   f"no answer within {timeout:.0f}s"
                   + (f" (a document arrived: {document.get('file_name')})"
                      if document else ""))
        return
    if answer.startswith(EMPTY_RESPONSE_PREFIX):
        report.add("round trip", FAIL,
                   "the answer is the empty-response diagnostic, not an "
                   "answer (T-FREEZE-EMPTY-1)")
        return
    report.add("round trip", PASS,
               f"{len(answer)} chars: {answer[:80]!r}")
    if document:
        report.add("answer file", PASS,
                   f"document {document.get('file_name')} "
                   f"({document.get('file_size')} bytes)")
    else:
        report.add("answer file", SKIP,
                   "no document in the answer -- expected only for a "
                   "probe that asks for code")


def check_database(report: Report, path: str, chat_id: str | None) -> None:
    """What the bot remembered, read from its own database.

    The chat gets the prose and the history keeps the whole answer --
    two different strings on purpose (2026-10-24). This checks that the
    assistant turn exists, is not empty, and that the code the model
    wrote is still in it.
    """
    if not os.path.exists(path):
        report.add("database", FAIL, f"{path} does not exist")
        return
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        report.add("database", FAIL, f"{type(exc).__name__}: {exc}")
        return
    try:
        if chat_id:
            rows = conn.execute(
                "SELECT id, role, content, created_at FROM messages "
                "WHERE chat_id = ? AND role = 'assistant' "
                "ORDER BY id DESC LIMIT 3", (chat_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, role, content, created_at FROM messages "
                "WHERE role = 'assistant' ORDER BY id DESC LIMIT 3"
            ).fetchall()
        if not rows:
            report.add("database", WARN,
                       "no assistant turns -- has the bot answered at all?")
            return
        last = rows[0]
        try:
            payload = json.loads(last["content"])
        except ValueError:
            payload = {}
        content = payload.get("content") or ""
        if not content.strip():
            report.add("database", FAIL,
                       f"assistant turn {last['id']} is empty")
            return
        has_code = "```" in content
        report.add("database", PASS,
                   f"last assistant turn {last['id']}: {len(content)} chars"
                   + (" (contains a code block)" if has_code else ""))
        if chat_id:
            report.add("database (chat)", PASS,
                       f"{len(rows)} assistant turn(s) in chat {chat_id}")
        try:
            summarised = conn.execute(
                "SELECT count(*) FROM summaries").fetchone()[0]
            report.add("summaries", PASS,
                       f"{summarised} chunk summarie(s) in the database")
        except sqlite3.Error:
            report.add("summaries", SKIP,
                       "no summaries table -- summarise strategy off")
    finally:
        conn.close()


def current_run_lines(lines: list[str]) -> list[str]:
    """Only the lines the CURRENT process wrote.

    The log file is a bind mount: it outlives the container. Everything
    before the last startup banner belongs to a previous life of the bot.
    Keeping that history in the window means one old traceback fails every
    future smoke test, which trains the operator to ignore the one check
    that is supposed to be loud.
    """
    for index in range(len(lines) - 1, -1, -1):
        if START_MARKER in lines[index]:
            return lines[index:]
    return lines


def check_log(report: Report, path: str) -> None:
    """The log: the failures that would not show up as a failed answer."""
    if not os.path.exists(path):
        report.add("log", FAIL, f"{path} does not exist")
        return
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        lines = current_run_lines(handle.readlines())[-2000:]
    hits = []
    for line in lines:
        for pattern in FATAL_PATTERNS:
            if pattern.search(line):
                hits.append(line.strip()[:160])
                break
    if hits:
        report.add("log", FAIL,
                   f"{len(hits)} suspicious line(s) since the last start; "
                   f"last: {hits[-1]}")
    else:
        report.add("log", PASS,
                   f"{len(lines)} lines since the last start, nothing suspicious")


def manual_items() -> None:
    """What a script cannot do, said out loud instead of skipped."""
    print()
    print("manual (a script cannot do these):")
    print("  - Stop button: click it on a running turn, then check the log:")
    print("      grep -E 'abort_event set|ABORTED by user via Stop|no abort_event' bot.log")
    print("      'abort_event set' = stopped; 'no abort_event' = the turn was already over")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Real Telegram round trip against a real bot.")
    parser.add_argument("--token", default=os.environ.get("BOT_TOKEN"),
                        help="the bot under test (default: $BOT_TOKEN)")
    parser.add_argument("--tester-token",
                        default=os.environ.get("SMOKE_TESTER_BOT_TOKEN"),
                        help="a second bot in the same chat, for the "
                             "round trip (default: $SMOKE_TESTER_BOT_TOKEN)")
    parser.add_argument("--chat", default=os.environ.get("SMOKE_TEST_ID"),
                        help="the chat id for the round trip "
                             "(default: $SMOKE_TEST_CHAT)")
    parser.add_argument("--probe",
                        default="Ответь одним предложением: что ты умеешь?",
                        help="the message the tester sends")
    parser.add_argument("--timeout", type=float, default=120.0,
                        help="how long to wait for the answer")
    parser.add_argument("--db", default=None,
                        help="the bot's conversations.db, for the memory check")
    parser.add_argument("--log", default=None,
                        help="the bot's log file, for the health check")
    parser.add_argument("--expect-webhook",
                        default=os.environ.get("WEBHOOK_URL"),
                        help="the webhook URL the bot is supposed to have "
                             "(default: $WEBHOOK_URL)")
    parser.add_argument("--sandbox-url",
                        default=os.environ.get("AGENT_STACK_URL"),
                        help="the sandbox side-car's base URL "
                             "(default: $AGENT_STACK_URL)")
    parser.add_argument("--sandbox-token",
                        default=os.environ.get("AGENT_STACK_TOKEN"),
                        help="the sandbox side-car's bearer token "
                             "(default: $AGENT_STACK_TOKEN)")
    parser.add_argument("--env-file", default=DEFAULT_ENV_FILE,
                        help="the bot's .env, where the sandbox's address and "
                             "token live when they are not in the environment")
    parser.add_argument("--compose-file", default=DEFAULT_COMPOSE_FILE,
                        help="the deployment's compose file, where the "
                             "sandbox's address is stated when neither the "
                             "environment nor the .env says where it is")
    parser.add_argument("--sandbox-env-file",
                        default=DEFAULT_SANDBOX_ENV_FILE,
                        help="the sandbox stack's own environment file, "
                             "where the workspace's path and the unit that "
                             "mounts it are named")
    parser.add_argument("--sandbox-compose-file",
                        default=DEFAULT_SANDBOX_COMPOSE_FILE,
                        help="the sandbox stack's compose file, where the "
                             "deployment states the knobs the bot believes "
                             "in")
    parser.add_argument("--contract", default=None,
                        help="the contract module -- the bot's own belief "
                             "about the sandbox; found on its own when not "
                             "given")
    args = parser.parse_args(argv)

    print("=" * 68)
    print("llamabot smoke test -- the real API, no mocks")
    print("=" * 68)
    print()

    if not args.token:
        print("no token: pass --token or set BOT_TOKEN", file=sys.stderr)
        return 2

    report = Report()
    bot_id = check_token(report, args.token)
    if bot_id is None:
        print()
        print("the token does not work -- nothing else can be checked")
        return 1

    check_webhook(report, args.token, args.expect_webhook)

    if args.tester_token and args.chat:
        check_roundtrip(report, args.tester_token, args.chat, bot_id,
                        args.probe, args.timeout)
    else:
        missing = []
        if not args.tester_token:
            missing.append("--tester-token")
        if not args.chat:
            missing.append("--chat")
        report.add("round trip", SKIP,
                   "needs a second bot in the same chat: missing "
                   + ", ".join(missing))

    if args.db:
        check_database(report, args.db, args.chat)
    else:
        report.add("database", SKIP, "no --db given")

    if args.log:
        check_log(report, args.log)
    else:
        report.add("log", SKIP, "no --log given")

    sandbox_url, sandbox_token = sandbox_config(
        args.sandbox_url, args.sandbox_token, args.env_file,
        args.compose_file)
    if sandbox_url and sandbox_token:
        check_sandbox(report, sandbox_url, sandbox_token)
    else:
        report.add("sandbox", SKIP,
                   "the sandbox is not configured here (no AGENT_STACK_URL "
                   "in the environment, the .env or the compose file, and no "
                   "AGENT_STACK_TOKEN)")

    check_ceiling(report, args.sandbox_env_file)
    check_deployment_policy(report, contract_path=args.contract,
                            env_file=args.sandbox_env_file,
                            compose_file=args.sandbox_compose_file)

    manual_items()

    print()
    print(f"{len(report.rows)} checks: "
          f"{sum(1 for _, s, _ in report.rows if s == PASS)} passed, "
          f"{report.failed} failed, {report.warned} warnings")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
