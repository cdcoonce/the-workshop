"""Ownership and rule contract for the `jira-items` skill.

The capability is adding Jira items consistently, singly or from a task list
such as the vault's work/Tasks.md. Creating tickets applies to any repo and any
board, so `workbench` is the canonical owner; plugin membership follows from
directory presence, not a manifest edit.

The rest of these tests pin the rules that keep a created ticket trustworthy.
Each guards a failure that is easy to rationalize away: tickets created before
the user proofreads them, a create response taken as proof when it did not
show the parent link, a failed batch retried from the top so tickets double,
and a missing Jira connector worked around instead of reported.
"""

from pathlib import Path

from tests.conftest import assert_sole_owner

REPO_ROOT = Path(__file__).resolve().parents[1]
SLUG = "jira-items"
SKILL_DIR = REPO_ROOT / "plugins" / "workbench" / "skills" / SLUG
SKILL_MD = SKILL_DIR / "SKILL.md"
CONVENTIONS_MD = SKILL_DIR / "references" / "conventions.md"
TASK_LIST_MD = SKILL_DIR / "references" / "task-list.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    assert lines[0] == "---", "SKILL.md must open with a frontmatter fence"
    end = lines.index("---", 1)
    fields: dict[str, list[str]] = {}
    key = ""
    for line in lines[1:end]:
        if line and not line[0].isspace() and ":" in line:
            key, _, rest = line.partition(":")
            fields[key.strip()] = [rest.strip()]
        elif key:
            fields[key].append(line.strip())
    return {k: " ".join(p for p in v if p) for k, v in fields.items()}


def _has_all(text: str, *needles: str) -> list[str]:
    """Return the needles missing from text, compared case-insensitively."""
    lowered = text.lower()
    return [n for n in needles if n.lower() not in lowered]


def test_skill_is_owned_by_workbench() -> None:
    """Membership is the filesystem; one slug lives in exactly one plugin."""
    assert SKILL_MD.is_file(), f"{SKILL_MD} is missing"
    assert_sole_owner(REPO_ROOT, SLUG)


def test_skill_md_stays_under_the_line_budget() -> None:
    """Progressive disclosure: the invocation-loaded file stays readable."""
    line_count = len(_read(SKILL_MD).splitlines())
    assert line_count < 100, f"SKILL.md is {line_count} lines"


def test_references_exist_and_are_linked_from_skill_md() -> None:
    """Both reference files ship and SKILL.md points at them by name."""
    for path in (CONVENTIONS_MD, TASK_LIST_MD):
        assert path.is_file(), f"{path} is missing"
    missing = _has_all(
        _read(SKILL_MD), "references/conventions.md", "references/task-list.md"
    )
    assert not missing, f"SKILL.md does not link: {missing}"


def test_description_is_trigger_only() -> None:
    """The description is a retrieval index, not a process spec."""
    fm = _frontmatter(_read(SKILL_MD))
    assert fm["name"] == SLUG
    description = fm["description"]
    assert len(description) < 1024
    assert "use when" in description.lower()
    for trigger in ("jira item", "ticket"):
        assert trigger in description.lower(), f"trigger phrase missing: {trigger}"
    for banned in ("→", "pipeline", "then "):
        assert banned not in description.lower(), f"process narration: {banned!r}"


def test_conventions_pin_type_epic_label_and_assignee_rules() -> None:
    """The consistency rules live in the reference, and the board is read live."""
    missing = _has_all(
        _read(CONVENTIONS_MD),
        "story",
        "task",
        "bug",
        "subtask",
        "assign",
        "existing epic",
        "label",
        "live",
    )
    assert not missing, f"conventions.md lacks: {missing}"


def test_skill_md_holds_the_gates_that_get_rationalized_away() -> None:
    """Approval before create, verify by search, resume by key, stop on no connector."""
    missing = _has_all(
        _read(SKILL_MD),
        "approval",
        "before creating",
        "search",
        "assignee",
        "parent",
        "resume",
        "stop",
        "connector",
    )
    assert not missing, f"SKILL.md lacks: {missing}"


def test_skill_md_states_what_is_out_of_scope() -> None:
    """v1 creates items only; status changes and worklogs stay out."""
    text = _read(SKILL_MD)
    assert "out of scope" in text.lower()
    missing = _has_all(text, "status", "worklog")
    assert not missing, f"out-of-scope list lacks: {missing}"


def test_task_list_reference_pins_filter_mapping_and_key_recording() -> None:
    """Which tasks qualify, how a line maps to a ticket, where keys are written."""
    missing = _has_all(
        _read(TASK_LIST_MD),
        "waiting on",
        "someday",
        "project note",
        "due",
        "90",
        "thinking/",
    )
    assert not missing, f"task-list.md lacks: {missing}"
