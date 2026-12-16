#!/usr/bin/env python3
"""Verify a test suite actually has teeth, by breaking the code on purpose.

A green suite proves the tests ran, not that they would notice if the code
were wrong. This script re-injects a defect the code is supposed to prevent,
re-runs the suite, and reports which tests — if any — went red. A mutant that
nothing catches names an untested property. A test that catches no mutant is
carrying no weight.

Five distinctions the tool exists to keep straight, because a hand-rolled
version of this loop gets them wrong:

1. **An unapplied mutation is not a surviving mutation.** If the anchor text
   no longer matches the source, or the target file is gone, the spec has
   drifted. Reporting that as a survivor sends someone hunting for a missing
   test that already exists.
2. **A red baseline invalidates the whole run.** Against an already-failing
   suite every mutant looks killed. The run refuses rather than emitting a
   reassuring matrix.
3. **"Not computed" is not "nothing found."** Without a collect command the
   never-killed list is unknown, and is reported as unknown rather than as an
   empty all-clear.
4. **A run that named no failing test scored nothing.** A mutant that does not
   compile, or a test command that aborts before collection, exits non-zero
   with no ``FAILED`` line anywhere. That is the harness breaking, not an
   assertion catching the defect, so it is reported ``unscored`` rather than
   counted as a kill. Absence of a failure signal is never evidence of one.
5. **Cached bytecode is not the code on disk.** CPython validates a ``.pyc``
   against the source's byte size and its mtime truncated to whole seconds,
   neither of which a same-length replacement written inside that second
   disturbs — so the interpreter loads the old bytecode and the mutation never
   runs. Every run purges the mutated module's cache and executes with
   bytecode writing disabled, because a mutant that never executed is reported
   as a survivor and reads exactly like a real gap.
6. **A kill is a claim about the test's oracle, not about reality.** A mutant
   dying proves the test is sensitive to a change in *our source*. If the
   assertion ran against a recording double, that double's oracle IS the code
   under test, so the kill was guaranteed by construction and bounds only what
   was passed — never that the real dependency accepts it. Each mutant
   therefore declares its ``oracle``, and the report keeps the two kinds of
   kill apart instead of summing them into one reassuring number.

The source file is restored from its saved bytes in a `finally`, never by
`git checkout`, and a CRLF file comes back byte-identical rather than
rewritten with LF endings. The `finally` runs on an exception, Ctrl-C, SIGTERM
and SIGHUP (the CLI turns the last two into an exception; a library caller of
`run_teeth_check` installs no handlers), and the test command's whole process
group dies with the run. It cannot run on SIGKILL or power loss, so each
mutation target is also locked by the OS (a second run on the same file
refuses) and journalled in a state directory (``~/.workshop/detector-teeth-check``,
or ``$TEETH_CHECK_STATE_DIR``): the next run on that target, or ``--recover``,
puts the original back, but only if the file still holds the exact mutant the
dead run wrote. A restore likewise never overwrites a file someone edited while
the mutant was on disk; it saves the original beside the journal and refuses.

A long spec runs in resumable slices with one honest tally: ``--budget SECONDS``
runs pending rows into a ledger until the next would overrun, then exits 3
(re-run the same command), and ``--report`` prints the ledger and runs nothing.
The ledger is keyed by a fingerprint of the working tree (tracked plus
untracked, non-ignored files, minus the spec) and the spec's settings, so
verdicts from different trees never mix, and the never-killed list is computed
only once every row is recorded. A hand-cut slice spec cannot do this: it prints
a never-killed list that is false for the whole spec.
"""

from __future__ import annotations

import argparse
import base64
import collections
import contextlib
import dataclasses
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

_FAILED_RE = re.compile(r"^FAILED\s+(\S+)", re.MULTILINE)
_COLLECTED_RE = re.compile(r"^(\S+::\S+)\s*$", re.MULTILINE)

# vitest's id shape is `<file> > <describe...> > <test>`. A file that failed
# to even *transform* (a syntax error in the mutated source) prints a FAIL
# line with no ` > ` in it at all — `FAIL  x.test.ts [ x.test.ts ]` — and that
# must NOT parse as a failing test: nothing in that file was ever evaluated,
# so scoring it as a kill would manufacture teeth for a property that may
# still be untested. Requiring a file-path-shaped prefix (ending in a known
# JS/TS test-file extension) before the first ` > ` is what tells the two
# apart, and the same constraint keeps the collected-ids regex from mistaking
# a stray output line for a test id.
_JS_TEST_FILE_EXTENSIONS = "tsx|mts|cts|mjs|cjs|jsx|ts|js"
_VITEST_FAILED_RE = re.compile(
    rf"^\s*FAIL\s+(\S+\.(?:{_JS_TEST_FILE_EXTENSIONS}) > .+)$", re.MULTILINE
)
_VITEST_COLLECTED_RE = re.compile(
    rf"^(\S+\.(?:{_JS_TEST_FILE_EXTENSIONS}) > .+)$", re.MULTILINE
)

Runner = Callable[[list[str]], "tuple[int, str]"]


class BaselineNotGreen(Exception):
    """Raised when the suite fails before any mutation is applied."""


class SpecError(Exception):
    """Raised when a spec is unreadable — a refusal, never a verdict."""


class Interrupted(BaseException):
    """Raised by ``main``'s SIGTERM/SIGHUP handler so ``finally`` restores run.

    A ``BaseException``, like ``KeyboardInterrupt``: nothing that catches
    ``Exception`` may swallow a request to stop.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


class TargetLocked(Exception):
    """Raised when another live run holds a mutation target's lock."""

    def __init__(self, path: Path, pid: int | None) -> None:
        super().__init__(
            f"another teeth_check run (pid {pid if pid is not None else 'unknown'})"
            f" holds {path}"
        )
        self.path = path
        self.pid = pid


class StateDirUnusable(Exception):
    """Raised when the state directory cannot be created or written.

    ``$TEETH_CHECK_STATE_DIR`` may name a regular file, or a place this user
    cannot write. Nothing has been mutated, and running on without the lock
    and the journal would defeat both, so it is a refusal, not a crash.
    """

    def __init__(self, state: Path, cause: OSError) -> None:
        super().__init__(f"cannot use the state directory {state}: {cause}")
        self.state = state
        self.cause = cause


class RecoveryRefused(Exception):
    """Raised when a killed run's mutant cannot be undone without clobbering."""

    def __init__(self, path: Path, saved: Path | None) -> None:
        if saved is None:
            # The record claimed a mutant but is unreadable, so there is no
            # original to save and nothing safe to write.
            message = (
                f"{path} may hold a mutant a killed run left in it, but that "
                "run's journal record is malformed; the file was not touched "
                "and the record is cleared. Check the file by hand"
            )
        else:
            message = (
                f"{path} changed after a killed run left a mutant in it; "
                f"the original is saved at {saved}"
            )
        super().__init__(message)
        self.path = path
        self.saved = saved


class ConcurrentEdit(Exception):
    """Raised when a target was edited while its mutant was on disk."""

    def __init__(self, path: Path, saved: Path) -> None:
        super().__init__(
            f"{path} was edited while a mutant was on disk; left as found, "
            f"the original is saved at {saved}"
        )
        self.path = path
        self.saved = saved


class TargetUnreadable(Exception):
    """Raised when a mutant's target file cannot be read.

    Scoped to one mutant, unlike ``SpecError``: the spec loaded fine, but this
    row names a file that cannot be read. It is a spec error on that row,
    like a stale anchor, and the other rows still get checked.
    """


#: What executed the assertion that scored a mutant.
#:
#: ``real`` — the actual dependency ran (a live client, a real database, the
#: genuine library call). The kill bounds behaviour.
#: ``double`` — a stand-in recorded the call. The kill bounds the argument that
#: was passed and nothing else, because the double is built from the shape the
#: code under test emits.
ORACLES = ("real", "double")

#: Per-mutant expectation. ``killed`` is the ordinary claim — this defect
#: should be caught. ``survived`` marks a positive control: a mutation
#: declared, by construction, to be semantically inert. Without one, a run in
#: which every mutant dies cannot distinguish "the tests have teeth" from
#: "this rig reports red for everything" — there is no row proving it can
#: also report green.
EXPECTATIONS = ("killed", "survived")


@dataclass(frozen=True)
class Mutation:
    label: str
    path: Path
    find: str
    replace: str
    oracle: str | None = None
    expect: str = "killed"
    why: str | None = None


@dataclass
class Spec:
    test_command: list[str]
    mutants: list[Mutation]
    collect_command: list[str] | None = None
    runner: str = "pytest"


@dataclass
class MutantResult:
    label: str
    status: str  # "killed" | "survived" | "not-applied" | "unscored" | "control-held" | "control-broken"
    killed_by: list[str] = field(default_factory=list)
    detail: str = ""
    oracle: str | None = None
    expect: str = "killed"
    why: str | None = None


@dataclass
class Report:
    mutants: list[MutantResult]
    never_killed: list[str] | None

    def survivors(self) -> list[MutantResult]:
        """Mutants no test caught — each names an untested property.

        A held control (``expect="survived"`` that stayed green) is not a
        survivor: it is the same run outcome under an opposite meaning,
        because its author declared it in advance. ``status`` keeps the two
        apart, so this never needs to filter on ``expect``.
        """
        return [m for m in self.mutants if m.status == "survived"]

    def unapplied(self) -> list[MutantResult]:
        """Mutants whose anchor or target file failed — broken spec, not weak tests."""
        return [m for m in self.mutants if m.status == "not-applied"]

    def unscored(self) -> list[MutantResult]:
        """Mutants whose run produced no readable verdict — measured nothing."""
        return [m for m in self.mutants if m.status == "unscored"]

    def double_only_kills(self) -> list[MutantResult]:
        """Kills scored solely against a stand-in.

        Not a failure — a *scoped* claim. The mutation changed what the double
        observed, which is guaranteed the moment the double records the code's
        own output. Nothing here says the real collaborator accepts it.
        """
        return [m for m in self.mutants if m.status == "killed" and m.oracle == "double"]

    def controls_held(self) -> list[MutantResult]:
        """Controls that stayed green, as their author predicted.

        The positive-control result: proof the rig can report an all-clear
        rather than red for everything.
        """
        return [m for m in self.mutants if m.status == "control-held"]

    def controls_broken(self) -> list[MutantResult]:
        """Controls a test caught anyway — the inertness argument or the test is wrong.

        Which one is a human judgment, not something this tool can resolve,
        so the row is reported with its killers rather than folded into
        either the kill tally or the survivors list.
        """
        return [m for m in self.mutants if m.status == "control-broken"]


def parse_failed_tests(output: str, runner: "RunnerSpec | None" = None) -> set[str]:
    """Extract failing test ids using *runner*'s failure-summary shape.

    Defaults to pytest's ``FAILED <id>`` lines — the only shape this tool
    understood before runners became pluggable, so a caller that does not
    pass one keeps today's behaviour exactly.
    """
    spec = runner if runner is not None else RUNNERS["pytest"]
    return set(spec.failed_re.findall(output))


def parse_collected_tests(output: str, runner: "RunnerSpec | None" = None) -> list[str]:
    """Extract collected test ids using *runner*'s collect-output shape."""
    spec = runner if runner is not None else RUNNERS["pytest"]
    return spec.collected_re.findall(output)


def normalize_test_id(test_id: str) -> str:
    """Reduce a pytest node id to a form comparable across invocation roots.

    ``--collect-only`` emits ids relative to pytest's rootdir (resolved from
    the nearest pyproject.toml, often the repo root) while the FAILED summary
    emits them relative to the invocation directory. Comparing raw strings
    makes every test look like it caught nothing.

    Normalizing to ``<file basename>::<rest>`` is enough to match them. Two
    same-named test files in different directories would collide; that is
    accepted here because the alternative — parsing rootdir out of pytest's
    header — is more fragile than the collision is likely.
    """
    file_part, sep, rest = test_id.partition("::")
    return f"{Path(file_part).name}{sep}{rest}"


def _normalize_vitest_id(test_id: str) -> str:
    """Collapse internal whitespace so a FAIL-line id and a `list` id compare equal.

    `npx vitest list` and a FAIL line render the same ``file > describe >
    test`` id with different internal spacing, so comparing the raw strings
    would make every test look like it caught nothing — the same failure
    mode ``normalize_test_id`` exists to avoid for pytest, with a different
    cause.
    """
    return re.sub(r"\s+", " ", test_id).strip()


@dataclass(frozen=True)
class RunnerSpec:
    """How to read one test runner's output.

    Pulled apart from pytest because pytest's output shape used to be
    hardcoded: a vitest suite scored every mutant ``unscored`` even when it
    correctly went red, because the FAILED/collected regexes and the
    normalization that makes ids comparable are all runner-specific.
    """

    name: str
    failed_re: re.Pattern[str]
    collected_re: re.Pattern[str]
    normalize: Callable[[str], str]


RUNNERS: dict[str, RunnerSpec] = {
    "pytest": RunnerSpec(
        name="pytest",
        failed_re=_FAILED_RE,
        collected_re=_COLLECTED_RE,
        normalize=normalize_test_id,
    ),
    "vitest": RunnerSpec(
        name="vitest",
        failed_re=_VITEST_FAILED_RE,
        collected_re=_VITEST_COLLECTED_RE,
        normalize=_normalize_vitest_id,
    ),
}


def _find_matching_runner(output: str, *, exclude: str) -> str | None:
    """Return another registered runner whose failed_re matches *output*, if any.

    A row that names no failing test under the configured runner might still
    be a real red run, just parsed with the wrong shape. Checking the other
    registered runners turns a dead-end refusal — fix the mutant, fix the
    test command, neither of which can possibly help — into an actionable
    one: set the right ``runner`` in the spec.
    """
    for name, candidate in RUNNERS.items():
        if name != exclude and candidate.failed_re.search(output):
            return name
    return None


def _runner_mismatch_advice(output: str, configured: str) -> str:
    """Return the ``; set runner ...`` suffix for an unscored row, or "".

    Kept separate because the string is the whole point of the check: it is
    copied straight into a spec, so it has to be valid JSON rather than a
    Python repr, and a test can say so without driving a whole run.
    """
    other = _find_matching_runner(output, exclude=configured)
    if other is None:
        return ""
    return (
        f"; the output DOES match runner {other!r} — set "
        f"{json.dumps({'runner': other})} in the spec"
    )


def apply_mutation(text: str, find: str, replace: str) -> str:
    """Return *text* with *find* replaced by *replace*, exactly once.

    Raises on a missing anchor (the spec drifted from the source) and on an
    ambiguous one (two matches means the spec does not say which it meant).
    Both are spec errors, and both must be loud: a silent no-op would be
    indistinguishable from a mutation the tests failed to catch.

    Line endings are not part of an anchor. A newline in *find* matches
    ``\\n`` or ``\\r\\n``, so a spec resolves whichever platform saved the
    file, and newlines in *replace* are written in the file's own style.
    Only the matched span changes: re-encoding the whole text would rewrite
    every LF line of a CRLF file that was later edited elsewhere.
    """
    lines = find.replace("\r\n", "\n").split("\n")
    pattern = re.compile(r"\r?\n".join(re.escape(line) for line in lines))
    matches = list(pattern.finditer(text))
    if not matches:
        raise ValueError(f"anchor not found: {find!r}")
    if len(matches) > 1:
        raise ValueError(f"anchor is ambiguous ({len(matches)} matches): {find!r}")
    eol = "\r\n" if "\r\n" in text else "\n"
    new = replace.replace("\r\n", "\n").replace("\n", eol)
    start, end = matches[0].span()
    return text[:start] + new + text[end:]


def _read_source(path: Path) -> tuple[bytes, str]:
    """Return *path*'s exact bytes and their text, with no newline translation.

    ``read_text`` translates ``\\r\\n`` to ``\\n``, so a restore written from
    its result rewrote every line of a CRLF file: a whole-file diff on a file
    the run claims to leave byte-identical. The bytes are what the restore
    writes back. ``--check-anchors`` reads through here too, so an anchor
    cannot pass the fast check and then fail to apply in the run.

    Any ``OSError`` from the read — the file deleted or renamed, a directory
    where the file was, no permission to read it — raises
    ``TargetUnreadable`` naming the path. Every one of them means the same
    thing: this row's target cannot be mutated, so the row reports it and the
    rest of the spec still runs. Bytes that are not UTF-8 — a binary file, a
    Latin-1 source — mean the same again, and raise it too: an anchor is
    text, so there is no text to find it in. The decode gets its own
    ``except`` rather than leaning on the callers' ``except ValueError``,
    which ``UnicodeDecodeError`` would also satisfy, because only here is
    the path still in hand to name. Only the read and the decode are
    covered; nothing has been written yet, so there is nothing a caught
    error could leave unrestored.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise TargetUnreadable(f"file not found: {path}") from None
    except OSError as exc:
        raise TargetUnreadable(f"cannot read {path}: {exc.strerror or exc}") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise TargetUnreadable(f"not UTF-8: {path}") from None
    return raw, text


def _purge_cached_bytecode(path: Path) -> None:
    """Drop cached bytecode for *path* so a mutation cannot run stale.

    Only ``__pycache__`` entries for this exact module are removed, and only
    files inside it — never the directory, never a sibling module's cache.
    Bytecode is a regenerable artifact, so unlike a checkout this cannot
    destroy work.
    """
    if path.suffix != ".py":
        return
    cache_dir = path.parent / "__pycache__"
    if not cache_dir.is_dir():
        return
    for stale in cache_dir.glob(f"{path.stem}.*.pyc"):
        stale.unlink(missing_ok=True)


#: Seconds a SIGTERMed test-command group gets before it is SIGKILLed.
_KILL_GRACE_SECONDS = 5

_STATE_ENV = "TEETH_CHECK_STATE_DIR"


def _terminate_group(proc: "subprocess.Popen[str]") -> None:
    """Stop *proc* and everything it started: SIGTERM, a grace, then SIGKILL.

    The test command is ``uv`` -> pytest -> xdist workers; killing only the
    process we spawned orphans the rest, still running against the code the
    caller is about to restore.
    """
    if os.name != "posix":
        proc.kill()
        proc.wait()
        return
    group = proc.pid  # start_new_session made it the group leader
    # EPERM is macOS answering for a group whose members are all zombies.
    gone = (ProcessLookupError, PermissionError)

    def group_alive() -> bool:
        proc.poll()  # reap the leader, or it counts as a live member
        try:
            os.killpg(group, 0)
        except gone:
            return False
        return True

    with contextlib.suppress(*gone):
        os.killpg(group, signal.SIGTERM)
    deadline = time.monotonic() + _KILL_GRACE_SECONDS
    while group_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    with contextlib.suppress(*gone):
        os.killpg(group, signal.SIGKILL)
    proc.wait()


def _default_runner(cmd: list[str]) -> tuple[int, str]:
    # Purging before the run is not enough on its own: without this, each run
    # writes the cache the *next* row would have to survive.
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    # Its own session, so the whole tree can be signalled as one group (and so
    # a terminal's Ctrl-C reaches only us, which then stops the group).
    extra = {"start_new_session": True} if os.name == "posix" else {}
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        **extra,  # type: ignore[arg-type]
    )
    try:
        stdout, stderr = proc.communicate()
    except BaseException:
        _terminate_group(proc)
        raise
    return proc.returncode, stdout + stderr


def _state_dir() -> Path:
    """Machine-local state: ``$TEETH_CHECK_STATE_DIR`` or ``~/.workshop/...``."""
    override = os.environ.get(_STATE_ENV)
    if override:
        return Path(override)
    return Path.home() / ".workshop" / "detector-teeth-check"


def _plain_record(path: Path) -> dict:
    return {"pid": os.getpid(), "path": str(path)}


def _save_original(path: Path, original: bytes) -> Path:
    """Keep *original* beside the journal when it cannot safely be written back."""
    digest = hashlib.sha256(original).hexdigest()
    saved = _state_dir() / "recovered" / f"{path.name}.{digest[:12]}.orig"
    try:
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_bytes(original)
    except OSError as exc:
        raise StateDirUnusable(_state_dir(), exc) from exc
    return saved


@contextlib.contextmanager
def _signals_deferred() -> Iterator[None]:
    """Hold SIGTERM/SIGHUP/SIGINT back across a file write.

    A handler that fires between ``open("wb")`` truncating a file and the write
    landing would strand an empty file that is neither the original nor the
    mutant, which no restore could then recognise. The signal is delivered the
    moment the write is over.
    """
    if not hasattr(signal, "pthread_sigmask"):
        yield
        return
    held = {signal.SIGINT, signal.SIGTERM}
    if hasattr(signal, "SIGHUP"):
        held.add(signal.SIGHUP)
    # Put back what the caller had, not "unblocked": a signal they were
    # already holding back must stay held.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, held)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


class _TargetLock:
    """An OS lock on one mutation target, whose file doubles as its journal.

    The lock is held by an open file descriptor, so the OS drops it when the
    process dies, even by SIGKILL. The file's content is one JSON object: this
    run's ``pid`` and ``path``, plus — only while a mutant is on disk — the
    original's bytes and both hashes, which is what lets a later run undo a
    mutant the dead run could not.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()
        self.lockfile = _state_dir() / "locks" / f"{digest}.lock"
        self.fd: int | None = None

    def acquire(self) -> None:
        try:
            self.lockfile.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.lockfile, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise StateDirUnusable(_state_dir(), exc) from exc
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:  # best-effort on Windows
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except (BlockingIOError, PermissionError):
            record = self._read(fd)
            os.close(fd)
            pid = record.get("pid")
            raise TargetLocked(self.path, pid if isinstance(pid, int) else None)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd

    @staticmethod
    def _read(fd: int) -> dict:
        chunks = []
        offset = 0
        while chunk := os.pread(fd, 1 << 16, offset):
            chunks.append(chunk)
            offset += len(chunk)
        try:
            record = json.loads(b"".join(chunks))
        except ValueError:
            return {}
        return record if isinstance(record, dict) else {}

    def read(self) -> dict:
        assert self.fd is not None
        return self._read(self.fd)

    def _write(self, record: dict) -> None:
        assert self.fd is not None
        data = json.dumps(record).encode("utf-8")
        os.ftruncate(self.fd, 0)
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.write(self.fd, data)
        os.fsync(self.fd)

    def clear(self) -> None:
        self._write(_plain_record(self.path))

    def begin(self, original: bytes, mutant: bytes) -> None:
        """Journal *original* durably, before the mutant reaches the disk."""
        self._write(
            {
                **_plain_record(self.path),
                "original_b64": base64.b64encode(original).decode("ascii"),
                "original_sha256": hashlib.sha256(original).hexdigest(),
                "mutant_sha256": hashlib.sha256(mutant).hexdigest(),
            }
        )

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)  # drops the lock
            self.fd = None

    def recover(self) -> tuple[str, int | None]:
        """Undo what a killed holder left behind; return ``(outcome, its pid)``.

        The original is written back only when the file still holds exactly
        the mutant the record names. Anything else — someone edited it since,
        or it is gone — is left as found.
        """
        record = self.read()
        mutant_sha = record.get("mutant_sha256")
        if not mutant_sha:
            self.clear()
            return "clean", None
        dead_pid = record.get("pid")
        dead_pid = dead_pid if isinstance(dead_pid, int) else None
        original_sha = record.get("original_sha256")
        encoded = record.get("original_b64")
        decoded: bytes | None = None
        if isinstance(encoded, str):
            try:
                decoded = base64.b64decode(encoded, validate=True)
            except ValueError:  # binascii.Error is one
                pass
        if (
            decoded is None
            or not isinstance(mutant_sha, str)
            or not isinstance(original_sha, str)
        ):
            # A record that claims a mutant but cannot be trusted: wrong types
            # (only a hand edit or a foreign writer makes them) or bad base64.
            # Never write from it. Clear it, or every later run on this target
            # would meet the same record and refuse.
            saved = _save_original(self.path, decoded) if decoded is not None else None
            self.clear()
            raise RecoveryRefused(self.path, saved)
        original = decoded
        try:
            current: str | None = hashlib.sha256(self.path.read_bytes()).hexdigest()
        except OSError:
            current = None
        if current == mutant_sha and (
            hashlib.sha256(original).hexdigest() == original_sha
        ):
            with _signals_deferred():
                self.path.write_bytes(original)
                _purge_cached_bytecode(self.path)
                self.clear()
            return "recovered", dead_pid
        if current == original_sha:
            self.clear()
            return "clean", None
        saved = _save_original(self.path, original)
        self.clear()
        raise RecoveryRefused(self.path, saved)


def _target_paths(spec: "Spec") -> list[Path]:
    return sorted({m.path.resolve() for m in spec.mutants}, key=str)


@contextlib.contextmanager
def _held_targets(
    paths: list[Path],
) -> Iterator[tuple[dict[Path, _TargetLock], list[tuple[Path, int | None]]]]:
    """Lock every path, undo any killed run's mutant, hold until the block ends.

    All locks are taken before any recovery writes, so a refusal on one target
    has mutated nothing on another. Yields the locks and the targets recovered.
    """
    locks: dict[Path, _TargetLock] = {}
    try:
        for path in paths:
            lock = _TargetLock(path)
            lock.acquire()
            locks[path] = lock
        recovered: list[tuple[Path, int | None]] = []
        for path, lock in locks.items():
            outcome, dead_pid = lock.recover()
            if outcome == "recovered":
                recovered.append((path, dead_pid))
        yield locks, recovered
    finally:
        for lock in locks.values():
            lock.release()


def _recovered_line(path: Path, dead_pid: int | None) -> str:
    pid = dead_pid if dead_pid is not None else "unknown"
    return (
        f"recovered {path}: restored the original a killed run (pid {pid}) "
        "left mutated"
    )


def _restore(
    path: Path, original: bytes, mutant: bytes, journal: _TargetLock
) -> ConcurrentEdit | None:
    """Put *original* back, unless the file is no longer what this run wrote.

    A file that is neither the mutant nor the original was edited by someone
    else while the mutant was on disk; writing the original over it would
    destroy that work, so it is left as found and the original is saved.
    """
    with _signals_deferred():
        try:
            current: bytes | None = path.read_bytes()
        except OSError:
            current = None
        edit = None
        if current == mutant:
            path.write_bytes(original)
        elif current != original:
            edit = ConcurrentEdit(path, _save_original(path, original))
        # Then drop the cache again: bytecode built from the mutant would
        # otherwise stay live and a *later* row would score this mutation.
        _purge_cached_bytecode(path)
        journal.clear()
    return edit


def run_teeth_check(spec: Spec, *, runner: Runner | None = None) -> Report:
    """Run every mutant in *spec* and report which tests caught which.

    The baseline runs first: if the suite is not green before any mutation,
    the whole exercise is meaningless and this raises rather than reporting.

    Every distinct target is locked for the whole call, before the collect
    command or the baseline, so only one run mutates a file at a time. A
    target held by another live run raises ``TargetLocked`` having mutated
    nothing; a mutant a killed run left behind is undone first (or raises
    ``RecoveryRefused`` if the file changed since). A target edited while its
    mutant was on disk raises ``ConcurrentEdit``. No signal handlers are
    installed here: that is ``main``'s job, so a library caller keeps its own.
    """
    run = _default_runner if runner is None else runner
    with _held_targets(_target_paths(spec)) as (locks, recovered):
        for path, dead_pid in recovered:
            print(_recovered_line(path, dead_pid), file=sys.stderr)
        return _score_mutants(spec, run, locks)


def _score_mutants(
    spec: Spec, run: Runner, locks: dict[Path, _TargetLock]
) -> Report:
    """Baseline, then score each mutant; the caller holds every target's lock."""
    runner_spec = RUNNERS[spec.runner]
    collected = _collect_tests(spec, run, runner_spec)
    _check_baseline(spec, run, runner_spec)
    results = [_score_one(spec, mutant, run, runner_spec, locks) for mutant in spec.mutants]
    return Report(
        mutants=results, never_killed=_never_killed(collected, results, runner_spec)
    )


def _collect_tests(
    spec: Spec, run: Runner, runner_spec: RunnerSpec
) -> list[str] | None:
    """Run the collect command; ``None`` when the spec has none."""
    if spec.collect_command is None:
        return None
    _, out = run(spec.collect_command)
    return parse_collected_tests(out, runner_spec)


def _check_baseline(spec: Spec, run: Runner, runner_spec: RunnerSpec) -> None:
    """Refuse (``BaselineNotGreen``) unless the suite is green before any mutant."""
    # A cache left from an earlier aborted run can carry mutated bytecode into
    # the baseline, where it passes unnoticed and every row after it is scored
    # against code that is not on disk.
    for mutant in spec.mutants:
        _purge_cached_bytecode(mutant.path)

    code, out = run(spec.test_command)
    if code != 0:
        raise BaselineNotGreen(
            "suite is red before mutation; every mutant would look killed:\n"
            + "\n".join(sorted(parse_failed_tests(out, runner_spec)))
        )


def _never_killed(
    collected: list[str] | None, results: list[MutantResult], runner_spec: RunnerSpec
) -> list[str] | None:
    """Collected tests no row's ``killed_by`` names; ``None`` if not collected.

    Computed from the rows' own ``killed_by`` so a full run and a ledger of
    recorded rows are the same arithmetic.
    """
    if collected is None:
        return None
    killers = {runner_spec.normalize(t) for r in results for t in r.killed_by}
    return [t for t in collected if runner_spec.normalize(t) not in killers]


def _score_one(
    spec: Spec,
    mutant: Mutation,
    run: Runner,
    runner_spec: RunnerSpec,
    locks: dict[Path, _TargetLock],
) -> MutantResult:
    """Apply one mutant, run the suite against it, restore, and return its verdict.

    The one per-mutant body: a whole run and a ledger run both call it, so a
    row means the same thing in either. The caller holds *mutant*'s lock.
    """

    def verdict(status: str, **extra: object) -> MutantResult:
        return MutantResult(
            mutant.label,
            status,
            oracle=mutant.oracle,
            expect=mutant.expect,
            why=mutant.why,
            **extra,  # type: ignore[arg-type]
        )

    try:
        original, text = _read_source(mutant.path)
    except TargetUnreadable as exc:
        return verdict("not-applied", detail=str(exc))
    try:
        mutated = apply_mutation(text, mutant.find, mutant.replace)
    except ValueError as exc:
        return verdict("not-applied", detail=str(exc))

    # A mutant that cannot compile reds the suite by breaking the import,
    # not by tripping an assertion. Catch it here rather than letting the
    # run report a kill nothing actually earned.
    if mutant.path.suffix == ".py":
        try:
            compile(mutated, str(mutant.path), "exec")
        except SyntaxError as exc:
            return verdict("unscored", detail=f"mutant does not compile: {exc}")

    mutated_bytes = mutated.encode("utf-8")
    journal = locks[mutant.path.resolve()]
    # The original is on disk in the journal before the mutant is, so a
    # run killed past any `finally` still leaves the way back.
    journal.begin(original, mutated_bytes)
    try:
        with _signals_deferred():
            mutant.path.write_bytes(mutated_bytes)
        _purge_cached_bytecode(mutant.path)
        code, out = run(spec.test_command)
    finally:
        # Restore before anything else can fail. A crash here would leave
        # deliberately-broken code in the working tree.
        edit = _restore(mutant.path, original, mutated_bytes, journal)
        if edit is not None:
            raise edit

    if code == 0:
        # A control that stays green held, as its author predicted; an
        # ordinary mutant that stays green survived. Same run outcome,
        # opposite meaning — only the control declared it in advance.
        return verdict("control-held" if mutant.expect == "survived" else "survived")

    failed = sorted(parse_failed_tests(out, runner_spec))
    if not failed:
        # Non-zero with nothing named: the command aborted before it could
        # collect (an unrecognised flag, a missing plugin, an import
        # error) — or the configured runner is simply reading the wrong
        # output shape. Scoring this as a kill would credit teeth to a
        # run that never evaluated an assertion, so check whether another
        # registered runner's shape would have matched before giving up.
        detail = (
            f"run exited {code} naming no failing test under runner "
            f"{spec.runner!r}"
        )
        detail += _runner_mismatch_advice(out, spec.runner)
        return verdict("unscored", detail=detail)

    # A control that goes red broke: something caught a mutation its
    # author argued was inert. An ordinary mutant that goes red killed,
    # as before.
    return verdict(
        "control-broken" if mutant.expect == "survived" else "killed", killed_by=failed
    )


def check_anchors(spec: Spec) -> list[tuple[str, str | None]]:
    """Check every mutant's anchor without running anything or touching disk.

    A spec's ``find`` anchors are exact source strings, so a refactor of the
    code under test can desync them silently — nothing else in this tool
    would notice until the next full run. This reads each mutant's file and
    asks ``apply_mutation`` whether the anchor still resolves to exactly one
    site, and nothing more: no baseline, no test command, no write. Fast and
    safe enough to sit ahead of a slow full run in a gate. A file it cannot
    read is that row's error, so one deleted target still leaves every other
    row checked and reported.
    """
    outcomes: list[tuple[str, str | None]] = []
    for mutant in spec.mutants:
        try:
            _, text = _read_source(mutant.path)
        except TargetUnreadable as exc:
            outcomes.append((mutant.label, str(exc)))
            continue
        try:
            apply_mutation(text, mutant.find, mutant.replace)
        except ValueError as exc:
            outcomes.append((mutant.label, str(exc)))
        else:
            outcomes.append((mutant.label, None))
    return outcomes


def _read_oracle(mutant: dict, label: str) -> str:
    """Return a mutant's declared oracle, refusing anything else.

    Omission refuses rather than defaulting. A mutant whose oracle is assumed
    is the exact false confidence this field exists to remove: the author is
    the only one who knows whether the predicted test drives the real
    dependency or a stand-in, and guessing ``real`` on their behalf would
    manufacture a guarantee nobody checked.
    """
    if "oracle" not in mutant:
        raise SpecError(
            f"mutant {label!r} declares no 'oracle'. Add one of {ORACLES}: "
            "'real' if the predicted test drives the actual dependency, "
            "'double' if a stand-in records the call. A kill against a double "
            "proves the argument was passed, not that the behaviour works."
        )
    oracle = mutant["oracle"]
    if oracle not in ORACLES:
        raise SpecError(
            f"mutant {label!r} declares oracle {oracle!r}; expected one of {ORACLES}"
        )
    return oracle


def _read_expectation(mutant: dict, label: str) -> tuple[str, str | None]:
    """Return a mutant's declared ``(expect, why)``.

    ``expect`` defaults to ``killed``, so an ordinary mutant needs no new
    key — this is additive, not a second required field alongside ``oracle``.
    A ``survived`` control is different: the whole point is a deliberate
    no-op, and a control nobody argued for is indistinguishable from a
    survivor someone decided to ignore. So ``why`` is optional documentation
    on any mutant, but required — and non-blank — exactly when ``expect`` is
    ``survived``.
    """
    expect = mutant.get("expect", "killed")
    if expect not in EXPECTATIONS:
        raise SpecError(
            f"mutant {label!r} declares expect {expect!r}; expected one of "
            f"{EXPECTATIONS}"
        )
    why = mutant.get("why")
    if expect == "survived" and not (why and why.strip()):
        raise SpecError(
            f"mutant {label!r} declares expect='survived' with no 'why': a "
            "control without a stated argument for its own inertness is "
            "indistinguishable from a survivor someone decided to ignore."
        )
    return expect, why


def _read_runner(data: dict) -> str:
    """Return the spec's declared runner, defaulting to ``pytest``.

    Unlike ``oracle``, defaulting here cannot manufacture a false guarantee:
    a wrong runner makes every row ``unscored`` — a loud refusal — never a
    false kill. That asymmetry is exactly why ``oracle`` is required per
    mutant while ``runner`` is defaulted for the whole spec.
    """
    name = data.get("runner", "pytest")
    if name not in RUNNERS:
        raise SpecError(f"unknown runner {name!r}; expected one of {sorted(RUNNERS)}")
    return name


def _require_key(raw: dict, key: str, label: str) -> object:
    """Return ``raw[key]``, refusing with a ``SpecError`` naming a missing key."""
    if key not in raw:
        raise SpecError(f"mutant {label!r} is missing required key {key!r}")
    return raw[key]


def _build_mutation(raw: dict, base: Path) -> Mutation:
    label = _require_key(raw, "label", "<unlabelled>")
    expect, why = _read_expectation(raw, label)
    return Mutation(
        label=label,
        path=(base / _require_key(raw, "file", label)).resolve(),
        find=_require_key(raw, "find", label),
        replace=_require_key(raw, "replace", label),
        oracle=_read_oracle(raw, label),
        expect=expect,
        why=why,
    )


def load_spec(path: Path) -> Spec:
    """Load a JSON spec. Mutation paths resolve relative to the spec file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    base = path.parent
    return Spec(
        test_command=data["test_command"],
        collect_command=data.get("collect_command"),
        runner=_read_runner(data),
        mutants=[_build_mutation(m, base) for m in data["mutants"]],
    )


def render(report: Report, *, never_killed_unknown: str = "no collect_command in spec") -> str:
    lines = ["mutant                          status       oracle       killed by"]
    for m in report.mutants:
        who = ", ".join(m.killed_by) if m.killed_by else (m.detail or "-")
        oracle = m.oracle or "undeclared"
        lines.append(f"{m.label[:30]:<31} {m.status:<12} {oracle:<12} {who}")

    kills = [m for m in report.mutants if m.status == "killed"]
    if kills:
        real = sum(1 for m in kills if m.oracle == "real")
        doubles = sum(1 for m in kills if m.oracle == "double")
        undeclared = len(kills) - real - doubles
        tally = (
            f"{len(kills)} killed — {real} against the real dependency, "
            f"{doubles} against doubles"
        )
        if undeclared:
            tally += f", {undeclared} undeclared"
        lines.append("")
        lines.append(tally)
        if undeclared:
            lines.append(
                "  (Undeclared is not 'real'. Nobody said what executed those "
                "assertions,\n  so nothing here bounds behaviour.)"
            )

    if report.unapplied():
        lines.append("")
        lines.append("SPEC ERROR — these mutants could not be applied; not a test weakness:")
        lines += [f"  {m.label}: {m.detail}" for m in report.unapplied()]

    if report.unscored():
        lines.append("")
        lines.append(
            "UNSCORED — these runs named no failing test, so they measured "
            "nothing.\nCheck the configured runner first — a mismatched "
            "output shape reads exactly\nlike a broken mutant or test "
            "command, but no amount of fixing either one\ncan help. Only "
            "once that's ruled out, fix the mutant or the test command\n"
            "and re-run; do NOT read these as kills."
        )
        lines += [f"  {m.label}: {m.detail}" for m in report.unscored()]

    if report.double_only_kills():
        lines.append("")
        lines.append(
            "KILLED AGAINST A DOUBLE ONLY — these prove the argument was "
            "passed, never\nthat the behaviour works. A recording double is "
            "built from the shape the code\nunder test emits, so mutating that "
            "code is killed by construction: the kill\nwas guaranteed before "
            "the suite ran. Write the claim at that scope, or add a\nrow whose "
            "oracle is the real dependency:"
        )
        lines += [f"  {m.label}" for m in report.double_only_kills()]

    if report.controls_held():
        lines.append("")
        lines.append(
            "CONTROLS HELD — declared inert by construction, and stayed "
            "green. The\nauthor's argument for each, verbatim:"
        )
        lines += [f"  {m.label}: {m.why}" for m in report.controls_held()]

    if report.controls_broken():
        lines.append("")
        lines.append(
            "CONTROL BROKEN — declared inert, but a test caught it anyway. "
            "Either the\ninertness argument is wrong — read this row as a "
            "real mutant — or a test is\nasserting incidental form rather "
            "than behaviour. A human has to decide which:"
        )
        lines += [
            f"  {m.label}: {', '.join(m.killed_by)}" for m in report.controls_broken()
        ]

    if report.controls_held() and not kills:
        lines.append("")
        lines.append(
            "NOTE — a control held but nothing was killed: this run proved "
            "the rig executes,\nnot that anything here has teeth."
        )

    if report.survivors():
        lines.append("")
        lines.append("SURVIVORS — no test caught these; each names an untested property:")
        lines += [f"  {m.label}" for m in report.survivors()]
        lines.append(
            "  (Before hunting for a missing test, confirm each mutant actually "
            "changes\n  behaviour — a semantic no-op survives everything.)"
        )

    lines.append("")
    if report.never_killed is None:
        lines.append(f"never-killed tests: not computed ({never_killed_unknown})")
    elif report.never_killed:
        lines.append(
            "CAUGHT NO MUTANT IN THIS RUN — not necessarily dead weight. A "
            "happy-path\ntest legitimately kills no defensive mutant. Read this "
            "as: either the\nspec lacks a mutant for what they cover, or they "
            "duplicate another test."
        )
        lines += [f"  {t}" for t in report.never_killed]
    else:
        lines.append("every collected test caught at least one mutant")
    return "\n".join(lines)


def _exit_code(report: Report) -> int:
    """Non-zero when the suite lacks teeth, a row produced no verdict, or a
    control caught something it declared inert.

    A broken control gets the same treatment as a survivor or an unscored
    row: it is "a human has to look at this," not a pass. A held control is
    not in this list — green is the correct, expected outcome for one.
    """
    return (
        1
        if report.survivors()
        or report.unapplied()
        or report.unscored()
        or report.controls_broken()
        else 0
    )


def _committed_spec(spec_path: Path, rev: str) -> dict | None:
    """Return the spec as committed at *rev*, or None if it was not there.

    Refuses (``SpecError``) rather than guessing: an unresolvable *rev* must
    not read as "the spec is new here" and quietly run every row, and a spec
    that was not a readable teeth spec at *rev* has no rows to compare with.
    """
    resolved = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
        cwd=spec_path.parent,
        capture_output=True,
    )
    if resolved.returncode != 0:
        # Checked apart from the path lookup below: both fail the same way,
        # and a typo read as "spec is new here" would quietly run every row.
        raise SpecError(
            f"--changed-since {rev!r} is not a commit in a git repository "
            f"holding {spec_path}"
        )
    committed = f"{rev}:./{spec_path.name}"
    present = subprocess.run(
        ["git", "cat-file", "-e", committed],
        cwd=spec_path.parent,
        capture_output=True,
    )
    if present.returncode != 0:
        return None
    before = subprocess.run(
        ["git", "show", committed],
        cwd=spec_path.parent,
        capture_output=True,
        check=True,
    ).stdout
    try:
        doc = json.loads(before.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SpecError(f"{spec_path.name} at {rev!r} is not JSON: {exc}") from None
    rows = doc.get("mutants") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise SpecError(
            f"{spec_path.name} at {rev!r} has no list of mutant objects to "
            "compare with"
        )
    return doc


def select_changed_rows(spec_path: Path, spec: Spec, rev: str) -> Spec:
    """Return *spec* cut to rows added or edited since *rev*, plus controls.

    A row is unchanged only when the same JSON object appears in the spec as
    committed at *rev*; any edit to it — a re-anchor, a new replace, a
    relabel — selects it. Controls always run, since a partial run with no
    control cannot show the rig still discriminates.
    """
    # Through a symlink, git would show the link's text, not the spec.
    spec_path = spec_path.resolve()
    before = _committed_spec(spec_path, rev)
    current = json.loads(spec_path.read_text(encoding="utf-8"))
    raw_rows = current["mutants"]

    def settings(doc: dict) -> dict:
        return {key: value for key, value in doc.items() if key != "mutants"}

    # First written after REV, every row is new. A changed test command,
    # collect command or runner can flip any row's verdict, so every row
    # counts as changed then too.
    old_rows = (
        []
        if before is None or settings(before) != settings(current)
        else before["mutants"]
    )
    # Each committed row vouches for one current row, so a verbatim copy
    # added since REV is still new.
    unmatched = list(old_rows)
    keep = []
    for raw, mutant in zip(raw_rows, spec.mutants):
        if raw in unmatched:
            unmatched.remove(raw)
            if mutant.expect != "survived":
                continue
        keep.append(mutant)
    return dataclasses.replace(spec, mutants=keep)


class LedgerRefused(Exception):
    """Raised when a ledger cannot be keyed: not in a git worktree, or a path outside it."""


class LedgerLocked(Exception):
    """Raised when another live run holds this ledger's lock."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"another teeth_check run holds ledger {path}")
        self.path = path


class TreeChanged(Exception):
    """Raised when the working tree moved while a row ran; the row is not recorded."""


class _LedgerLock(_TargetLock):
    """The OS lock on one ledger, ``<ledger path>.lock``; same flock as a target's."""

    def __init__(self, ledger: Path) -> None:
        super().__init__(ledger)
        self.lockfile = Path(f"{ledger}.lock")

    def acquire(self) -> None:
        try:
            super().acquire()
        except TargetLocked:
            raise LedgerLocked(self.path) from None


@dataclass(frozen=True)
class _Fingerprint:
    """Where a spec sits in its git worktree, and what its ledger is keyed on."""

    top: Path
    spec_rel: str
    cwd_rel: str
    settings: str


def _git_env(index: Path | None = None) -> dict[str, str]:
    """The environment for a git call: the real index, or the one named."""
    env = {k: v for k, v in os.environ.items() if k != "GIT_INDEX_FILE"}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return env


def _git_text(args: list[str], cwd: Path, *, index: Path | None = None) -> str:
    try:
        proc = subprocess.run(
            ["git", "--literal-pathspecs", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            env=_git_env(index),
        )
    except OSError as exc:
        raise LedgerRefused(f"cannot run git: {exc}") from None
    if proc.returncode != 0:
        raise LedgerRefused(f"git {args[0]} failed: {proc.stderr.strip()}")
    return proc.stdout


def _locate_spec(spec_path: Path, spec: Spec) -> _Fingerprint:
    """Place *spec* in its git worktree and hash the settings its verdicts depend on.

    Refuses when the spec is not in a worktree, when any mutation target lies
    outside it, or when the working directory does: the tree fingerprint could
    not vouch for a file it does not cover.
    """
    spec_file = spec_path.resolve()
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=spec_file.parent,
            capture_output=True,
            text=True,
            env=_git_env(),
        )
    except OSError as exc:
        raise LedgerRefused(f"cannot run git: {exc}") from None
    if proc.returncode != 0 or not proc.stdout.strip():
        raise LedgerRefused(f"{spec_file} is not in a git worktree")
    top = Path(proc.stdout.strip()).resolve()
    cwd = Path.cwd().resolve()
    if not spec_file.is_relative_to(top):
        raise LedgerRefused(f"{spec_file} is outside the worktree {top}")
    if not cwd.is_relative_to(top):
        raise LedgerRefused(
            f"the working directory {cwd} is outside the worktree {top}"
        )
    for mutant in spec.mutants:
        if not mutant.path.resolve().is_relative_to(top):
            raise LedgerRefused(
                f"mutation target {mutant.path} is outside the worktree {top}"
            )
    spec_rel = spec_file.relative_to(top).as_posix()
    cwd_rel = cwd.relative_to(top).as_posix()
    settings = hashlib.sha256(
        json.dumps(
            {
                "schema": 1,
                "test_command": spec.test_command,
                "collect_command": spec.collect_command,
                "runner": spec.runner,
                "cwd": cwd_rel,
                "spec": spec_rel,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return _Fingerprint(top, spec_rel, cwd_rel, settings)


def _tree_fingerprint(where: _Fingerprint) -> str:
    """The git tree of tracked plus untracked, non-ignored files, minus the spec.

    Built in a throwaway copy of the worktree's index, so the real one is never
    written. The spec is left out so that editing one row does not void the
    verdicts of the others.
    """
    index_path = Path(
        _git_text(["rev-parse", "--git-path", "index"], where.top).strip()
    )
    if not index_path.is_absolute():
        index_path = where.top / index_path
    scratch = Path(tempfile.mkdtemp(prefix="teeth-index-"))
    try:
        temp_index = scratch / "index"
        if index_path.exists():
            shutil.copyfile(index_path, temp_index)
        _git_text(["add", "-A", "--", "."], where.top, index=temp_index)
        _git_text(
            ["rm", "--cached", "-q", "--ignore-unmatch", "--", where.spec_rel],
            where.top,
            index=temp_index,
        )
        return _git_text(["write-tree"], where.top, index=temp_index).strip()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _ledger_path(tree: str, where: _Fingerprint) -> Path:
    return _state_dir() / "ledgers" / f"{tree}-{where.settings[:16]}.jsonl"


def _row_keys(spec_path: Path) -> list[str]:
    """One key per spec row: the hash of its JSON, plus how many identical rows precede it."""
    rows = json.loads(spec_path.read_text(encoding="utf-8"))["mutants"]
    seen: dict[str, int] = {}
    keys = []
    for row in rows:
        digest = hashlib.sha256(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        keys.append(f"{digest}:{seen.get(digest, 0)}")
        seen[digest] = seen.get(digest, 0) + 1
    return keys


@dataclass
class _Ledger:
    """What a ledger file holds that applies to the current spec."""

    has_collect: bool = False
    collected: list[str] | None = None
    rows: dict[str, dict] = field(default_factory=dict)


def _read_ledger(path: Path, keys: list[str]) -> _Ledger:
    """Read *path*, ignoring unknown kinds, rows not in *keys* and unreadable lines.

    A line cut short by a crash mid-write does not parse; it is skipped rather
    than refused, and the row it would have recorded simply runs again.
    """
    ledger = _Ledger()
    wanted = set(keys)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ledger
    except OSError as exc:  # e.g. the state dir, or ledgers/, is not a directory
        raise StateDirUnusable(_state_dir(), exc) from exc
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("kind") == "collect" and not ledger.has_collect:
            ledger.has_collect = True
            collected = entry.get("collected")
            ledger.collected = collected if isinstance(collected, list) else None
        elif (
            entry.get("kind") == "row"
            and entry.get("key") in wanted
            and isinstance(entry.get("result"), dict)
        ):
            ledger.rows.setdefault(entry["key"], entry)
    return ledger


def _append_ledger(path: Path, entry: dict) -> None:
    """Append one ledger line; an unusable state dir is a refusal, not a crash."""
    try:
        _write_ledger_line(path, entry)
    except OSError as exc:
        raise StateDirUnusable(_state_dir(), exc) from exc


def _write_ledger_line(path: Path, entry: dict) -> None:
    """Append one JSON line, flushed and fsynced before this returns."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, sort_keys=True) + "\n"
    try:
        with path.open("rb") as existing:
            existing.seek(-1, os.SEEK_END)
            partial = existing.read(1) != b"\n"
    except OSError:  # absent or empty
        partial = False
    with path.open("ab") as handle:
        if partial:
            handle.write(b"\n")  # a crash left a partial line: do not extend it
        handle.write(line.encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())


def _tree_changed_message(
    where: _Fingerprint, old: str, new: str, recorded: int
) -> str:
    try:
        names = _git_text(["diff-tree", "-r", "--name-only", old, new], where.top)
    except LedgerRefused:
        names = ""
    paths = [name for name in names.splitlines() if name]
    changed = ", ".join(paths[:10]) if paths else "unknown"
    return (
        f"refusing to continue: the tree changed during the run (was {old[:12]}, "
        f"now {new[:12]}; changed: {changed}); {recorded} rows stay recorded "
        f"under {old[:12]}, and this row was not recorded"
    )


def _ledger_report(
    spec: Spec,
    keys: list[str],
    ledger: _Ledger,
    tree: str,
    path: Path,
    *,
    as_json: bool,
) -> int:
    """Print the ledger's state; exit 3 while any row is missing, else the tally's code."""
    runner_spec = RUNNERS[spec.runner]
    total = len(keys)
    recorded = [ledger.rows[k] for k in keys if k in ledger.rows]
    results = [MutantResult(**row["result"]) for row in recorded]
    complete = len(recorded) == total
    report = Report(
        mutants=results,
        never_killed=_never_killed(ledger.collected, results, runner_spec)
        if complete
        else None,
    )
    if as_json:
        print(
            json.dumps(
                {
                    "mutants": [vars(m) for m in results],
                    "never_killed": report.never_killed,
                    "ledger": {
                        "tree": tree,
                        "recorded": len(recorded),
                        "of": total,
                        "path": str(path),
                    },
                },
                indent=2,
            )
        )
    elif complete:
        print(f"LEDGER: {total} of {total} rows for tree {tree[:12]} ({path})\n")
        print(render(report))
    else:
        print(
            f"INCOMPLETE: {len(recorded)} of {total} rows recorded for tree "
            f"{tree[:12]} — re-run the same command; not the tally\n"
        )
        print(render(report, never_killed_unknown="incomplete ledger"))
    return _exit_code(report) if complete else 3


def _run_budgeted(
    spec: Spec,
    keys: list[str],
    where: _Fingerprint,
    tree: str,
    path: Path,
    locks: dict[Path, _TargetLock],
    run: Runner,
    *,
    budget: float,
    started: float,
) -> _Ledger:
    """Run pending rows into the ledger until the next would overrun *budget*.

    The caller holds every target's lock and the ledger's, and computed *tree*
    after taking them. Always runs one row if any is pending, so a budget
    smaller than a row still makes progress.
    """
    runner_spec = RUNNERS[spec.runner]
    ledger = _read_ledger(path, keys)
    pending = [i for i, key in enumerate(keys) if key not in ledger.rows]
    if not pending:
        return ledger
    if not ledger.has_collect:
        ledger.collected = _collect_tests(spec, run, runner_spec)
        ledger.has_collect = True
        _append_ledger(path, {"kind": "collect", "collected": ledger.collected})
    # The environment (a .venv) is not in the fingerprint, so check it every time.
    baseline_started = time.monotonic()
    _check_baseline(spec, run, runner_spec)
    estimate = max(
        [time.monotonic() - baseline_started]
        + [row["seconds"] for row in ledger.rows.values()]
    )
    for ran, index in enumerate(pending):
        if ran and (time.monotonic() - started) + estimate > budget:
            break
        row_started = time.monotonic()
        result = _score_one(spec, spec.mutants[index], run, runner_spec, locks)
        seconds = time.monotonic() - row_started
        now = _tree_fingerprint(where)
        if now != tree:
            raise TreeChanged(
                _tree_changed_message(where, tree, now, len(ledger.rows))
            )
        entry = {
            "kind": "row",
            "key": keys[index],
            "label": spec.mutants[index].label,
            "result": vars(result),
            "seconds": seconds,
        }
        _append_ledger(path, entry)
        ledger.rows[keys[index]] = entry
        estimate = max(estimate, seconds)
    return ledger


def _recover_targets(spec: Spec) -> list[tuple[Path, str, str]]:
    """Lock, repair and release each distinct target; one outcome per target.

    Each outcome is ``(path, status, detail)``: ``clean``, ``recovered`` (detail
    is the killed run's pid), or ``refused`` (detail is the refusal text).
    """
    outcomes: list[tuple[Path, str, str]] = []
    for path in _target_paths(spec):
        try:
            with _held_targets([path]) as (_, recovered):
                if recovered:
                    pid = recovered[0][1]
                    outcomes.append((path, "recovered", str(pid or "unknown")))
                else:
                    outcomes.append((path, "clean", ""))
        except (TargetLocked, RecoveryRefused, StateDirUnusable) as exc:
            outcomes.append((path, "refused", f"refusing to run: {exc}"))
    return outcomes


def _budgeted_main(
    spec_path: Path, spec: Spec, budget: float, started: float, *, as_json: bool
) -> int:
    """``--budget``: lock, fingerprint, run what is pending, report the ledger."""
    where = _locate_spec(spec_path, spec)
    keys = _row_keys(spec_path)
    run = _default_runner
    with _held_targets(_target_paths(spec)) as (locks, recovered):
        for path, dead_pid in recovered:
            print(_recovered_line(path, dead_pid), file=sys.stderr)
        # After the locks: recovering a killed run can rewrite a target.
        tree = _tree_fingerprint(where)
        ledger_path = _ledger_path(tree, where)
        ledger_lock = _LedgerLock(ledger_path)
        ledger_lock.acquire()
        try:
            ledger = _run_budgeted(
                spec,
                keys,
                where,
                tree,
                ledger_path,
                locks,
                run,
                budget=budget,
                started=started,
            )
        finally:
            ledger_lock.release()
    return _ledger_report(spec, keys, ledger, tree, ledger_path, as_json=as_json)


def _raise_interrupted(signum: int, frame: object) -> None:
    raise Interrupted(signum)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI; SIGTERM and SIGHUP restore the mutants, then exit 128+n.

    The handlers live here, not in ``run_teeth_check``, so a library caller
    keeps its own; they are put back when this returns.
    """
    caught = [signal.SIGTERM]
    if hasattr(signal, "SIGHUP"):
        caught.append(signal.SIGHUP)
    previous = {}
    try:
        for signum in caught:
            previous[signum] = signal.signal(signum, _raise_interrupted)
    except ValueError:  # not the main thread: no handlers can be installed
        pass
    try:
        return _main(argv)
    except Interrupted as exc:
        name = signal.Signals(exc.signum).name
        print(f"interrupted by {name}; mutated files were restored", file=sys.stderr)
        return 128 + exc.signum
    except KeyboardInterrupt:
        print("interrupted by SIGINT; mutated files were restored", file=sys.stderr)
        return 130
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _positive_seconds(text: str) -> float:
    """Parse ``--budget``: a number of seconds greater than 0."""
    try:
        seconds = float(text)
    except ValueError:
        seconds = float("nan")
    if not seconds > 0:  # also false for NaN
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a number of seconds greater than 0"
        )
    return seconds


# ---------------------------------------------------------------------------
# --all-anchors: every committed spec's anchors, nothing run, nothing written
# ---------------------------------------------------------------------------

_SPEC_NAMES = ("*.teeth.json", "teeth-spec-*.json")
_SPEC_KEYS = ("test_command", "mutants")


class _AllAnchorsRefused(Exception):
    """The all-specs check cannot run at all (not a repository, bad base)."""


def _git_out(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True)
    except OSError as exc:
        raise _AllAnchorsRefused(f"could not run git: {exc}") from None


def _classify_json(root: Path, rel: str) -> tuple[bool, str | None]:
    """Return (is a spec, why a teeth-named candidate is not one).

    A conventional name is always a spec. Any other file is one when it holds
    both spec keys. A path that says "teeth" is held to more: if it cannot be
    read, or holds only one key, it counts as a spec so that loading it fails
    by name, and if it holds neither key the caller reports the skip.
    """
    if any(fnmatch.fnmatchcase(rel.rsplit("/", 1)[-1], n) for n in _SPEC_NAMES):
        return True, None
    candidate = "teeth" in rel.lower()
    try:
        raw = (root / rel).read_bytes()
        if not candidate and b'"mutants"' not in raw:
            return False, None  # cannot be a spec: skip the parse
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return candidate, None
    found = [k for k in _SPEC_KEYS if isinstance(data, dict) and k in data]
    if len(found) == len(_SPEC_KEYS) or (candidate and found):
        return True, None
    return False, "no test_command or mutants key" if candidate else None


def _discover_specs(root: Path) -> tuple[list[str], list[tuple[str, str]]]:
    """Return tracked specs and the (path, reason) of each skipped candidate.

    Paths are root-relative and come from the git index. Names alone missed
    every spec a repository named its own way, so content decides.
    """
    if not root.is_dir():
        raise _AllAnchorsRefused(f"{root} is not a directory")
    done = _git_out(["ls-files", "-z", "--", ":(glob)**/*.json"], root)
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip()
        raise _AllAnchorsRefused(
            f"git ls-files failed in {root}: {reason or done.returncode}"
        )
    names = done.stdout.decode("utf-8", "replace").split("\0")
    specs: list[str] = []
    skipped: list[tuple[str, str]] = []
    for rel in sorted(n for n in names if n):
        is_spec, reason = _classify_json(root, rel)
        if is_spec:
            specs.append(rel)
        elif reason is not None:
            skipped.append((rel, reason))
    return specs, skipped


def _parse_spec_text(text: str, base: Path) -> Spec:
    """Parse spec JSON from untrusted text; every defect is a ``SpecError``.

    ``load_spec`` lets malformed JSON and missing keys escape as tracebacks,
    which the single-spec modes keep; an all-specs run must name the spec
    instead of dying on it.
    """
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SpecError(f"not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise SpecError("top level is not a JSON object")
    for key in ("test_command", "mutants"):
        if key not in data:
            raise SpecError(f"missing required key {key!r}")
    rows = data["mutants"]
    if not isinstance(rows, list):
        raise SpecError("'mutants' is not a list")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise SpecError(f"mutant #{index} is not an object")
        for key in ("label", "file", "find", "replace"):
            if key in row and not isinstance(row[key], str):
                raise SpecError(f"mutant #{index} key {key!r} is not a string")
    try:
        return Spec(
            test_command=data["test_command"],
            collect_command=data.get("collect_command"),
            runner=_read_runner(data),
            mutants=[_build_mutation(m, base) for m in rows],
        )
    except SpecError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as exc:
        raise SpecError(f"malformed spec ({type(exc).__name__}: {exc})") from None


def _load_current(root: Path, rel: str) -> Spec:
    path = root / rel
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SpecError(f"cannot read spec: {exc}") from None
    return _parse_spec_text(text, path.parent)


def _git_blob(root: Path, rev: str, rel: str) -> bytes | None:
    """Return *rel* as committed at *rev*, or None when absent there."""
    done = _git_out(["show", f"{rev}:./{rel}"], root)
    return done.stdout if done.returncode == 0 else None


def _git_top(root: Path) -> Path:
    """Return the repository's top level, resolved."""
    done = _git_out(["rev-parse", "--show-toplevel"], root)
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip()
        raise _AllAnchorsRefused(f"not a git repository: {reason or done.returncode}")
    return Path(done.stdout.decode("utf-8", "replace").strip()).resolve()


def _inside(top: Path, path: Path) -> bool:
    """True when *path* lies inside the repository at *top*."""
    try:
        path.resolve().relative_to(top)
    except ValueError:
        return False
    return True


def _base_state(
    root: Path, top: Path, rev: str, rel: str
) -> tuple[str | None, "collections.Counter[tuple[str, str]]"]:
    """Return (load error on *rev* or None, failing (label, find) counts there).

    Read from git objects only, relative to the repository top level *top* so a
    target above *root* is read too. A target outside the repository has no
    base state and is left out. A spec absent on *rev* has no failures and no
    load error.
    """
    blob = _git_blob(root, rev, rel)
    failing: collections.Counter[tuple[str, str]] = collections.Counter()
    if blob is None:
        return None, failing
    try:
        spec = _parse_spec_text(blob.decode("utf-8"), (root / rel).parent)
    except UnicodeDecodeError:
        return "not UTF-8", failing
    except SpecError as exc:
        return str(exc), failing
    for mutant in spec.mutants:
        if not _inside(top, mutant.path):
            continue  # outside the repository: cannot be read from git objects
        target = mutant.path.resolve().relative_to(top).as_posix()
        raw = _git_blob(top, rev, target)
        try:
            if raw is None:
                raise ValueError("file not found")
            apply_mutation(raw.decode("utf-8"), mutant.find, mutant.replace)
        except ValueError:  # also UnicodeDecodeError
            failing[(mutant.label, mutant.find)] += 1
    return None, failing


def _all_anchors(root: Path, base: str | None, as_json: bool) -> int:
    """Check every tracked spec's anchors; see ``--all-anchors``.

    Text output lists failing specs and skipped candidates only, and ends with
    a summary line. ``--json`` names skipped candidates on stderr.
    """
    top = root
    try:
        specs, skipped = _discover_specs(root)
        if base is not None:
            top = _git_top(root)
            done = _git_out(["rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"], root)
            if done.returncode != 0:
                raise _AllAnchorsRefused(f"--base {base!r} is not a commit")
    except _AllAnchorsRefused as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2
    for rel, reason in skipped:
        print(
            f"skipped (not a teeth spec): {rel}: {reason}",
            file=sys.stderr if as_json else sys.stdout,
        )
    if not specs:
        print("[]" if as_json else "no teeth specs found")
        return 0

    results: list[dict] = []
    new_load = new_rows = old_rows = 0
    for rel in specs:
        entry: dict = {
            "spec": rel,
            "load_error": None,
            "preexisting_load_error": False,
            "rows": [],
        }
        base_error: str | None = None
        base_failing: collections.Counter[tuple[str, str]] = collections.Counter()
        if base is not None:
            base_error, base_failing = _base_state(root, top, base, rel)
        try:
            spec = _load_current(root, rel)
        except SpecError as exc:
            entry["load_error"] = str(exc)
            entry["preexisting_load_error"] = base is not None and base_error is not None
            if not entry["preexisting_load_error"]:
                new_load += 1
            results.append(entry)
            continue
        for mutant, (label, error) in zip(spec.mutants, check_anchors(spec)):
            find = mutant.find
            away = base is not None and not _inside(top, mutant.path)
            if error is not None and away:
                error = f"{error} (target is outside the repository: no base state)"
            old = error is not None and (label, find) in base_failing
            if old and away:
                old = False
            if old:
                base_failing[(label, find)] -= 1
                if base_failing[(label, find)] <= 0:
                    del base_failing[(label, find)]
            if error is not None:
                if old:
                    old_rows += 1
                else:
                    new_rows += 1
            entry["rows"].append({"label": label, "error": error, "preexisting": old})
        results.append(entry)

    if as_json:
        print(json.dumps(results, indent=2))
    else:
        for entry in results:
            if entry["load_error"] is not None:
                mark = " [pre-existing]" if entry["preexisting_load_error"] else ""
                print(f"{entry['spec']}: LOAD FAILED: {entry['load_error']}{mark}")
                continue
            bad = [r for r in entry["rows"] if r["error"] is not None]
            if not bad:
                continue
            print(f"{entry['spec']}: {len(bad)} of {len(entry['rows'])} rows do not resolve")
            for row in bad:
                mark = " [pre-existing]" if row["preexisting"] else ""
                print(f"  {row['label']}: {row['error']}{mark}")
        inherited_loads = sum(1 for e in results if e["preexisting_load_error"])
        print(
            f"summary: {len(results)} spec(s) checked, {new_rows} new row "
            f"failure(s), {new_load} new load failure(s), "
            f"{old_rows + inherited_loads} pre-existing failure(s), "
            f"{len(skipped)} candidate(s) skipped"
        )
    if new_load:
        return 2
    return 1 if new_rows else 0


def _main(argv: list[str] | None) -> int:
    started = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "spec",
        type=Path,
        nargs="?",
        help="JSON spec file (with --all-anchors: the repository root, default .)",
    )
    parser.add_argument(
        "--base",
        metavar="REV",
        help=(
            "with --all-anchors: report failures that REV also has as "
            "pre-existing and exit on new ones only"
        ),
    )
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON instead"
    )
    # Anchors are checked for every row regardless, so a revision given
    # alongside would be read by nothing.
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check-anchors",
        action="store_true",
        help=(
            "verify every mutant's anchor resolves against its file and "
            "exit — no baseline, no test command, no writes"
        ),
    )
    mode.add_argument(
        "--all-anchors",
        action="store_true",
        help=(
            "resolve every row's anchor in every tracked teeth spec "
            "under the root (*.teeth.json, teeth-spec-*.json, and any other "
            ".json holding test_command and mutants); names each teeth-named "
            ".json it skips; runs no test command and writes nothing. "
            "Exit 0 all resolve, 1 a row fails, 2 a spec fails to load"
        ),
    )
    mode.add_argument(
        "--changed-since",
        metavar="REV",
        help=(
            "run only rows added or edited since git revision REV, plus "
            "controls — a fix round's inner loop, never the recorded tally"
        ),
    )
    mode.add_argument(
        "--recover",
        action="store_true",
        help=(
            "undo any mutant a killed run left in the spec's targets, then "
            "exit — no baseline, no test command"
        ),
    )
    mode.add_argument(
        "--budget",
        type=_positive_seconds,
        metavar="SECONDS",
        help=(
            "run pending rows into a ledger until the next would overrun "
            "SECONDS, then exit 3 (re-run the same command); at least one row "
            "runs each time, and the tally prints once every row is recorded"
        ),
    )
    mode.add_argument(
        "--report",
        action="store_true",
        help=(
            "print the ledger for the current tree and exit (3 while rows "
            "are missing) — no lock, no baseline, no test command"
        ),
    )
    args = parser.parse_args(argv)

    if args.base is not None and not args.all_anchors:
        print("refusing to run: --base needs --all-anchors", file=sys.stderr)
        return 2
    if args.all_anchors:
        return _all_anchors(args.spec or Path("."), args.base, args.json)
    if args.spec is None:
        parser.error("the following arguments are required: spec")

    try:
        spec = load_spec(args.spec)
    except SpecError as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2

    if args.check_anchors:
        outcomes = check_anchors(spec)
        if args.json:
            print(
                json.dumps(
                    [{"label": label, "error": error} for label, error in outcomes],
                    indent=2,
                )
            )
        else:
            for label, error in outcomes:
                print(f"{label}: {'ok' if error is None else error}")
        return 0 if all(error is None for _, error in outcomes) else 1

    if args.recover:
        outcomes = _recover_targets(spec)
        for path, status, detail in outcomes:
            print(detail if status == "refused" else f"{path}: {status}")
        return 2 if any(status == "refused" for _, status, _ in outcomes) else 0

    if args.report:
        try:
            where = _locate_spec(args.spec, spec)
            tree = _tree_fingerprint(where)
            path = _ledger_path(tree, where)
            keys = _row_keys(args.spec)
            ledger = _read_ledger(path, keys)
        except (LedgerRefused, StateDirUnusable) as exc:
            print(f"refusing to run: {exc}", file=sys.stderr)
            return 2
        return _ledger_report(spec, keys, ledger, tree, path, as_json=args.json)

    # A mutant a killed run left on disk has already broken its own anchor, so
    # it must be undone before the anchor preflight can mistake it for drift.
    outcomes = _recover_targets(spec)
    for path, status, detail in outcomes:
        if status == "recovered":
            pid = int(detail) if detail.isdigit() else None
            print(_recovered_line(path, pid), file=sys.stderr)
    refused = [detail for _, status, detail in outcomes if status == "refused"]
    if refused:
        for detail in refused:
            print(detail, file=sys.stderr)
        return 2

    # A stale row costs nothing to find here and a whole run to find in the
    # loop, which reaches it only after the baseline and every row before it
    # — and a run holding any unapplied row can never be the recorded tally.
    # The loop still scores `not-applied` itself, for a file that changes
    # after this check.
    stale = [(label, error) for label, error in check_anchors(spec) if error]
    if stale:
        print(
            f"refusing to run: {len(stale)} anchor(s) no longer resolve; "
            "nothing ran. Re-anchor these rows, then re-run:",
            file=sys.stderr,
        )
        for label, error in stale:
            print(f"  {label}: {error}", file=sys.stderr)
        return 2

    if args.budget is not None:
        try:
            return _budgeted_main(
                args.spec, spec, args.budget, started, as_json=args.json
            )
        except (
            BaselineNotGreen,
            TargetLocked,
            RecoveryRefused,
            ConcurrentEdit,
            LedgerLocked,
            LedgerRefused,
            StateDirUnusable,
        ) as exc:
            print(f"refusing to run: {exc}", file=sys.stderr)
            return 2
        except TreeChanged as exc:
            print(exc, file=sys.stderr)
            return 2

    total = len(spec.mutants)
    if args.changed_since is not None:
        try:
            spec = select_changed_rows(args.spec, spec, args.changed_since)
        except SpecError as exc:
            print(f"refusing to run: {exc}", file=sys.stderr)
            return 2
        if all(m.expect == "survived" for m in spec.mutants):
            print(
                f"refusing to run: no rows added or edited since "
                f"{args.changed_since}; controls alone verify nothing",
                file=sys.stderr,
            )
            return 2
    # Only a run of every row is a count a pull request may carry; a partial
    # one says so on its first line, where a paste would begin.
    partial = (
        {"ran": len(spec.mutants), "of": total, "changed_since": args.changed_since}
        if len(spec.mutants) < total
        else None
    )
    if partial is not None:
        # A test that kills only a skipped row would read as killing nothing.
        spec = dataclasses.replace(spec, collect_command=None)

    try:
        report = run_teeth_check(spec)
    except (
        BaselineNotGreen,
        TargetLocked,
        RecoveryRefused,
        ConcurrentEdit,
        StateDirUnusable,
    ) as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2

    if args.json:
        payload: dict = {
            "mutants": [vars(m) for m in report.mutants],
            "never_killed": report.never_killed,
        }
        if partial is not None:
            payload["partial"] = partial
        print(json.dumps(payload, indent=2))
    else:
        if partial is not None:
            print(
                f"PARTIAL: {partial['ran']} of {partial['of']} rows (changed since "
                f"{partial['changed_since']}, plus controls) — not the tally; "
                "run the full spec before recording a count\n"
            )
            print(render(report, never_killed_unknown="partial run"))
        else:
            print(render(report))

    return _exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
