"""Report the afk morning state as text the session-start hook and /standup can show.

This module knows where afk-agent-system lives on a machine, runs
``afk-driver --inbox-digest`` with a timeout, and turns every outcome into text.

Config contract
---------------
The file is ``~/.workshop/afk-inbox/afk-inbox.toml`` (``HOME`` is read at call
time). An absent file switches the feature off: no output and no process. Keys:

- ``afk_checkout`` (required): absolute path to the afk-agent-system checkout.
- ``timeout_seconds`` (optional, default 10): a finite number greater than 0.

Any other problem with the file, the checkout or the run yields one line,
``afk inbox unknown: <cause>``, where the cause is one of ``config unreadable``,
``checkout missing``, ``timed out`` or ``failed``. Nothing from the process's
output or from an exception is ever placed in that line.
"""

from __future__ import annotations

import argparse
import math
import os
import subprocess
import sys
import tomllib
import unicodedata
from pathlib import Path
from typing import NamedTuple

CONFIG_REL = Path(".workshop") / "afk-inbox" / "afk-inbox.toml"
DEFAULT_TIMEOUT_SECONDS = 10
HEADER_MAX_CHARS = 300
POINTER_LINE = "Run /standup for the items."
SECTION_HEADING = "## afk inbox"


class InboxResult(NamedTuple):
    kind: str  # "off", "empty", "digest" or "unknown"
    text: str


def _unknown(cause: str) -> InboxResult:
    return InboxResult("unknown", f"afk inbox unknown: {cause}")


def _read_config(config_path: Path) -> tuple[str, float] | None:
    """Return (afk_checkout, timeout) or None when the config is unusable."""
    try:
        data = tomllib.loads(config_path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    checkout = data.get("afk_checkout")
    if not isinstance(checkout, str) or not Path(checkout).is_absolute():
        return None
    timeout = data.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
        return None
    try:
        finite = math.isfinite(timeout)
    except OverflowError:
        finite = False
    if not finite:
        return None
    return checkout, timeout


def _clean(line: str) -> str:
    spaced = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in line)
    return " ".join(spaced.split())


def fetch(home: Path | None = None, runner=subprocess.run) -> InboxResult:
    if home is None:
        home = Path(os.environ.get("HOME") or Path.home())
    config_path = home / CONFIG_REL
    if not config_path.is_file():
        return InboxResult("off", "")
    config = _read_config(config_path)
    if config is None:
        return _unknown("config unreadable")
    checkout, timeout = config
    if not Path(checkout).is_dir():
        return _unknown("checkout missing")
    try:
        completed = runner(
            ["uv", "run", "--directory", checkout, "afk-driver", "--inbox-digest", "--project", checkout],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return _unknown("timed out")
    except OSError:
        return _unknown("failed")
    if completed.returncode != 0:
        return _unknown("failed")
    stdout = completed.stdout
    if not stdout.strip():
        return InboxResult("empty", "")
    lines = [_clean(raw) for raw in stdout.split("\n")]
    return InboxResult("digest", "\n".join(line for line in lines if line))


def header_line(result: InboxResult) -> str:
    if result.kind in ("off", "empty"):
        return ""
    if result.kind == "unknown":
        return result.text
    first = result.text.split("\n", 1)[0]
    if len(first) > HEADER_MAX_CHARS:
        return first[: HEADER_MAX_CHARS - 3] + "..."
    return first


def hook_lines(result: InboxResult) -> list[str]:
    header = header_line(result)
    if not header:
        return []
    if header.startswith("inbox: "):
        return [SECTION_HEADING, header, POINTER_LINE]
    return [SECTION_HEADING, header]


def main_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="afk_inbox")
    parser.add_argument("--header", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = fetch(runner=subprocess.run)
        text = header_line(result) if args.header else result.text
    except Exception:
        text = "afk inbox unknown: failed"
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
