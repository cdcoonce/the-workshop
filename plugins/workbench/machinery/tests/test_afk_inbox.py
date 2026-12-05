"""afk inbox engine module: config gate, runner outcomes, text shaping, CLI (#1359)."""

from __future__ import annotations

import importlib.util
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ENGINE_PATH = Path(__file__).resolve().parent.parent / "engine" / "afk_inbox.py"

TWO_ITEMS = (
    "inbox: 2 item(s) | degraded | o/r is waiting on a merge. | cost $0.25 | snapshot 2026-12-03T09:12:44+00:00\n"
    "- merge_staging | Merge staging | o/r | 3d | Carries 2 issues. | review and merge: https://github.com/o/r/pull/7\n"
    "- held | T | o/r | 9d | Held. | lift or keep: none\n"
)


@pytest.fixture
def afk_inbox():
    spec = importlib.util.spec_from_file_location("afk_inbox_under_test", ENGINE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeRunner:
    """Records every call; returns a canned completed process or raises."""

    def __init__(self, stdout="", stderr="", returncode=0, raises=None, outputs=None):
        self.calls = []
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.raises = raises
        self.outputs = outputs

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.raises is not None:
            raise self.raises
        stdout = self.outputs[len(self.calls) - 1] if self.outputs else self.stdout
        return SimpleNamespace(returncode=self.returncode, stdout=stdout, stderr=self.stderr)


def _config_path(home: Path) -> Path:
    path = home / ".workshop" / "afk-inbox" / "afk-inbox.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _write(home: Path, content) -> None:
    path = _config_path(home)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _valid(home: Path, extra: str = "") -> Path:
    checkout = home / "afk-checkout"
    checkout.mkdir(exist_ok=True)
    _write(home, f'afk_checkout = "{checkout}"\n{extra}')
    return checkout


def _run(afk_inbox, home, **runner_kwargs):
    runner = FakeRunner(**runner_kwargs)
    return afk_inbox.fetch(home=home, runner=runner), runner


# --- off ------------------------------------------------------------------


def test_no_config_is_off(afk_inbox, tmp_path):
    result, runner = _run(afk_inbox, tmp_path)
    assert (result.kind, result.text) == ("off", "")
    assert runner.calls == []
    assert afk_inbox.header_line(result) == ""
    assert afk_inbox.hook_lines(result) == []


def test_directory_at_config_path_is_off(afk_inbox, tmp_path):
    _config_path(tmp_path).mkdir()
    result, runner = _run(afk_inbox, tmp_path)
    assert result.kind == "off"
    assert runner.calls == []


# --- config unreadable ------------------------------------------------------


def _bad_configs(tmp_path):
    good = tmp_path / "good-checkout"
    good.mkdir()
    missing = tmp_path / "does-not-exist"
    return {
        "invalid toml": b"not = [toml",
        "empty file": b"",
        "checkout int": b"afk_checkout = 5\n",
        "checkout relative": b'afk_checkout = "relative/dir"\n',
        "timeout zero": f'afk_checkout = "{good}"\ntimeout_seconds = 0\n'.encode(),
        "timeout negative": f'afk_checkout = "{good}"\ntimeout_seconds = -1\n'.encode(),
        "timeout string": f'afk_checkout = "{good}"\ntimeout_seconds = "10"\n'.encode(),
        "timeout bool": f'afk_checkout = "{good}"\ntimeout_seconds = true\n'.encode(),
        "not utf8": b"\xff\xfe\x00",
        "missing checkout and bad timeout": f'afk_checkout = "{missing}"\ntimeout_seconds = 0\n'.encode(),
    }


@pytest.mark.parametrize(
    "name",
    [
        "invalid toml",
        "empty file",
        "checkout int",
        "checkout relative",
        "timeout zero",
        "timeout negative",
        "timeout string",
        "timeout bool",
        "not utf8",
        "missing checkout and bad timeout",
    ],
)
def test_bad_config_is_config_unreadable(afk_inbox, tmp_path, name):
    _write(tmp_path, _bad_configs(tmp_path)[name])
    result, runner = _run(afk_inbox, tmp_path)
    assert result.kind == "unknown"
    assert result.text == "afk inbox unknown: config unreadable"
    assert runner.calls == []


# --- checkout missing ---------------------------------------------------------


def test_nonexistent_checkout_is_checkout_missing(afk_inbox, tmp_path):
    _write(tmp_path, f'afk_checkout = "{tmp_path / "nope"}"\n')
    result, runner = _run(afk_inbox, tmp_path)
    assert result.kind == "unknown"
    assert result.text == "afk inbox unknown: checkout missing"
    assert runner.calls == []


def test_regular_file_checkout_is_checkout_missing(afk_inbox, tmp_path):
    a_file = tmp_path / "plain-file"
    a_file.write_text("x")
    _write(tmp_path, f'afk_checkout = "{a_file}"\n')
    result, runner = _run(afk_inbox, tmp_path)
    assert result.kind == "unknown"
    assert result.text == "afk inbox unknown: checkout missing"
    assert runner.calls == []


# --- runner call --------------------------------------------------------------


def test_runner_called_once_with_exact_arguments(afk_inbox, tmp_path):
    checkout = _valid(tmp_path)
    _, runner = _run(afk_inbox, tmp_path)
    assert len(runner.calls) == 1
    args, kwargs = runner.calls[0]
    assert args == (
        ["uv", "run", "--directory", str(checkout), "afk-driver", "--inbox-digest", "--project", str(checkout)],
    )
    assert kwargs == {"capture_output": True, "text": True, "check": False, "timeout": 10}


def test_timeout_seconds_float_is_passed(afk_inbox, tmp_path):
    _valid(tmp_path, "timeout_seconds = 2.5\n")
    _, runner = _run(afk_inbox, tmp_path)
    assert runner.calls[0][1]["timeout"] == 2.5


@pytest.mark.parametrize(
    "literal",
    ["inf", "-inf", "nan", "1" + "0" * 399],
    ids=["inf", "negative-inf", "nan", "400-digit-int"],
)
def test_non_finite_timeout_is_config_unreadable(afk_inbox, tmp_path, literal):
    _valid(tmp_path, f"timeout_seconds = {literal}\n")
    result, runner = _run(afk_inbox, tmp_path)
    assert result.text == "afk inbox unknown: config unreadable"
    assert result.kind == "unknown"
    assert len(runner.calls) == 0


@pytest.mark.parametrize("literal,expected", [("0.5", 0.5), ("30", 30)])
def test_finite_timeout_is_passed_to_the_runner(afk_inbox, tmp_path, literal, expected):
    _valid(tmp_path, f"timeout_seconds = {literal}\n")
    _, runner = _run(afk_inbox, tmp_path)
    assert len(runner.calls) == 1
    assert runner.calls[0][1]["timeout"] == expected


def test_module_docstring_says_finite(afk_inbox):
    assert "a finite number greater than 0" in afk_inbox.__doc__


# --- runner outcomes ------------------------------------------------------------


@pytest.mark.parametrize(
    ("raises", "cause"),
    [
        (subprocess.TimeoutExpired(cmd="x", timeout=1), "timed out"),
        (FileNotFoundError("uv"), "failed"),
        (PermissionError("denied"), "failed"),
        (OSError("MARKER-OSERR"), "failed"),
    ],
)
def test_runner_exceptions(afk_inbox, tmp_path, raises, cause):
    _valid(tmp_path)
    result, runner = _run(afk_inbox, tmp_path, raises=raises)
    assert result.kind == "unknown"
    assert result.text == f"afk inbox unknown: {cause}"
    assert len(runner.calls) == 1
    assert "MARKER" not in result.text


def test_timeout_is_not_retried_even_if_a_retry_would_succeed(afk_inbox, tmp_path):
    _valid(tmp_path)
    calls = []

    def runner(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd="x", timeout=1)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = afk_inbox.fetch(home=tmp_path, runner=runner)
    assert result.kind == "unknown"
    assert result.text == "afk inbox unknown: timed out"
    assert len(calls) == 1


def test_nonzero_returncode_is_failed_and_leaks_nothing(afk_inbox, tmp_path):
    _valid(tmp_path)
    result, runner = _run(
        afk_inbox, tmp_path, returncode=2, stdout="inbox: 1 item(s) | x", stderr="MARKER-STDERR"
    )
    assert result.kind == "unknown"
    assert result.text == "afk inbox unknown: failed"
    assert len(runner.calls) == 1
    assert "MARKER" not in result.text
    assert "MARKER" not in afk_inbox.header_line(result)
    assert all("MARKER" not in line for line in afk_inbox.hook_lines(result))


def test_nonzero_returncode_with_empty_stdout_is_not_empty(afk_inbox, tmp_path):
    _valid(tmp_path)
    result, runner = _run(afk_inbox, tmp_path, returncode=1, stdout="")
    assert result.kind == "unknown"
    assert result.text == "afk inbox unknown: failed"
    assert len(runner.calls) == 1


# --- empty ---------------------------------------------------------------------


@pytest.mark.parametrize("stdout", ["", "\n  \n"])
def test_blank_stdout_is_empty(afk_inbox, tmp_path, stdout):
    _valid(tmp_path)
    result, _ = _run(afk_inbox, tmp_path, stdout=stdout)
    assert (result.kind, result.text) == ("empty", "")
    assert afk_inbox.header_line(result) == ""
    assert afk_inbox.hook_lines(result) == []


# --- digest --------------------------------------------------------------------


def test_digest_text_header_and_hook_lines(afk_inbox, tmp_path):
    _valid(tmp_path)
    result, _ = _run(afk_inbox, tmp_path, stdout=TWO_ITEMS)
    first = TWO_ITEMS.split("\n")[0]
    assert result.kind == "digest"
    assert result.text == TWO_ITEMS[:-1]
    assert afk_inbox.header_line(result) == first
    assert afk_inbox.hook_lines(result) == ["## afk inbox", first, "Run /standup for the items."]


def test_digest_unknown_line_has_no_pointer(afk_inbox, tmp_path):
    _valid(tmp_path)
    result, _ = _run(afk_inbox, tmp_path, stdout="inbox unknown: snapshot missing\n")
    assert result.kind == "digest"
    assert afk_inbox.hook_lines(result) == ["## afk inbox", "inbox unknown: snapshot missing"]


def test_unknown_result_hook_lines(afk_inbox, tmp_path):
    _valid(tmp_path)
    result, _ = _run(afk_inbox, tmp_path, raises=subprocess.TimeoutExpired(cmd="x", timeout=1))
    assert result.kind == "unknown"
    assert afk_inbox.hook_lines(result) == ["## afk inbox", "afk inbox unknown: timed out"]


@pytest.mark.parametrize("line", ["something else", "inbox:x"])
def test_other_first_lines_have_no_pointer(afk_inbox, tmp_path, line):
    _valid(tmp_path)
    result, _ = _run(afk_inbox, tmp_path, stdout=line + "\n")
    assert afk_inbox.hook_lines(result) == ["## afk inbox", line]


# --- cleaning and header cap --------------------------------------------------------


def test_cleaning_controls_and_carriage_return(afk_inbox, tmp_path):
    _valid(tmp_path)
    stdout = "inbox: 1 item(s) | a\x1b[31mb\u202ec\r | x\n- k | t\x00t\n"
    result, _ = _run(afk_inbox, tmp_path, stdout=stdout)
    assert result.text == "inbox: 1 item(s) | a [31mb c | x\n- k | t t"


def test_cleaning_matches_escape_text_literal(afk_inbox, tmp_path):
    # The same input, spelled with a plain escape sequence for U+202E.
    _valid(tmp_path)
    stdout = "inbox: 1 | a" + chr(0x202E) + "b\n"
    result, _ = _run(afk_inbox, tmp_path, stdout=stdout)
    assert result.text == "inbox: 1 | a b"


def test_split_is_on_newline_only(afk_inbox, tmp_path):
    _valid(tmp_path)
    result, _ = _run(afk_inbox, tmp_path, stdout="inbox: 1 | a\rb\n")
    assert result.text == "inbox: 1 | a b"


def test_long_header_is_cut_to_300(afk_inbox, tmp_path):
    _valid(tmp_path)
    result, _ = _run(afk_inbox, tmp_path, stdout="inbox: " + "x" * 400 + "\n")
    header = afk_inbox.header_line(result)
    assert len(header) == 300
    assert header.endswith("...")
    assert header.startswith("inbox: xxx")


def test_header_of_exactly_300_is_unchanged(afk_inbox, tmp_path):
    _valid(tmp_path)
    line = "inbox: " + "x" * 293
    assert len(line) == 300
    result, _ = _run(afk_inbox, tmp_path, stdout=line + "\n")
    assert afk_inbox.header_line(result) == line


def test_header_of_301_is_cut_to_300(afk_inbox, tmp_path):
    _valid(tmp_path)
    line = "inbox: " + "x" * 294
    assert len(line) == 301
    result, _ = _run(afk_inbox, tmp_path, stdout=line + "\n")
    header = afk_inbox.header_line(result)
    assert len(header) == 300
    assert header.endswith("...")


# --- no caching, HOME at call time ---------------------------------------------------


def test_no_caching(afk_inbox, tmp_path):
    _valid(tmp_path)
    runner = FakeRunner(outputs=["inbox unknown: first\n", "inbox unknown: second\n"])
    first = afk_inbox.fetch(home=tmp_path, runner=runner)
    second = afk_inbox.fetch(home=tmp_path, runner=runner)
    assert (first.text, second.text) == ("inbox unknown: first", "inbox unknown: second")
    assert len(runner.calls) == 2


def test_home_is_read_at_call_time(afk_inbox, tmp_path, monkeypatch):
    with_config = tmp_path / "with"
    without = tmp_path / "without"
    with_config.mkdir()
    without.mkdir()
    checkout = _valid(with_config)
    monkeypatch.setenv("HOME", str(with_config))
    runner = FakeRunner(stdout="")
    afk_inbox.fetch(runner=runner)
    assert len(runner.calls) == 1
    assert str(checkout) in runner.calls[0][0][0]
    monkeypatch.setenv("HOME", str(without))
    runner2 = FakeRunner()
    assert afk_inbox.fetch(runner=runner2).kind == "off"
    assert runner2.calls == []


# --- CLI -------------------------------------------------------------------------------


def _patch_run(afk_inbox, monkeypatch, **kwargs):
    runner = FakeRunner(**kwargs)
    monkeypatch.setattr(afk_inbox.subprocess, "run", runner)
    return runner


def test_cli_prints_digest(afk_inbox, tmp_path, monkeypatch, capsys):
    _valid(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_run(afk_inbox, monkeypatch, stdout=TWO_ITEMS)
    assert afk_inbox.main_cli([]) == 0
    assert capsys.readouterr().out == TWO_ITEMS
    assert afk_inbox.main_cli(["--header"]) == 0
    assert capsys.readouterr().out == TWO_ITEMS.split("\n")[0] + "\n"


def test_cli_no_config_prints_nothing(afk_inbox, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    runner = _patch_run(afk_inbox, monkeypatch)
    assert afk_inbox.main_cli([]) == 0
    assert capsys.readouterr().out == ""
    assert afk_inbox.main_cli(["--header"]) == 0
    assert capsys.readouterr().out == ""
    assert runner.calls == []


def test_cli_unexpected_exception(afk_inbox, tmp_path, monkeypatch, capsys):
    _valid(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_run(afk_inbox, monkeypatch, raises=RuntimeError("boom"))
    assert afk_inbox.main_cli([]) == 0
    out = capsys.readouterr().out
    assert out == "afk inbox unknown: failed\n"
    assert "boom" not in out


def test_cli_timeout_both_modes(afk_inbox, tmp_path, monkeypatch, capsys):
    _valid(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_run(afk_inbox, monkeypatch, raises=subprocess.TimeoutExpired(cmd="x", timeout=1))
    for argv in ([], ["--header"]):
        assert afk_inbox.main_cli(argv) == 0
        assert capsys.readouterr().out == "afk inbox unknown: timed out\n"


def test_cli_checkout_missing_both_modes(afk_inbox, tmp_path, monkeypatch, capsys):
    _write(tmp_path, f'afk_checkout = "{tmp_path / "nope"}"\n')
    monkeypatch.setenv("HOME", str(tmp_path))
    _patch_run(afk_inbox, monkeypatch)
    for argv in ([], ["--header"]):
        assert afk_inbox.main_cli(argv) == 0
        assert capsys.readouterr().out == "afk inbox unknown: checkout missing\n"


def test_cli_unknown_flag_exits_2(afk_inbox):
    with pytest.raises(SystemExit) as exc:
        afk_inbox.main_cli(["--bogus"])
    assert exc.value.code == 2


# --- script entry -------------------------------------------------------------------------


def test_script_entry_exits_zero_silently(tmp_path, monkeypatch, capfd):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", [str(ENGINE_PATH)])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(ENGINE_PATH), run_name="__main__")
    assert exc.value.code == 0
    assert capfd.readouterr().out == ""
