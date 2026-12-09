#!/bin/sh
# Point git at the hooks this repository ships.
#
# A hook in .githooks/ does nothing until git is told to look there: the
# directory is not one of git's own (git reads .git/hooks/), and .git/ is
# not cloned. Until 2026-12-06 the only mention of that was in a commit
# message, which meant a fresh clone -- every CI runner, every new
# maintainer -- committed with no pre-commit gate at all, and the
# repository's own docs said "the pre-commit hook runs pytest".
#
#   scripts/install_hooks.sh            install (idempotent)
#   scripts/install_hooks.sh --check    exit 1 if this clone has no gate
set -eu

root=$(git rev-parse --show-toplevel)
cd "$root"

if [ "${1:-}" = "--check" ]; then
    current=$(git config --get core.hooksPath || true)
    if [ "$current" != ".githooks" ]; then
        echo "core.hooksPath is ${current:-unset}; the hooks in .githooks/ are not running."
        echo "run: scripts/install_hooks.sh"
        exit 1
    fi
    echo "core.hooksPath=.githooks"
    exit 0
fi

git config core.hooksPath .githooks
echo "core.hooksPath=.githooks -- $(git config --get core.hooksPath)"
for hook in .githooks/*; do
    [ -x "$hook" ] || echo "warning: $hook is not executable; git will skip it"
done
