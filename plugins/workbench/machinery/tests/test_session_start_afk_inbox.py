"""SessionStart appends the afk inbox section, and never breaks on it (#1360)."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

import afk_inbox
import graph_gardener

ENGINE_DIR = Path(__file__).resolve().parent.parent / "engine"
Run = Callable[[dict[str, object]], str]

DIGEST_TEXT = (
    "inbox: 2 item(s) | degraded | o/r is waiting on a merge. | cost $0.25 | snapshot 2026-12-03T09:12:44+00:00\n"
    "- merge_staging | SECRET-TITLE | o/r | 3d | Carries 2 issues. | review and merge: https://github.com/o/r/pull/7"
)
DIGEST = afk_inbox.InboxResult("digest", DIGEST_TEXT)
DIGEST_SECTION = (
    "\n\n## afk inbox\n"
    "inbox: 2 item(s) | degraded | o/r is waiting on a merge. | cost $0.25 | snapshot 2026-12-03T09:12:44+00:00\n"
    "Run /standup for the items."
)


class Harness:
    """A temporary vault whose hook run reads whatever ``fetch`` is set to."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        self.monkeypatch = monkeypatch
        self.capsys = capsys
        self.calls: list[tuple[tuple, dict]] = []
        self.module = None

    def set_fetch(self, result: object) -> None:
        def fake(*args, **kwargs):
            self.calls.append((args, kwargs))
            if isinstance(result, Exception):
                raise result
            return result

        self.monkeypatch.setattr(afk_inbox, "fetch", fake)

    def run(self, event: dict[str, object] | None = None) -> str:
        self.monkeypatch.setattr(self.module.sys, "stdin", io.StringIO(json.dumps(event or {})))
        assert self.module.main() == 0
        return json.loads(self.capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]


@pytest.fixture
def harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Harness:
    # Load the hook by path BEFORE any replacement is installed.
    spec = importlib.util.spec_from_file_location("session_start_afk_inbox", ENGINE_DIR / "session-start.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    home = tmp_path / "home"
    home.mkdir()
    vault = tmp_path / "vault"
    (vault / ".vault").mkdir(parents=True)
    (vault / ".vault" / "vault.json").write_text("{}")
    (vault / ".vault-context").write_text("personal")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(vault))
    monkeypatch.setattr(module, "pull", lambda root: SimpleNamespace(success=True, message="test sync"))
    monkeypatch.setattr(module, "load_context", lambda root: SimpleNamespace(summary="test summary"))
    monkeypatch.setattr(graph_gardener, "queue_summary", lambda root, ctx: "")
    h = Harness(monkeypatch, capsys)
    h.module = module
    return h


def test_digest_section_is_appended_and_off_empty_leave_context_unchanged(harness: Harness) -> None:
    harness.set_fetch(DIGEST)
    context = harness.run()

    assert context.endswith(DIGEST_SECTION)
    assert "SECRET-TITLE" not in context
    assert "merge_staging" not in context

    baseline = context.removesuffix(DIGEST_SECTION)
    for kind in ("off", "empty"):
        harness.set_fetch(afk_inbox.InboxResult(kind, ""))
        quiet = harness.run()
        assert "afk inbox" not in quiet
        assert quiet == baseline


@pytest.mark.parametrize(
    "result, tail",
    [
        (afk_inbox.InboxResult("unknown", "afk inbox unknown: timed out"), "\n\n## afk inbox\nafk inbox unknown: timed out"),
        (afk_inbox.InboxResult("digest", "inbox unknown: snapshot missing"), "\n\n## afk inbox\ninbox unknown: snapshot missing"),
    ],
)
def test_unknown_results_show_header_only(harness: Harness, result: object, tail: str) -> None:
    harness.set_fetch(result)
    context = harness.run()

    assert context.endswith(tail)
    assert "Run /standup" not in context


def test_section_identical_for_every_source(harness: Harness) -> None:
    harness.set_fetch(DIGEST)
    tails = set()
    for source in ("startup", "resume", "clear", "compact"):
        context = harness.run({"source": source})
        assert "## afk inbox" in context
        tails.add(context[context.index("## afk inbox"):])
    assert len(tails) == 1


def test_inbox_failures_never_break_session_start(harness: Harness) -> None:
    # (a) the section is present when everything works
    harness.set_fetch(DIGEST)
    assert "## afk inbox" in harness.run()

    def assert_soft(context: str) -> None:
        assert "test summary" in context
        assert "afk inbox" not in context
        assert "boom" not in context

    # (b) fetch raises
    harness.set_fetch(RuntimeError("boom"))
    assert_soft(harness.run())

    # (c) fetch restored, hook_lines raises
    harness.set_fetch(DIGEST)

    def bad_hook_lines(result):
        raise RuntimeError("boom")

    harness.monkeypatch.setattr(afk_inbox, "hook_lines", bad_hook_lines)
    assert_soft(harness.run())

    # (d) the import itself fails
    harness.monkeypatch.setitem(sys.modules, "afk_inbox", None)
    assert_soft(harness.run())


def test_inbox_follows_gardener_and_survives_gardener_failure(harness: Harness) -> None:
    harness.set_fetch(DIGEST)
    harness.monkeypatch.setattr(graph_gardener, "queue_summary", lambda root, ctx: "GARDENER-LINE")
    context = harness.run()
    assert context.index("GARDENER-LINE") < context.index("## afk inbox")

    def raising(root, ctx):
        raise RuntimeError("gardener down")

    harness.monkeypatch.setattr(graph_gardener, "queue_summary", raising)
    context = harness.run()
    assert context.endswith(DIGEST_SECTION)


def test_fetch_called_once_with_no_arguments(harness: Harness) -> None:
    harness.set_fetch(DIGEST)
    harness.run()
    assert harness.calls == [((), {})]
