"""The handover is a claim about the tree, so it is checked like one.

Two documents went into the tree in this wave: the README's banner, which
says the project is handed over, and `docs/HANDOVER.md`, which says what
the next maintainer inherits.

Both are claims that rot silently, because a document is not compiled and
no test reads it -- and this repository has already paid for that twice:
the README's badge was a release behind, and the TODO's state table named a
release the tree had left nine versions behind. A wrong handover is worse
than no handover: it is what the next maintainer trusts.

So this file checks the things about a handover that CAN go stale:

  * the banner is in the README, and near the top -- a notice at the
    bottom of a page is a notice nobody reads;
  * the handover is in the documentation map, or the map does not know
    about a document the next maintainer is told to read;
  * the release it names is the release the tree is shipping;
  * it copies no number the tree owns -- the badge is the one place the
    suite's size lives;
  * every link in it resolves -- a pointer that names a document that was
    renamed is a dead end with a confident tone;
  * it points at the rules and at the backlog, because a handover that
    does not is a description, not a handover.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
DOCS = ROOT / "docs"
HANDOVER = DOCS / "HANDOVER.md"
DOCS_MAP = DOCS / "README.md"
CHANGELOG = ROOT / "CHANGELOG.md"

#: The banner, word for word. It is the sentence the operator asked for,
#: and a banner that is paraphrased is a banner that can be softened
#: without anybody noticing.
BANNER = ("Active development discontinued. Project maintenance "
          "passed to Qwen-Flash-Next.")

#: How far down the README the banner may sit. It is the first thing a
#: visitor reads; a notice at the bottom of a long page is a notice
#: nobody reads.
BANNER_MAX_LINE = 40

#: A release tag in backticks.
RELEASE = re.compile(r"`(v[0-9A-Za-z._+-]+-stable)`")

#: The CHANGELOG's release sections, newest first -- they are written in
#: that order, so the first match is the newest release.
SECTION = re.compile(r"^## \[(v[0-9A-Za-z._+-]+-stable)\]", re.M)

#: A test count written out in prose. The badge is the one place the
#: number lives -- see tests/test_readme_release_claims.py.
PROSE_COUNT = re.compile(r"\b\d{3,5} (tests|cases)\b")

#: A markdown link's target.
LINK = re.compile(r"\]\(([^)]+)\)")


def _readme() -> str:
    return README.read_text(encoding="utf-8")


def _handover() -> str:
    return HANDOVER.read_text(encoding="utf-8")


def test_the_readme_says_the_project_is_handed_over():
    """The banner is there, and a visitor reads it.

    Not "somewhere in the README": the README is a long page, and the
    only part of it that everybody reads is the top.
    """
    text = _readme()
    assert BANNER in text, (
        "the README does not carry the handover banner -- the sentence is "
        "the whole point of this release")
    lines = text.splitlines()
    where = [i + 1 for i, line in enumerate(lines) if BANNER in line]
    assert where and where[0] <= BANNER_MAX_LINE, (
        f"the banner is on line {where[0] if where else 0} -- it has to be "
        f"in the first {BANNER_MAX_LINE} lines, or it is a note nobody "
        f"reads")


def test_the_handover_is_in_the_documentation_map():
    """The map knows about the handover.

    `docs/README.md` is how a reader finds the live documents. A handover
    the map does not mention is a document nobody is sent to.
    """
    assert HANDOVER.is_file(), "docs/HANDOVER.md is gone"
    text = DOCS_MAP.read_text(encoding="utf-8")
    assert "HANDOVER.md" in text, (
        "the documentation map does not mention the handover -- the map is "
        "how a reader finds the live documents")


def test_the_handover_names_the_release_the_tree_is_shipping():
    """The release the handover describes is the one being shipped.

    Not "a release": the newest section in the CHANGELOG is the release
    the tree is about to cut, and a handover that names an older one
    describes a tree that is not there any more.
    """
    text = _handover()
    m = RELEASE.search(text)
    assert m, "the handover names no release at all"
    named = m.group(1)
    changelog = CHANGELOG.read_text(encoding="utf-8")
    sections = SECTION.findall(changelog)
    assert sections, "the CHANGELOG has no release sections"
    assert named == sections[0], (
        f"the handover names {named}; the newest release section in the "
        f"CHANGELOG is {sections[0]}. The handover describes the tree that "
        f"is shipping, not one that has been superseded.")
    assert f"## [{named}]" in changelog, (
        f"the CHANGELOG has no section for {named} -- the release contract "
        f"says the tag names the commit that carries its section")


def test_the_handover_copies_no_number_that_rots():
    """One number, one place.

    The badge is where the suite's size lives, and it is recomputed from
    the tree. A handover that copies the number becomes wrong the day
    somebody adds a test -- and nobody notices, because the number looks
    like a fact.
    """
    text = _handover()
    offenders = []
    for m in PROSE_COUNT.finditer(text):
        line = text[:m.start()].count("\n") + 1
        offenders.append(f"line {line}: {m.group(0)}")
    assert not offenders, (
        "a test count written in prose in the handover: "
        + "; ".join(offenders)
        + ". The badge is the one place the number lives -- point at it "
          "instead of copying it.")


def test_every_link_in_the_handover_resolves():
    """A pointer that names a document is a promise.

    The handover is the first document the next maintainer opens, and it
    is full of links into the tree. A link to a file that was renamed is
    a dead end with a confident tone.
    """
    text = _handover()
    dead = []
    for target in sorted(set(LINK.findall(text))):
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        path = (DOCS / target.split("#")[0]).resolve()
        if not path.exists():
            dead.append(target)
    assert not dead, (
        f"the handover points at documents that do not exist: {dead}. A "
        f"pointer that names a renamed file is a dead end with a "
        f"confident tone.")


def test_the_handover_points_at_the_rules_and_the_backlog():
    """The two documents the next maintainer needs most are linked.

    The rules (CODEBOOK.md) and the live backlog (TODO.md). A handover
    that describes the tree without pointing at either is a description,
    not a handover.
    """
    text = _handover()
    for name in ("CODEBOOK.md", "TODO.md"):
        assert f"]({name})" in text, (
            f"the handover does not link {name} -- the rules and the live "
            f"backlog are what the next maintainer needs most")
