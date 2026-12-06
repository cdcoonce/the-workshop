"""Contract for the `build-review-land` skill (#1157).

The per-PR cycle (builder, blind mutation reviewer, RED-confirm fixer, pinned
landing) was composed by hand in chat about ten times. These pins keep the
skill's size and description inside the repo's caps, keep every `<slot>` named in
SKILL.md present in the reference template that consumes it, and keep the
verbatim ledger columns and result vocabulary the reviewer and fixer comments
are graded against. String pins cannot see paraphrase; review covers the rest.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS = REPO_ROOT / "plugins" / "workbench" / "skills"
SKILL_DIR = SKILLS / "build-review-land"
SKILL = SKILL_DIR / "SKILL.md"
REVIEWER = SKILL_DIR / "references" / "reviewer.md"
FIXER = SKILL_DIR / "references" / "fixer.md"

LEDGER_COLUMNS = "# | behavior | mutation | predicted test | result | red line"
RESULT_VOCABULARY = "RED-predicted | RED-other | GREEN | UNANCHORED | CONTROL"
FIXER_LEDGER_COLUMNS = (
    "# | test | mutation it must red | as proposed | as landed | why changed | red line"
)


def _flat(text: str) -> str:
    """Collapse whitespace so phrase pins survive formatter re-wrapping."""
    return " ".join(text.split())


def _frontmatter_description() -> str:
    text = SKILL.read_text()
    block = text.split("---", 2)[1]
    lines = block.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("description:"))
    parts = [lines[start].split(":", 1)[1]]
    for ln in lines[start + 1 :]:
        if ln and not ln[0].isspace():
            break
        parts.append(ln)
    return _flat(" ".join(parts)).strip(">").strip().strip('"')


def _slots(used_by: set[str]) -> list[str]:
    """`<token>`s from SKILL.md's `## Slots` table whose row is in `used_by`."""
    text = SKILL.read_text()
    start = text.index("## Slots")
    end = text.find("\n## ", start + 1)
    section = text[start : end if end != -1 else len(text)]
    tokens: list[str] = []
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or cells[1] not in {"reviewer", "fixer", "both"}:
            continue
        if cells[1] in used_by:
            tokens.extend(re.findall(r"<[^<>`]+>", cells[0]))
    assert tokens, f"no slots parsed for {used_by}"
    return tokens


def test_skill_md_under_100_lines() -> None:
    assert len(SKILL.read_text().splitlines()) < 100


def test_description_under_250_chars() -> None:
    assert len(_frontmatter_description()) < 250


def test_description_carries_trigger_phrases() -> None:
    description = _frontmatter_description()
    assert "worker-per-PR + mutation review" in description
    assert "build this PR with a worker and a reviewer" in description


def test_reviewer_carries_every_slot() -> None:
    reviewer = REVIEWER.read_text()
    missing = [s for s in _slots({"reviewer", "both"}) if s not in reviewer]
    assert not missing, f"reviewer.md lacks slots: {missing}"


def test_fixer_carries_every_slot() -> None:
    fixer = FIXER.read_text()
    missing = [s for s in _slots({"fixer", "both"}) if s not in fixer]
    assert not missing, f"fixer.md lacks slots: {missing}"


def test_ledger_columns_in_skill_and_reviewer() -> None:
    assert LEDGER_COLUMNS in _flat(SKILL.read_text())
    assert LEDGER_COLUMNS in _flat(REVIEWER.read_text())


def test_result_vocabulary_in_skill_and_reviewer() -> None:
    assert RESULT_VOCABULARY in _flat(SKILL.read_text())
    assert RESULT_VOCABULARY in _flat(REVIEWER.read_text())


def test_fixer_ledger_columns() -> None:
    assert FIXER_LEDGER_COLUMNS in _flat(FIXER.read_text())


def test_drain_queue_points_here() -> None:
    assert "build-review-land" in (SKILLS / "drain-queue" / "SKILL.md").read_text()


def test_detector_teeth_check_points_here() -> None:
    text = (SKILLS / "detector-teeth-check" / "SKILL.md").read_text()
    assert "build-review-land" in text


def test_skill_references_both_templates() -> None:
    text = SKILL.read_text()
    assert "references/reviewer.md" in text
    assert "references/fixer.md" in text


def test_fixer_forbids_changing_the_mutation() -> None:
    assert "may not change the mutation" in _flat(FIXER.read_text())


def test_reviewer_never_hand_mutates() -> None:
    assert "never edits source by hand" in _flat(REVIEWER.read_text()).lower()


def test_land_command_names_the_real_script() -> None:
    text = SKILL.read_text()
    assert "pr_land.py land" in _flat(text)
    for line in text.splitlines():
        if "scripts/pr_land.py" in line:
            assert "github-pr-land" in line, f"path does not name its skill: {line!r}"
    assert (SKILLS / "github-pr-land" / "scripts" / "pr_land.py").is_file()


def test_skill_stops_on_ambiguous_anchor() -> None:
    assert "ambiguous anchor" in _flat(SKILL.read_text())


def test_no_template_hardcodes_a_spec_directory() -> None:
    """The spec's path is the conductor's call, not a fixed `tests/teeth/` (#1306).

    A repo's changed-spec gate can infer a spec's cwd from where it sits, so a
    fixed directory breaks any suite that runs from somewhere else.
    """
    for path in (SKILL, REVIEWER, FIXER):
        assert "tests/teeth/" not in path.read_text(), path.name
    assert "<spec path>" in _slots({"both"})


def test_spec_sits_beside_its_suite_with_argv_commands() -> None:
    text = _flat(SKILL.read_text())
    assert "beside the tests its command runs" in text
    assert "no `sh -c` and no `cd`" in _flat(REVIEWER.read_text())


def test_nobody_commits_while_a_mutating_run_is_live() -> None:
    builder = SKILLS / "drain-queue" / "references" / "builder-dispatch.md"
    for path in (SKILL, builder):
        assert "Never commit while" in _flat(path.read_text()), path.name


def test_reviewer_does_not_count_a_gate_that_stopped_early() -> None:
    assert "stops before its last step is not a pass" in _flat(REVIEWER.read_text())


ALL_ANCHORS = "--all-anchors --base origin/<base>"


def _step(text: str, start: str, end: str) -> str:
    flat = _flat(text)
    return flat[flat.index(start) : flat.index(end)]


def test_reviewer_checks_every_committed_spec_between_full_run_and_commit() -> None:
    """#1371: a PR that stales another spec's anchors is caught at review."""
    flat = _flat(REVIEWER.read_text())
    step = _step(REVIEWER.read_text(), "5. Every committed spec", "6. Commit the spec file")
    assert ALL_ANCHORS in step
    assert "<path to>/teeth_check.py --all-anchors" in step
    assert "a row of another spec that this PR broke" in step
    assert "--changed-since origin/<base>" in step
    assert "Re-anchoring is a judgment, not a search" in flat


def test_reviewer_reports_removed_behavior_and_leaves_pre_existing_rows() -> None:
    flat = _flat(REVIEWER.read_text())
    assert "reported, not rewritten" in flat
    assert "`pre-existing`" in flat
    assert "left alone" in flat


def test_reviewer_report_has_other_specs_line_after_full_run_line() -> None:
    text = REVIEWER.read_text()
    assert "\nFull run:" in text and "\nOther specs:" in text
    assert text.index("\nFull run:") < text.index("\nOther specs:")


def test_fixer_rechecks_all_specs_and_reports_broken_rows_as_findings() -> None:
    flat = _flat(FIXER.read_text())
    assert ALL_ANCHORS in flat
    assert "report it as a finding; do not re-anchor it" in flat
    assert "a row of another spec that its changes broke" in flat


def test_fixer_ledger_has_other_specs_line() -> None:
    text = FIXER.read_text()
    assert "\nOther specs:" in text
    assert text.index("\nFull teeth run:") < text.index("\nOther specs:")


def test_landing_step_refuses_unless_all_anchors_exits_zero() -> None:
    step = _step(SKILL.read_text(), "## Step 4", "## Slots")
    assert ALL_ANCHORS in step
    assert "exits 0" in step
    assert "`pre-existing`" in step
    assert step.index("--all-anchors") < step.index("pr_land.py")


def test_step_two_says_reviewer_checks_every_committed_spec() -> None:
    step = _step(SKILL.read_text(), "## Step 2", "## Step 3")
    assert "every committed spec" in step


def test_base_slot_is_used_by_both_and_not_only_changed_since() -> None:
    assert "<base>" in _slots({"both"})
    row = next(ln for ln in SKILL.read_text().splitlines() if ln.startswith("| `<base>`"))
    assert "--all-anchors" in row


def test_detector_teeth_check_names_all_anchors_for_the_every_spec_check() -> None:
    flat = _flat((SKILLS / "detector-teeth-check" / "SKILL.md").read_text())
    section = flat[flat.index("**Other specs rot too.**") :]
    assert "`--all-anchors`" in section[:600]
    assert "`--base REV`" in flat
