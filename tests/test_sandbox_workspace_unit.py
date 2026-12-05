"""The bot's sandbox workspace ceiling has an owner, and the owner is checked.

Measured on the production host, 2026-12-06: the bot's sandbox agent
crash-looped for hours -- 262 restarts, exit 2 -- because the volume
that carries its workspace was bound to a plain directory on the host's
1.8 TB partition instead of the 4 GiB filesystem the agent was promised.
The agent refused to serve (that is the v2.21.0 guard doing its job), the
bot's bash_command died with it, and the chat kept working perfectly --
so nothing in the bot said so.

The sibling stack has had a unit for this since 2026-12-03
(owbs-workspace.service: Before=docker.service, PartOf=docker.service,
enabled). The bot's stack had none: the ceiling was mounted by hand, the
mount did not survive the daemon coming back, and the next recreation of
the stack captured the plain directory.

These tripwires hold the two things that have to stay true:

  * the unit has a [Unit] section. A unit without one loses its
    ordering SILENTLY -- systemd prints "Assignment outside of section.
    Ignoring." and starts the unit anyway. That happened to the first
    version of this unit, on the very host this rule is about: the unit
    was green, enabled, and the ordering it exists for was not in force;
  * it says Before=docker.service, so the ceiling is a fact before the
    daemon brings the containers up.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / "scripts" / "telegrambot-sandbox-workspace.service"
INSTALLER = ROOT / "scripts" / "install_sandbox_workspace_unit.sh"

#: The path the bot's sandbox stack binds its workspace volume to. It is
#: the stack's own default, and the unit has to mount the ceiling THERE:
#: a mount somewhere else is a mount the container never sees.
WORKSPACE_PATH = "/opt/telegrambot/sandbox-workspace"


def _unit() -> str:
    return UNIT.read_text(encoding="utf-8")


def _installer() -> str:
    return INSTALLER.read_text(encoding="utf-8")


def test_the_unit_is_in_the_tree():
    """The host keeps no git, so the repository is where it lives."""
    assert UNIT.is_file(), (
        f"{UNIT} is gone -- the host's copy is a file nobody can review, "
        "and the host is the only place it lives")


def test_the_unit_has_a_unit_section():
    """Without it, the ordering is ignored and the unit still starts.

    The failure is silent: systemd logs "Assignment outside of section.
    Ignoring." once, the unit is active, and the ceiling is mounted
    AFTER the daemon has already brought the containers up -- which is
    the exact failure the unit exists to prevent.
    """
    text = _unit()
    assert "[Unit]" in text, (
        "the unit has no [Unit] section -- every directive before [Service] "
        "is ignored, including Before=docker.service")
    assert text.index("[Unit]") < text.index("[Service]"), (
        "the [Unit] section comes after [Service]: systemd reads the first "
        "one it meets and the directives after it belong to the wrong "
        "section")


def test_the_unit_runs_before_the_daemon():
    """The ceiling has to be a fact BEFORE the containers come up."""
    assert "Before=docker.service" in _unit(), (
        "the unit does not say Before=docker.service -- the daemon may "
        "bring the containers up against a plain directory")


def test_the_unit_is_re_asserted_with_the_daemon():
    """A restarted daemon re-asserts the ceiling in the same transaction."""
    assert "PartOf=docker.service" in _unit(), (
        "the unit is not PartOf=docker.service -- a restarted daemon does "
        "not bring the ceiling back with it")


def test_the_unit_is_enabled_at_boot():
    assert "[Install]" in _unit(), "the unit cannot be enabled"
    assert "WantedBy=multi-user.target" in _unit(), (
        "the unit is not wanted by multi-user.target, so a boot does not "
        "mount the ceiling")


def test_the_unit_mounts_the_workspace_the_stack_binds():
    """A mount somewhere else is a mount the container never sees."""
    assert WORKSPACE_PATH in _unit(), (
        f"the unit does not mount {WORKSPACE_PATH} -- that is the path the "
        "bot's sandbox stack binds its workspace volume to")


def test_the_unit_uses_the_stack_own_setup_script():
    """The script is the stack's, and it is the one that grows the
    workspace without ever wiping it."""
    assert "setup-workspace.sh" in _unit(), (
        "the unit does not use the stack's setup-workspace.sh")


def test_the_installer_is_in_the_tree_and_is_runnable():
    assert INSTALLER.is_file(), (
        f"{INSTALLER} is gone -- the unit on the host was made by hand, "
        "and a hand-made file is a file nobody can reproduce")
    assert INSTALLER.stat().st_mode & 0o111, (
        "the installer is not executable")


def test_the_installer_installs_the_unit_that_is_in_the_tree():
    """The installer and the unit are two files that have to agree."""
    installer = _installer()
    assert UNIT.name in installer, (
        "the installer does not mention the unit file next to it")
    assert "systemctl daemon-reload" in installer, (
        "the installer does not reload systemd -- the unit would stay the "
        "old one")
    assert "systemctl enable" in installer, (
        "the installer does not enable the unit -- a reboot would lose the "
        "ceiling again")


def test_the_installer_mounts_the_ceiling_before_it_starts_the_unit():
    """Mounting and installing are two steps; the mount is the point.

    The NAME of the script is not enough: the installer mentions it
    twice before it ever runs it -- once to check that the script is
    there, and once in the message of a failure. A tripwire that looks
    for the name passed against an installer that had stopped mounting
    anything, and the mutation harness said so: the defect SURVIVED.
    So the tripwire looks for the CALL.
    """
    installer = _installer()
    call = re.search(r'bash\s+"\$SANDBOX/tools/setup-workspace\.sh"',
                     installer)
    assert call, (
        "the installer does not RUN the stack's setup-workspace.sh -- it "
        "mentions the script, and mentioning it is not the same thing")
    start_at = installer.index("systemctl restart")
    assert call.start() < start_at, (
        "the installer starts the unit before it mounts the ceiling")
