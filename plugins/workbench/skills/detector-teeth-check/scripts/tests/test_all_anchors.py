"""Tests for ``teeth_check.py --all-anchors`` (#1371).

The mode resolves every tracked spec's anchors without running anything. These
tests build real git repositories under ``tmp_path`` and run the tool as a
subprocess, so discovery, ``--base`` and the exit codes are graded end to end.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "teeth_check.py"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    )
    return done.stdout


def _init(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "config", "commit.gpgsign", "false")
    return root


def _commit(root: Path, message: str = "c") -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD").strip()


def _write_spec(
    root: Path, rel: str, rows: list[dict], *, marker: Path | None = None
) -> None:
    command = ["python3", "-c", "pass"]
    if marker is not None:
        command = [
            "python3",
            "-c",
            f"open({str(marker)!r}, 'w').write('ran')",
        ]
    spec = {
        "test_command": command,
        "collect_command": command,
        "mutants": rows,
    }
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spec))


def _row(label: str, file: str, find: str) -> dict:
    return {
        "label": label,
        "file": file,
        "oracle": "real",
        "find": find,
        "replace": "X",
    }


def _run(root: Path, *args: str, cwd: Path | None = None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd or root,
        capture_output=True,
        text=True,
    )


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if ".git" not in p.parts):
        if path.is_file():
            h.update(str(path.relative_to(root)).encode())
            h.update(path.read_bytes())
    h.update(_git(root, "status", "--porcelain=v2").encode())
    h.update((root / ".git" / "index").read_bytes())
    return h.hexdigest()


def _repo_with_source(tmp_path: Path) -> Path:
    root = _init(tmp_path / "repo")
    (root / "src.py").write_text("alpha = 1\nbeta = 2\nbeta = 2\n")
    return root


def test_all_anchors_exits_zero_when_every_row_of_every_spec_resolves(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "a.teeth.json", [_row("r1", "src.py", "alpha = 1")])
    _write_spec(root, "sub/teeth-spec-x.json", [_row("r2", "../src.py", "alpha = 1")])
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 spec(s) checked" in done.stdout


def test_all_anchors_with_no_tracked_specs_prints_clean_message_and_exits_zero(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 0
    assert "no teeth specs found" in done.stdout


def test_all_anchors_ignores_an_untracked_spec_and_checks_a_tracked_teeth_spec_file(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "tracked/teeth-spec-x.json", [_row("t", "../src.py", "missing")])
    _commit(root)
    _write_spec(root, "untracked.teeth.json", [_row("u", "src.py", "nope")])
    done = _run(root, "--all-anchors")
    assert done.returncode == 1
    assert "tracked/teeth-spec-x.json" in done.stdout
    assert "untracked.teeth.json" not in done.stdout


def test_all_anchors_outside_a_git_repository_refuses_with_exit_two(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    done = _run(plain, "--all-anchors", cwd=plain)
    assert done.returncode == 2
    assert "refusing to run:" in done.stderr


def test_all_anchors_names_each_failing_row_not_found_ambiguous_and_missing_file(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(
        root,
        "a.teeth.json",
        [
            _row("gone-row", "src.py", "not in source"),
            _row("twice-row", "src.py", "beta = 2"),
            _row("nofile-row", "nope.py", "x"),
            _row("fine-row", "src.py", "alpha = 1"),
        ],
    )
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 1
    out = done.stdout
    assert "a.teeth.json" in out
    assert "gone-row" in out and "anchor not found" in out
    assert "twice-row" in out and "anchor is ambiguous (2 matches)" in out
    assert "nofile-row" in out and "file not found" in out


def test_all_anchors_keeps_checking_other_specs_after_one_fails(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "a.teeth.json", [_row("bad", "src.py", "nope")])
    _write_spec(root, "b.teeth.json", [_row("also-bad", "src.py", "nada")])
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 1
    assert "bad" in done.stdout and "also-bad" in done.stdout


def test_all_anchors_names_a_spec_that_fails_to_load_and_exits_two_over_row_failures(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "row.teeth.json", [_row("stale", "src.py", "nope")])
    (root / "broken.teeth.json").write_text("{not json")
    (root / "nokey.teeth.json").write_text(json.dumps({"mutants": []}))
    (root / "list.teeth.json").write_text("[]")
    (root / "str.teeth.json").write_text(
        json.dumps({"test_command": ["x"], "mutants": [{"label": 5, "file": "f", "find": "a", "replace": "b"}]})
    )
    (root / "notlist.teeth.json").write_text(
        json.dumps({"test_command": ["x"], "mutants": {"a": 1}})
    )
    (root / "missingrow.teeth.json").write_text(
        json.dumps({"test_command": ["x"], "mutants": [{"label": "l"}]})
    )
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "Traceback" not in done.stderr
    for name in (
        "broken.teeth.json",
        "nokey.teeth.json",
        "list.teeth.json",
        "str.teeth.json",
        "notlist.teeth.json",
        "missingrow.teeth.json",
    ):
        assert name in done.stdout
    assert "row.teeth.json" in done.stdout and "stale" in done.stdout


def test_all_anchors_names_an_unreadable_tracked_spec_as_a_load_failure(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "gone.teeth.json", [_row("r", "src.py", "alpha = 1")])
    _commit(root)
    (root / "gone.teeth.json").unlink()
    done = _run(root, "--all-anchors")
    assert done.returncode == 2
    assert "gone.teeth.json" in done.stdout


def test_all_anchors_runs_no_test_command_and_leaves_tree_and_index_identical(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    marker = tmp_path / "marker-ran"
    _write_spec(
        root, "a.teeth.json", [_row("r", "src.py", "alpha = 1")], marker=marker
    )
    _write_spec(root, "b.teeth.json", [_row("s", "src.py", "nope")], marker=marker)
    _commit(root)
    state = tmp_path / "state"
    before = _tree_digest(root)
    env_run = subprocess.run(
        [sys.executable, str(SCRIPT), "--all-anchors"],
        cwd=root,
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "TEETH_CHECK_STATE_DIR": str(state)},
    )
    assert env_run.returncode == 1
    assert _tree_digest(root) == before
    assert not marker.exists()
    assert not state.exists()


def test_all_anchors_accepts_the_root_as_positional_argument(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "a.teeth.json", [_row("bad", "src.py", "nope")])
    _commit(root)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    done = _run(root, "--all-anchors", str(root), cwd=elsewhere)
    assert done.returncode == 1
    assert "bad" in done.stdout


def test_missing_positional_without_all_anchors_stays_an_argparse_error(tmp_path):
    done = _run(tmp_path, "--check-anchors")
    assert done.returncode == 2
    assert "spec" in done.stderr


def test_base_without_all_anchors_refuses_with_exit_two(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "a.teeth.json", [_row("r", "src.py", "alpha = 1")])
    _commit(root)
    for args in (
        ["--base", "HEAD"],
        ["a.teeth.json", "--check-anchors", "--base", "HEAD"],
    ):
        done = _run(root, *args)
        assert done.returncode == 2
        assert "refusing to run: --base needs --all-anchors" in done.stderr


def test_base_that_is_not_a_commit_refuses_naming_the_rev(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "a.teeth.json", [_row("r", "src.py", "alpha = 1")])
    _commit(root)
    done = _run(root, "--all-anchors", "--base", "no-such-rev")
    assert done.returncode == 2
    assert "refusing to run:" in done.stderr and "no-such-rev" in done.stderr


def _two_commit_repo(tmp_path: Path):
    """Base commit with a stale row and a good row; head adds a new stale row."""
    root = _repo_with_source(tmp_path)
    _write_spec(
        root,
        "a.teeth.json",
        [_row("old-stale", "src.py", "nope"), _row("good", "src.py", "alpha = 1")],
    )
    base = _commit(root, "base")
    return root, base


def test_base_marks_rows_failing_on_both_revisions_pre_existing_and_exits_zero(
    tmp_path,
):
    root, base = _two_commit_repo(tmp_path)
    (root / "unrelated.txt").write_text("x")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 0, done.stdout
    line = next(ln for ln in done.stdout.splitlines() if "old-stale" in ln)
    assert "pre-existing" in line


def test_base_exits_one_for_a_row_broken_by_the_head_and_names_it_without_the_marker(
    tmp_path,
):
    root, base = _two_commit_repo(tmp_path)
    (root / "src.py").write_text("renamed = 1\n")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 1
    good = next(ln for ln in done.stdout.splitlines() if "good" in ln)
    assert "pre-existing" not in good
    stale = next(ln for ln in done.stdout.splitlines() if "old-stale" in ln)
    assert "pre-existing" in stale


def test_base_treats_a_spec_absent_on_the_base_as_all_new(tmp_path):
    root, base = _two_commit_repo(tmp_path)
    _write_spec(root, "fresh.teeth.json", [_row("fresh-stale", "src.py", "nope")])
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 1
    line = next(ln for ln in done.stdout.splitlines() if "fresh-stale" in ln)
    assert "pre-existing" not in line


def test_base_treats_a_row_with_changed_find_text_as_a_new_identity(tmp_path):
    root, base = _two_commit_repo(tmp_path)
    _write_spec(
        root,
        "a.teeth.json",
        [_row("old-stale", "src.py", "different nope"), _row("good", "src.py", "alpha = 1")],
    )
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 1
    line = next(ln for ln in done.stdout.splitlines() if "old-stale" in ln)
    assert "pre-existing" not in line


def test_base_reads_the_base_state_from_git_objects_without_touching_the_tree(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "a.teeth.json", [_row("r", "src.py", "alpha = 1")])
    base = _commit(root, "base")
    (root / "src.py").write_text("renamed = 1\n")
    _commit(root, "head")
    before = _tree_digest(root)
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 1
    assert _tree_digest(root) == before
    assert _git(root, "status", "--porcelain") == ""


def test_base_load_failure_is_pre_existing_only_when_the_base_also_fails_to_load(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    (root / "broken.teeth.json").write_text("{nope")
    base = _commit(root, "base")
    (root / "unrelated.txt").write_text("x")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 0
    line = next(ln for ln in done.stdout.splitlines() if "broken.teeth.json" in ln)
    assert "pre-existing" in line

    (root / "other.teeth.json").write_text("{nope")
    _commit(root, "head2")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 2
    line = next(ln for ln in done.stdout.splitlines() if "other.teeth.json" in ln)
    assert "pre-existing" not in line


def test_json_prints_one_array_with_a_object_per_spec_and_false_preexisting_without_base(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(
        root,
        "a.teeth.json",
        [_row("ok-row", "src.py", "alpha = 1"), _row("bad-row", "src.py", "nope")],
    )
    (root / "broken.teeth.json").write_text("{nope")
    _commit(root)
    done = _run(root, "--all-anchors", "--json")
    assert done.returncode == 2
    data = json.loads(done.stdout)
    assert [d["spec"] for d in data] == ["a.teeth.json", "broken.teeth.json"]
    a, broken = data
    assert a["load_error"] is None and a["preexisting_load_error"] is False
    rows = {r["label"]: r for r in a["rows"]}
    assert rows["ok-row"]["error"] is None
    assert "anchor not found" in rows["bad-row"]["error"]
    assert all(r["preexisting"] is False for r in a["rows"])
    assert broken["load_error"] and broken["rows"] == []
    assert broken["preexisting_load_error"] is False


def test_json_with_base_sets_preexisting_true_on_inherited_failures(tmp_path):
    root, base = _two_commit_repo(tmp_path)
    (root / "unrelated.txt").write_text("x")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base, "--json")
    assert done.returncode == 0
    (spec,) = json.loads(done.stdout)
    rows = {r["label"]: r for r in spec["rows"]}
    assert rows["old-stale"]["preexisting"] is True
    assert rows["good"]["preexisting"] is False


def test_base_does_not_mark_a_newly_stale_row_pre_existing_when_it_shares_label_and_find_with_a_row_stale_on_base(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    (root / "other.py").write_text("gamma = 3\n")
    _write_spec(
        root,
        "a.teeth.json",
        [_row("dup", "src.py", "alpha = 1"), _row("dup", "other.py", "alpha = 1")],
    )
    base = _commit(root, "base")
    (root / "src.py").write_text("renamed = 1\n")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 1, done.stdout
    dup_lines = [ln for ln in done.stdout.splitlines() if ln.strip().startswith("dup")]
    assert len(dup_lines) == 2, done.stdout
    assert sum("pre-existing" in ln for ln in dup_lines) == 1, done.stdout


def test_base_reads_a_row_whose_target_lies_outside_the_given_root_but_inside_the_repository_from_git_objects(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "sub/a.teeth.json", [_row("up", "../src.py", "nope")])
    base = _commit(root, "base")
    (root / "unrelated.txt").write_text("x")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base, cwd=root / "sub")
    assert done.returncode == 0, done.stdout + done.stderr
    line = next(ln for ln in done.stdout.splitlines() if ln.strip().startswith("up"))
    assert "pre-existing" in line
    assert "a.teeth.json" in done.stdout
    assert "sub/a.teeth.json" not in done.stdout


def test_base_counts_a_row_whose_target_is_outside_the_repository_as_new_and_says_so(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    (tmp_path / "outside.py").write_text("gamma = 3\n")
    _write_spec(root, "a.teeth.json", [_row("away", "../outside.py", "nope")])
    base = _commit(root, "base")
    (root / "unrelated.txt").write_text("x")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 1, done.stdout + done.stderr
    line = next(ln for ln in done.stdout.splitlines() if ln.strip().startswith("away"))
    assert "outside the repository" in line
    assert "pre-existing" not in line
    plain = _run(root, "--all-anchors")
    assert "outside the repository" not in plain.stdout


def test_text_output_prints_no_line_for_a_spec_whose_rows_all_resolve(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "clean.teeth.json", [_row("r1", "src.py", "alpha = 1")])
    _write_spec(root, "broken.teeth.json", [_row("r2", "src.py", "nope")])
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 1
    assert "clean.teeth.json" not in done.stdout
    assert "broken.teeth.json" in done.stdout


def test_text_output_ends_with_a_summary_line_without_base_and_counts_zero_pre_existing(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "clean.teeth.json", [_row("r1", "src.py", "alpha = 1")])
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 0
    last = done.stdout.strip().splitlines()[-1]
    assert last.startswith("summary:"), done.stdout
    assert "1 spec(s) checked" in last
    assert "0 new row failure(s)" in last
    assert "0 new load failure(s)" in last
    assert "0 pre-existing failure(s)" in last


def test_text_summary_line_carries_the_counts_of_specs_new_row_new_load_and_pre_existing(
    tmp_path,
):
    root, base = _two_commit_repo(tmp_path)
    _write_spec(root, "fresh.teeth.json", [_row("fresh-stale", "src.py", "nope")])
    (root / "bad.teeth.json").write_text("{not json")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 2
    last = done.stdout.strip().splitlines()[-1]
    assert last.startswith("summary:"), done.stdout
    assert "3 spec(s) checked" in last
    assert "1 new row failure(s)" in last
    assert "1 new load failure(s)" in last
    assert "1 pre-existing failure(s)" in last


def test_a_drifted_anchor_in_a_plain_json_spec_under_a_teeth_directory_exits_one(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "tests/teeth/api.json", [_row("drifted", "../../src.py", "nope")])
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "tests/teeth/api.json" in done.stdout and "drifted" in done.stdout


def test_a_tracked_spec_is_found_by_its_content_whatever_its_name(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "tests/teeth_x.json", [_row("prefixed", "../src.py", "nope")])
    _write_spec(root, "tests/mutation.json", [_row("plain", "../src.py", "nada")])
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "prefixed" in done.stdout and "plain" in done.stdout
    assert "2 spec(s) checked" in done.stdout


def test_json_that_is_not_a_spec_is_not_checked_and_only_teeth_paths_are_named(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "a.teeth.json", [_row("r", "src.py", "alpha = 1")])
    (root / "teeth").mkdir()
    (root / "teeth/report.json").write_text('{"killed": 3}')
    (root / "teeth/rows.json").write_text("[1]")
    (root / "package.json").write_text('{"name": "x"}')
    (root / "tsconfig.json").write_text("{ // comments\n}")
    (root / "genes.json").write_text('{"mutants": ["brca1"]}')
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 0, done.stdout + done.stderr
    skipped = [ln for ln in done.stdout.splitlines() if ln.startswith("skipped")]
    assert len(skipped) == 2, done.stdout
    assert any("teeth/report.json" in ln for ln in skipped)
    assert any("teeth/rows.json" in ln for ln in skipped)
    last = done.stdout.strip().splitlines()[-1]
    assert "1 spec(s) checked" in last
    assert "2 candidate(s) skipped" in last


def test_skipped_candidates_are_named_even_when_no_spec_is_found(tmp_path):
    root = _repo_with_source(tmp_path)
    (root / "teeth").mkdir()
    (root / "teeth/report.json").write_text('{"killed": 3}')
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 0
    assert "no teeth specs found" in done.stdout
    assert "teeth/report.json" in done.stdout


def test_a_broken_spec_at_a_teeth_path_fails_to_load_instead_of_being_skipped(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    (root / "teeth").mkdir()
    (root / "teeth/unparsable.json").write_text("{not json")
    (root / "teeth/nocommand.json").write_text('{"mutants": []}')
    (root / "teeth/nomutants.json").write_text('{"test_command": ["x"]}')
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 2, done.stdout + done.stderr
    for name in ("unparsable", "nocommand", "nomutants"):
        assert f"teeth/{name}.json: LOAD FAILED" in done.stdout


def test_json_mode_keeps_stdout_an_array_and_names_skipped_candidates_on_stderr(
    tmp_path,
):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "teeth/api.json", [_row("r", "../src.py", "alpha = 1")])
    (root / "teeth/report.json").write_text('{"killed": 3}')
    _commit(root)
    done = _run(root, "--all-anchors", "--json")
    assert done.returncode == 0
    assert [d["spec"] for d in json.loads(done.stdout)] == ["teeth/api.json"]
    assert "teeth/report.json" in done.stderr


def test_base_excuses_inherited_drift_in_a_plain_json_spec(tmp_path):
    root = _repo_with_source(tmp_path)
    _write_spec(root, "teeth/api.json", [_row("old", "../src.py", "nope")])
    base = _commit(root, "base")
    (root / "unrelated.txt").write_text("x")
    _commit(root, "head")
    done = _run(root, "--all-anchors", "--base", base)
    assert done.returncode == 0, done.stdout
    assert "1 pre-existing failure(s)" in done.stdout


def test_a_conventionally_named_file_with_no_spec_keys_fails_to_load(tmp_path):
    root = _repo_with_source(tmp_path)
    (root / "x.teeth.json").write_text("{}")
    (root / "teeth-spec-y.json").write_text("{}")
    _commit(root)
    done = _run(root, "--all-anchors")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "x.teeth.json: LOAD FAILED" in done.stdout
    assert "teeth-spec-y.json: LOAD FAILED" in done.stdout
