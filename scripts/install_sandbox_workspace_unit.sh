#!/usr/bin/env bash
# Make the bot's sandbox ceiling a fact -- and let the stack own it.
#
# WHAT THIS IS FOR
#
# The bot's sandbox agent keeps its workspace inside a 4 GiB ceiling: an
# ext4 filesystem in a file of a fixed size, mounted on the host and
# handed to the container as a named volume that binds the mount point.
# The agent checks the size it was promised and refuses to serve when the
# path is a plain directory on the host's disk instead -- that guard is
# the whole point of the ceiling, and it did its job on 2026-12-05.
#
# The bind captures whatever is at the mount point at the moment the
# container is created. If the filesystem is not mounted at that moment,
# the container gets the host's 1.8 TB partition, the agent refuses, and
# the crash loop is permanent until the container is created again. On
# the production host that cost 262 container restarts and a dead
# bash_command -- and nothing in the bot said so.
#
# WHO OWNS THE CEILING
#
# The sandbox stack owns it, and the stack installs the unit itself:
#
#   * the unit's NAME comes from the workspace's path, so two
#     deployments on one host get two units and neither can take the
#     other's unit away;
#   * the unit reads the path and the size from the stack's own
#     environment file, so the unit and the deployment cannot disagree
#     about what is mounted where;
#   * the stack's deploy refuses to come up without that environment
#     file -- a deployment cannot exist without a boot owner for its
#     ceiling.
#
# So this script does NOT install a unit of its own. One mount, one
# owner: the stack's own history records what happens when that is not
# true -- the unit was installed BY HAND, under ONE name, for TWO
# deployments that share one host, and the second installation took the
# first one's unit away (2026-12-05).
#
# WHAT IT DOES
#
#   1. hands the work to the stack's installer
#      (tools/install-workspace-unit.sh), with the stack's environment
#      file and the workspace's path;
#   2. retires any OTHER unit that claims the same mount -- a second
#      owner of one mount is the failure this whole thing exists to
#      avoid;
#   3. checks that the ceiling is a FACT: the path is a mount point,
#      and the owner is enabled -- a unit that is not enabled loses the
#      ceiling at the next boot, and the stack comes up against a plain
#      directory.
#
#   usage: scripts/install_sandbox_workspace_unit.sh [--dry-run]
set -uo pipefail

STATE=/opt/telegrambot
SANDBOX="$STATE/sandbox"
ENV_FILE="$STATE/.env.sandbox"
UNIT_DIR=/etc/systemd/system

DRY_RUN=0
if [ "$1" = "--dry-run" ]; then
    DRY_RUN=1
fi

fail() {
    echo "FAILED: $*" >&2
    exit 1
}

read_env() {
    # the stack's own environment file is the knob's home
    sed -n "s/^$1=//p" "$2" 2>/dev/null | head -1 | sed -e 's/^"//' -e 's/"$//'
}

owner_of() {
    # the unit that claims a workspace says so in RequiresMountsFor
    sed -n "s/^RequiresMountsFor=//p" "$1" 2>/dev/null | head -1 | cut -d' ' -f1
}

[ -d "$SANDBOX" ] || fail "the sandbox stack is not at $SANDBOX"
[ -f "$SANDBOX/tools/install-workspace-unit.sh" ] \
    || fail "the stack does not install the ceiling's owner (tools/install-workspace-unit.sh is missing) -- update the stack"
[ -f "$ENV_FILE" ] || fail "the stack's environment file is not at $ENV_FILE"

WORKSPACE_PATH=$(read_env AGENT_WORKSPACE_PATH "$ENV_FILE")
[ -n "$WORKSPACE_PATH" ] || WORKSPACE_PATH=/opt/telegrambot/sandbox-workspace

if [ "$DRY_RUN" = "1" ]; then
    echo "[workspace] dry run: the stack's installer would own the ceiling of $WORKSPACE_PATH"
    bash "$SANDBOX/tools/install-workspace-unit.sh" --dry-run "$SANDBOX" "$ENV_FILE" "$WORKSPACE_PATH"
    exit 0
fi

echo "[workspace] handing the ceiling to the stack's own installer"
bash "$SANDBOX/tools/install-workspace-unit.sh" "$SANDBOX" "$ENV_FILE" "$WORKSPACE_PATH" \
    || fail "the stack's installer could not give the ceiling an owner"

OWNER=$(read_env AGENT_WORKSPACE_UNIT "$ENV_FILE")
[ -n "$OWNER" ] || fail "the stack's installer did not name the owner of $WORKSPACE_PATH"

# One mount, one owner. A unit that claims THIS workspace and is not
# the stack's own is a second owner of one mount -- and that is the
# failure this whole thing exists to avoid.
for unit in "$UNIT_DIR"/*.service; do
    [ -e "$unit" ] || continue
    name=$(basename "$unit")
    [ "$name" = "$OWNER" ] && continue
    [ "$(owner_of "$unit")" = "$WORKSPACE_PATH" ] || continue
    echo "[workspace] retiring a second owner of $WORKSPACE_PATH: $name"
    systemctl disable --now "$name" >/dev/null 2>&1 || true
    rm -f "$unit"
    systemctl daemon-reload
done

# The ceiling has to be a FACT: the path is a mount point, and the owner
# is enabled.
SOURCE=$(findmnt -n -o SOURCE --mountpoint "$WORKSPACE_PATH" 2>/dev/null | head -1)
[ -n "$SOURCE" ] || fail "$WORKSPACE_PATH is not a mount point -- the ceiling is a promise, not a fact"

systemctl is-enabled "$OWNER" >/dev/null 2>&1 \
    || fail "the owner of the ceiling ($OWNER) is not enabled -- a reboot would bring the stack up against a plain directory"

echo "[workspace] the ceiling: $WORKSPACE_PATH on $SOURCE"
echo "[workspace] the owner: $OWNER (enabled)"
df -h "$WORKSPACE_PATH" | tail -1
