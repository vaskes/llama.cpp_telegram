#!/usr/bin/env bash
# Put the bot's sandbox workspace ceiling back, and give it an owner.
#
# WHAT THIS IS FOR
#
# The bot's sandbox agent keeps its workspace inside a 4 GiB ceiling: an
# ext4 filesystem in a file of a fixed size, mounted on the host and
# handed to the container as a named volume that binds the mount point.
# The agent checks the size it was promised and refuses to serve when the
# path is a plain directory on the host's disk instead -- that guard is
# the whole point of the ceiling, and it did its job on 2026-12-06.
#
# The bind captures whatever is at the mount point at the moment the
# container is created. If the filesystem is not mounted at that moment,
# the container gets the host's 1.8 TB partition, the agent refuses, and
# the crash loop is permanent until the container is created again.
#
# So the ceiling has to be a fact BEFORE the daemon brings the containers
# up. That is what the unit does: Before=docker.service, PartOf=
# docker.service, enabled. The sibling stack has had one since
# 2026-12-03 (owbs-workspace.service); the bot's stack had none, and
# paid for it with 262 container restarts and a dead bash_command.
#
# WHAT IT DOES
#
#   1. mounts the ceiling with the stack's own script (idempotent: an
#      already mounted filesystem is re-asserted, not re-made, and the
#      workspace's files are left alone);
#   2. installs the unit from this repository -- the host keeps no git,
#      so the repository is where the unit lives;
#   3. enables it and starts it, so the ceiling is a fact right now.
#
#   usage: scripts/install_sandbox_workspace_unit.sh
set -uo pipefail

STATE=/opt/telegrambot
SANDBOX="$STATE/sandbox"
WORKSPACE_PATH="${AGENT_WORKSPACE_PATH:-/opt/telegrambot/sandbox-workspace}"
WORKSPACE_SIZE="${AGENT_WORKSPACE_SIZE:-4g}"
UNIT=telegrambot-sandbox-workspace.service
HERE="$(cd "$(dirname "$0")" && pwd)"

fail() {
    echo "FAILED: $*" >&2
    exit 1
}

[ -d "$SANDBOX" ] || fail "the sandbox stack is not at $SANDBOX"
[ -f "$SANDBOX/tools/setup-workspace.sh" ] \
    || fail "the stack has no tools/setup-workspace.sh"
[ -f "$HERE/$UNIT" ] || fail "the unit is not next to this script"

echo "[workspace] mounting the ceiling: $WORKSPACE_PATH ($WORKSPACE_SIZE)"
bash "$SANDBOX/tools/setup-workspace.sh" "$WORKSPACE_PATH" "$WORKSPACE_SIZE" \
    || fail "the ceiling could not be mounted"

echo "[workspace] installing the unit"
cp "$HERE/$UNIT" "/etc/systemd/system/$UNIT" \
    || fail "the unit could not be installed"
chmod 644 "/etc/systemd/system/$UNIT"
systemctl daemon-reload
systemctl enable "$UNIT" || fail "the unit could not be enabled"
systemctl restart "$UNIT" || fail "the unit could not be started"

echo "[workspace] the ceiling now:"
df -h "$WORKSPACE_PATH" | tail -1
echo "[workspace] the agent:"
docker ps --filter name=tb-sandbox-agent \
    --format '  {{.Names}}  {{.Status}}'
