"""What the bot believes about the sandbox it talks to. One place.

The bot says two kinds of thing about the sandbox: what it *does* (HTTP
routes, a bearer token, a file door) and what it *is* (a hardened
container, a non-root user, a wall the model cannot cross). The second
kind used to live in a hand-written sentence in a docstring, and the
sentence outlived the sandbox.

On 2026-10-25 the operator turned the sandbox's privilege mode on
(sandbox v2.8.0): a command inside the sandbox's container can become
root there. The bot's docstring still described the container as
non-root with an empty capability set and no-new-privileges -- all
three false from that moment -- and nothing in the tree noticed. A
claim in a docstring that nobody checks is not a claim; it is a finding
nobody wrote down.

On 2026-10-26 the operator gave the production deployment a writable
rootfs as well (sandbox v2.10.0, `AGENT_READ_ONLY=false`): a
privileged root that cannot write a byte of the filesystem cannot
install a package, and apt-get is exactly what a privileged root is
for. The container stays the perimeter -- the writable layer dies with
the container.

THE MODEL'S READ BUDGET (v2.13.0, 2026-10-27)
The bot imports the side-car's MCP door, and one of the tools on that
door reads a whole file into the model's context. The side-car's
binary limit (50 MiB) is the right limit for a download, and the wrong
one for a prompt: one MCP read could cost the machine about 117 MiB of
RAM for an answer a text model has no use for. So the side-car gave
that door a budget of its own -- `AGENT_MCP_MAX_READ_BYTES`, 1 MiB by
default -- and a refusal that names the file's size and the limit
instead of a truncated file. The HTTP door kept its own limit: the
bytes land in a file there.

The bot's claim about the side-car moves with the side-car, and the
tripwire checks it against the pinned source -- which is why the pin
and this number cannot drift apart: the pin is v2.33.0, and v2.13.0
is where the budget exists.

THE DOOR TAKES FILES IN AS WELL AS OUT (v2.15.0, 2026-10-29)
The door used to open outwards only. A file that arrived in the chat
could not reach the sandbox at all: the chat had no way in, and the
refusal the operator got was the whole answer. v2.15.0 gave the door
its other half (`POST /files`), and the bot got a courier
(`personal_tools/file_upload.py`).

A file coming IN has two ceilings, and they are different kinds of
thing: the file policy (what the side-car is willing to keep) and the
transport ceiling (how many bytes the path will carry). The bot
believes both numbers, and the tripwire reads them out of the pinned
side-car's own source, because a ceiling the bot does not know about
is a ceiling the bot cannot stay under.

So the posture lives here, once:

* `SANDBOX_PINNED_VERSION` -- the tag this repo pins as a submodule.
  `tests/test_sandbox_contract.py` reads the pin out of the tree and
  the version out of the submodule's own source, and compares them with
  this number, so one of the three cannot move without the others.
* `PRIVILEGE_MODE` -- whether a command may become root inside the
  sandbox's container. The sandbox has supported it since v2.8.0; the
  operator turned it on for the production deployment on 2026-10-25.
* `SANDBOX_POSTURE` -- the paragraph the operator-facing documents
  quote verbatim, so the prose cannot say something else than the code
  believes.
* `SUDO_POLICY` -- the sentence the *model* reads, inside the
  `bash_command` tool description.
* `EXEC_TIMEOUT_SECONDS` and the two numbers derived from it -- the
  command's time budget, which the side-car's proxy owns as a knob and
  the bot has to stay strictly above.

THE STDIN TRAP IS GONE (v2.10.2, 2026-10-26)
The side-car runs a command in a tmux pane and knows the command is
over because a marker it printed shows up in the pane. A command that
reads standard input used to read that marker instead: apt-get does it
through debconf, and the answer was lost even though the command itself
finished in a second. The side-car fixed it -- the command now runs
inside a brace group whose stdin is /dev/null, so it reads EOF and the
protocol stays intact.

So the bot's tool description no longer carries the warning, and no
sentence here tells the model to write `< /dev/null`: a warning for a
bug that no longer exists is a stale claim about the side-car, and it
teaches the model a workaround it does not need. The history stays in
this docstring, where it belongs.

The model-facing sentence is the interesting one. The tool description
used to say "Do NOT use it for: anything that would need sudo", and the
model read that as a wall. It is not a wall any more: with the privilege
mode on, sudo works inside the sandbox. A policy the model believes is a
wall stops being a policy the moment the model tries it and succeeds --
so the description now says what is true and keeps the rule: sudo is
available in there, and the bot does not want it used.

Everything else that talks about the posture -- the docstrings, the
documents -- points here instead of restating it. Restating is how the
sentence went stale in the first place.
"""
from __future__ import annotations

__all__ = [
    "SANDBOX_REPO",
    "SANDBOX_PINNED_VERSION",
    "SANDBOX_FILE_POLICY_BYTES",
    "SANDBOX_UPLOAD_MAX_BYTES",
    "PRIVILEGE_MODE_SUPPORTED",
    "PRIVILEGE_MODE",
    "WRITABLE_ROOTFS",
    "SANDBOX_POSTURE",
    "SANDBOX_POSTURE_LINES",
    "SUDO_POLICY",
    "EXEC_TIMEOUT_SECONDS",
    "EXEC_TIMEOUT_PHRASE",
    "PROXY_WAIT_GRACE_SECONDS",
    "CLIENT_TIMEOUT_SECONDS",
    "MCP_MAX_READ_BYTES",
    "MCP_FILE_DOOR_TOOL",
]

SANDBOX_REPO = "vaskes/OpenWebUI-bash-sandbox"

# The tag this repo pins as a submodule. Keep it equal to the pin in the
# tree and to the version the submodule's own source declares: a bump of
# one without the others is a red test, not a quiet drift.
#
# v2.33.0 (2026-12-05) is the version this repository pins: the door
# takes files IN as well as out (POST /files), so a file that arrives
# in the chat can reach the sandbox instead of stopping at a refusal,
# and the workspace's ceiling has a boot owner -- the unit that mounts
# it before the daemon brings the containers up.
#
# The deployment caught up before the pin did: the production side-car
# runs this very commit (b9588df2, tagged v2.33.0), and its proxy
# relays the upload half of the door. The pin names the tag, the tree's
# gitlink names the commit behind it, and the tripwire checks the pin
# against the source the submodule is checked out from -- so the claim
# cannot drift away from the tree it describes.
#
# What moved with the pin, and what did not: the exec range, the MCP
# read budget, the file policy and the transport ceiling are read out
# of the pinned source by the tripwires below, so a number that moved
# here moves in the claim with it.
SANDBOX_PINNED_VERSION = "2.33.0"


# === the upload door's two ceilings ===
#
# A file coming IN has two ceilings, and they are different kinds of
# thing. Getting them mixed up is how a limit becomes a lie.
#
# * The FILE POLICY is what the side-car is willing to keep. It is the
#   binary limit (`AGENT_BINARY_LIMIT`), and the agent's upload door
#   enforces it while the bytes arrive: a body past the policy is
#   refused with 413 and the file never lands.
#
# * The TRANSPORT CEILING is how many bytes the path itself will carry.
#   It is a separate knob per service (`AGENT_UPLOAD_MAX_BYTES` in the
#   agent, `OPENAPI_PROXY_UPLOAD_MAX_BYTES` in the proxy), because the
#   proxy's global body guard is 2 MB for every other door -- the upload
#   door got its own, or a large file would be cut off before it ever
#   reached the route.
#
# The transport ceiling has to sit ABOVE the file policy. A ceiling
# below the policy is a transport that refuses what the door would have
# accepted: the policy is the rule, the transport is the pipe, and a
# pipe narrower than the rule quietly lowers the rule.
#
# The bot's own ceiling (MAX_DOC_BYTES) has to sit under the policy for
# the same reason, one layer up: a bot that accepts more than the
# sandbox keeps hands the user a 413 from a service they never named.
#
# Measured on the production deployment, 2026-10-29:
#   agent:  AGENT_BINARY_LIMIT=50m        -> 52 428 800
#   agent:  AGENT_UPLOAD_MAX_BYTES=64m    -> 67 108 864
#   proxy:  OPENAPI_PROXY_UPLOAD_MAX_BYTES=67108864 -> 67 108 864

#: The file policy of the deployment this bot talks to: what the
#: side-car is willing to keep. A deployment fact -- the side-car ships
#: it at 2 MiB (`AGENT_BINARY_LIMIT=2048k`) and the production
#: deployment raises it to 50 MiB. It is also the ceiling the upload
#: door enforces (413 above it).
SANDBOX_FILE_POLICY_BYTES = 50 * 1024 * 1024

#: The transport ceiling of one upload, on both services. This one is
#: the side-car's own default, so it is the same in the deployment and
#: in the pinned source the tripwire reads.
SANDBOX_UPLOAD_MAX_BYTES = 64 * 1024 * 1024


def _version_tuple(value: str) -> tuple[int, ...]:
    """``"2.9.1"`` -> ``(2, 9, 1)``; anything unparseable -> ``()``."""
    parts: list[int] = []
    for chunk in value.strip().split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


# The privilege mode exists since sandbox v2.8.0: the image ships sudo
# and a NOPASSWD rule, so a command can become root inside the
# container. Before that, no sandbox could, and the bot's prose said so.
PRIVILEGE_MODE_SUPPORTED = _version_tuple(SANDBOX_PINNED_VERSION) >= (2, 8, 0)

# Whether it is ON in the deployment this bot talks to. It is a
# deployment fact, not a version fact: the sandbox ships with the mode
# off (the image build argument defaults to 0), and the operator turned
# it on for the production deployment on 2026-10-25 --
# AGENT_ALLOW_SUDO=1, AGENT_NO_NEW_PRIVILEGES=false,
# AGENT_CAP_DROP=SYS_ADMIN in the side-car's env file.
#
# A deployment that leaves the mode off gets a bot whose description says
# sudo works there: the model tries, gets "not allowed", and moves on.
# The sentence is about the sandbox's capability, which the pinned
# version has; the deployment decides whether it is switched on.
PRIVILEGE_MODE = True

# Whether the container's root filesystem is writable in the deployment
# this bot talks to. A deployment fact too, and a knob the sandbox
# added in v2.10.0: `read_only: "${AGENT_READ_ONLY:-true}"`. The stock
# posture is a read-only rootfs; the production deployment sets
# AGENT_READ_ONLY=false, because a privileged root that cannot write a
# byte of the filesystem cannot install a package (apt-get writes to
# /var/lib/apt/lists, /var/lib/dpkg and /usr). The container is still
# the perimeter: the writable layer dies with the container.
WRITABLE_ROOTFS = True

# The operator-facing paragraph, one sentence per line. The documents
# quote these lines verbatim -- a tripwire checks that they still carry
# them -- so the prose cannot drift away from what the code believes.
# A paraphrase would be a second copy, and a second copy is how the
# sentence went stale in the first place.
SANDBOX_POSTURE_LINES = (
    "The side-car runs in a container whose rootfs is writable in this "
    "deployment (AGENT_READ_ONLY=false), so a root inside it can install "
    "packages; /workspace is the workspace mount, and the host's "
    "ssh-keys are mounted read-only.",
    "The agent's own process runs as uid 1000 and the container drops "
    "SYS_ADMIN, so there are no mounts and no namespaces to be had from "
    "inside.",
    "The privilege mode is ON: a command may become root inside the "
    "container, so the container is the perimeter and what is inside it "
    "is the blast radius.",
)
SANDBOX_POSTURE = " ".join(SANDBOX_POSTURE_LINES)


# === the command's time budget ===

#: The longest a single command may run in the sandbox. Since v2.10.2
#: this is a knob on the side-car's proxy: `AGENT_EXEC_TIMEOUT`
#: (5..3600 since the side-car v2.14.0, default 60). The proxy asks the
#: agent for this limit, and the agent answers `timed_out: true` with
#: the output it managed to produce when the limit is up.
#:
#: 2026-10-27: the operator measured the limit from the inside -- a
#: command was cut off at a minute, and the output it had already
#: produced went with it -- and ruled that the ceiling should be an
#: hour. The production deployment raises the side-car's knob to 3600,
#: and this number follows it: the bot's own HTTP timeout has to be
#: larger than the proxy's wait, or the bot drops the answer the proxy
#: is still holding.
EXEC_TIMEOUT_SECONDS = 3600

#: The limit as the words the model reads. The description quotes these
#: words, so the number and the sentence cannot drift apart: a tripwire
#: checks that the phrase means the number, and another that the
#: description carries the phrase and not some other limit.
EXEC_TIMEOUT_PHRASE = "an hour"

#: How much longer the proxy waits for the agent than the limit it
#: asked for. Before v2.10.2 both numbers were 60: the agent answered
#: at the very moment the proxy stopped listening, so the answer that
#: said "this timed out" was thrown away and the caller saw a transport
#: error with an empty reason -- which sent the operator to the network
#: instead of to the clock.
PROXY_WAIT_GRACE_SECONDS = 15

#: How many bytes one MCP `read_file` may put into a model's context.
#: Since v2.13.0 the side-car owns that budget: `AGENT_MCP_MAX_READ_BYTES`
#: (0 .. 64 MiB, 1 MiB by default). Before it, the effective ceiling was
#: the deployment's binary limit -- 50 MiB -- and one call read that much
#: into memory and base64-encoded it, about 117 MiB of RAM for an answer
#: a text model cannot use.
#:
#: A deployment fact, like the other two above: the side-car ships the
#: knob with that default, and the production deployment does not
#: override it. The HTTP door's own limit is a different axis -- there
#: the bytes land in a file on the caller's disk, not in a prompt.
MCP_MAX_READ_BYTES = 1024 * 1024

#: The side-car's own name for the tool that reads a file out of the
#: workspace. Measured on the deployed side-car v2.33.0 (and on every
#: version since v2.12.1): `tools/list` offers `bash`, `read_file`,
#: `file_info` and `delete_file` -- the same list config.py names. The
#: bot shows the tool to the model as `<server>_read_file`, and that is
#: the name the model has to call.
#:
#: It is here because this module is what the bot BELIEVES about the
#: sandbox it talks to, and this is a belief about the sandbox's tool
#: surface: the name is the side-car's, and the bot only prefixes it.
MCP_FILE_DOOR_TOOL = "read_file"

#: The bot's own HTTP timeout. It has to be strictly larger than the
#: proxy's wait (the limit plus the grace), or the bot gives up before
#: the proxy does and the answer is lost again -- one layer up. The
#: margin on top is for the trip between the two.
CLIENT_TIMEOUT_SECONDS = (
    EXEC_TIMEOUT_SECONDS + PROXY_WAIT_GRACE_SECONDS + 15
)


def _sudo_policy() -> str:
    """The sentence the model reads, inside the tool description.

    It is a policy, and it says so. The sandbox can do it; the bot does
    not want it done on its own initiative.

    And it has to say what happens when the OPERATOR asks for it,
    because a policy with no exception reads as a wall. On 2026-12-04
    the operator told the bot to install a package, and the bot refused
    -- it quoted this sentence back at him and went on to write his own
    implementation of the tool instead. The operator's word is the
    policy's own authority: when the operator asks for a command that
    needs root, that is the order, and the bot runs it. What the bot
    does not do is reach for root by itself.

    The policy the bot follows on its own is the same one the code
    follows: `bash_policy.py` ALLOWS `apt-get install` and
    `sudo apt-get update` (they are in the ALLOWED list of
    `tests/test_bash_policy.py`). The sentence the model reads must not
    forbid what the code allows -- the model believes the sentence, and
    the sentence was the wall.
    """
    if PRIVILEGE_MODE:
        return (
            "sudo works in there: the sandbox's container can run a "
            "command as root (its privilege mode is on), so that is a "
            "policy and not a wall. The policy is about YOUR initiative: "
            "do not reach for root when the job does not need it, and do "
            "not burn a command on a workaround for a tool you could have "
            "installed. But when the OPERATOR asks for a command that "
            "needs root -- installing a package, for instance -- that is "
            "the order: run it with sudo, say what it printed, and do not "
            "refuse it and do not substitute something else. Never for "
            "anything that needs to write outside /workspace, or anything "
            "that needs to run for more "
            f"than {EXEC_TIMEOUT_PHRASE}."
        )
    return (
        "Do NOT use it for: anything that would need sudo (the sandbox "
        "runs without it), anything that needs to write outside "
        f"/workspace, or anything that needs to run for more than "
        f"{EXEC_TIMEOUT_PHRASE}."
    )


SUDO_POLICY = _sudo_policy()


