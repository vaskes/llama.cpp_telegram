"""The bot's sandbox workspace ceiling has ONE owner -- and the stack owns it.

Measured on the production host, 2026-12-06: the bot's sandbox agent
crash-looped for hours -- 262 restarts, exit 2 -- because the volume
that carries its workspace was bound to a plain directory on the host's
1.8 TB partition instead of the 4 GiB filesystem the agent was promised.
The agent refused to serve (that is the v2.21.0 guard doing its job), the
bot's bash_command died with it, and the chat kept working perfectly --
so nothing in the bot said so.

The ceiling needs an owner: a unit that mounts it BEFORE the daemon
brings the containers up (Before=docker.service, PartOf=docker.service,
enabled), because the bind captures whatever is at the mount point at
the moment the container is created.

This repository shipped such a unit of its own in v0.44.0-stable
(scripts/telegrambot-sandbox-workspace.service) and installed it with a
script of its own. Then the truth on the host turned out to be another
story: the sandbox STACK installs that unit itself, from its own
repository, with the unit's name derived from the workspace's path
(owbs-workspace-telegrambot.service), the unit's path and size read
from the stack's own environment file, and the stack's deploy refusing
to come up without that environment file.

Two owners of one mount is exactly the failure the stack's own history
records: "the unit was installed BY HAND, under ONE name, for TWO
deployments that share one host: the second installation overwrote the
first, and the bot's workspace was left with no unit at all"
(2026-12-05). So the repository's own unit is gone, and what is left
here is a wrapper that hands the work to the stack -- one mount, one
owner.

These tripwires hold that:

  * the wrapper CALLS the stack's installer (the call, not the name: a
    tripwire that looks for a NAME passed against a wrapper that had
    stopped delegating, and the mutation harness said so -- the defect
    SURVIVED);
  * the call carries the stack's environment file and the workspace's
    path -- the unit and the deployment cannot disagree about what is
    mounted where;
  * the repository ships no unit of its own, and the wrapper never
    writes one;
  * a second owner of the mount is retired, not left to fight;
  * the ceiling is checked to be a FACT: the path is a mount point and
    the owner is enabled;
  * no token is ever printed.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "install_sandbox_workspace_unit.sh"
SCRIPTS = ROOT / "scripts"

#: The path the bot's sandbox stack binds its workspace volume to. It is
#: the stack's own default, and the ceiling has to be mounted THERE: a
#: mount somewhere else is a mount the container never sees.
WORKSPACE_PATH = "/opt/telegrambot/sandbox-workspace"


def _installer() -> str:
    return INSTALLER.read_text(encoding="utf-8")


def test_the_installer_is_in_the_tree_and_is_runnable():
    assert INSTALLER.is_file(), (
        f"{INSTALLER} is gone -- the ceiling's owner was made by hand on "
        "the host, and a hand-made file is a file nobody can reproduce")
    assert INSTALLER.stat().st_mode & 0o111, (
        "the installer is not executable")


def test_the_installer_hands_the_ceiling_to_the_stacks_own_installer():
    """One mount, one owner: the stack installs the unit, not this repo.

    The CALL is what matters, not the name. A tripwire that looked for
    the name of the script passed against an installer that had stopped
    running it -- and the mutation harness said so: the defect
    SURVIVED. So the tripwire looks for the call.

    And the call carries the stack's environment file and the
    workspace's path: the stack's installer refuses a handover that
    names a different workspace than its environment file does (exit 3),
    and the unit reads the path and the size from that file -- so the
    unit and the deployment cannot disagree about what is mounted
    where.
    """
    calls = re.findall(
        r'bash\s+"?\$SANDBOX/tools/install-workspace-unit\.sh"?[^\n]*',
        _installer())
    # The dry run calls the same script with --dry-run in front. A
    # tripwire that counted that call as the handover would stay green
    # against an installer that had stopped handing anything over --
    # and the mutation harness said so: the defect SURVIVED.
    handover = [line for line in calls if "--dry-run" not in line]
    assert handover, (
        "the installer does not RUN the stack's own installer "
        "(tools/install-workspace-unit.sh) -- it mentions it, and "
        "mentioning it is not the same thing")
    for line in calls:
        assert '"$ENV_FILE"' in line, (
            "the handover does not carry the stack's environment file -- "
            "the unit would read its path and size from somewhere else")
        assert '"$WORKSPACE_PATH"' in line, (
            "the handover does not carry the workspace's path -- the unit "
            "would mount something the container never sees")


def test_the_repository_ships_no_second_owner_of_the_mount():
    """Two owners of one mount is the failure this exists to prevent.

    Two halves of one rule: the tree carries no unit of its own, and
    the wrapper never writes one. The second half is what the mutation
    harness can put back (a line); the first half is a file, and a
    file cannot be put back by a text mutation -- it was deleted in
    this release, and the git history is the proof.
    """
    units = sorted(p.name for p in SCRIPTS.glob("*.service"))
    assert not units, (
        f"the repository ships a unit of its own: {units} -- the sandbox "
        "stack installs the ceiling's owner, and a second owner of one "
        "mount is how one deployment ended up without a unit at all")
    assert not re.search(r'(cp|install)\b[^\n]*\.service[^\n]*systemd',
                          _installer()), (
        "the installer writes a unit of its own -- the stack installs the "
        "ceiling's owner, and this repository must not add a second one")


def test_the_installer_retires_a_second_owner_of_the_mount():
    """A unit that claims THIS workspace and is not the stack's own is
    a second owner of one mount: it is disabled and removed, not left
    to fight at every boot."""
    text = _installer()
    assert "systemctl disable" in text, (
        "the installer does not disable a second owner of the mount")
    assert "rm -f" in text, (
        "the installer does not remove a second owner of the mount")
    assert re.search(r'RequiresMountsFor', text) or "owner_of" in text, (
        "the installer does not read which unit claims the mount -- it "
        "cannot know which unit is a second owner")


def test_the_installer_checks_that_the_ceiling_is_a_fact():
    """A promise is not a fact: the path has to be a mount point."""
    text = _installer()
    assert "findmnt" in text, (
        "the installer does not check that the workspace is a mount point")
    assert "--mountpoint" in text, (
        "the installer does not check the workspace's own mount point")
    assert WORKSPACE_PATH in text, (
        f"the installer does not know the default workspace path "
        f"({WORKSPACE_PATH})")


def test_the_installer_checks_that_the_owner_is_enabled():
    """A unit that is not enabled loses the ceiling at the next boot."""
    text = _installer()
    assert "systemctl is-enabled" in text, (
        "the installer does not check that the owner is enabled -- a "
        "reboot would bring the stack up against a plain directory")


def test_the_installer_never_prints_a_token():
    """The token is the sandbox's business, and it is never printed."""
    text = _installer()
    for name in ("AGENT_STACK_TOKEN", "AGENT_INBOUND_TOKEN"):
        assert name not in text, (
            f"the installer mentions {name} -- a token is not printed, "
            "not even by accident")
