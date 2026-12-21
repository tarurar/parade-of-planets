"""Observing one celestial body in a chosen cycle under orbital model 02.

The in-process tests exercise ``parade.catalog:validate_celestial_body``,
``parade.observatory:observe_phase`` and ``parade.session:run_observe``.
The pseudo-terminal tests drive both the installed ``parade observe`` command
and ``python -m parade observe`` on a real POSIX pseudo-terminal.
"""

from __future__ import annotations

import ast
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from argon2.exceptions import HashingError

import parade
from parade import model02, observatory
from parade.catalog import CONSTELLATION_CATALOG, validate_celestial_body
from parade.errors import (
    InsufficientMemoryError,
    InvalidConstellationError,
    InvalidCycleError,
    InvalidEpochError,
    InvalidOrbitalModelError,
    ParadeError,
    UnsupportedUnicodeError,
)
from parade.model02 import available_phases, days_in_cycle, derive_epoch_key
from parade.observatory import interpret_phase, observe_phase
from parade.session import run_observe
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026, CAFE_UNDER_STARS_DECOMPOSED

if sys.platform != "win32":
    from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
OBSERVATION_CANCELLED = "Observation cancelled.\n"
CYCLE_CORRECTION = "Cycle must be a month from 1 through 12.\n"
BODY_CORRECTION = "Enter one celestial body: a lowercase letter from a to z, or a space for a void.\n"

# Fictional entries an observer might mistype, distinctive enough to find in any output.
CYCLE_SENTINEL = "sentinel-cycle-99"
BODY_SENTINEL = "sentinel-body-99"
INVALID_BODIES = ["", "?", "-", "A", "1", "ab", "  ", "é", BODY_SENTINEL]
INVALID_CYCLE_STRINGS = ["0", "13", "-1", "abc", "", CYCLE_SENTINEL]

# Epoch 2026 reference observations for `café under stars`: ("cat" -> 24,9,9; void -> 1; u -> 31).
REFERENCE_2026 = [("c", 1, 24), (" ", 1, 1), ("u", 1, 31), ("a", 2, 9), ("t", 3, 9)]

# Cycles covering all four month lengths (28, 29, 30, 31), including ordinary and leap Februaries.
MONTH_LENGTH_CASES = [
    pytest.param(1900, 2, 28, id="feb-1900-28"),
    pytest.param(2026, 2, 28, id="feb-2026-28"),
    pytest.param(2000, 2, 29, id="feb-2000-29"),
    pytest.param(2028, 2, 29, id="feb-2028-29"),
    pytest.param(2026, 4, 30, id="apr-2026-30"),
    pytest.param(2026, 1, 31, id="jan-2026-31"),
]

PRNG_MODULES = frozenset({"random", "secrets"})
PRNG_ATTRIBUTES = frozenset({"urandom", "SystemRandom"})


def _results(row: str) -> str:
    return f"Observation results\n\n{row}\n{RESULTS_FOOTER}"


@pytest.fixture
def epoch_calculations(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, int]]:
    """Record each epoch calculation and serve the recorded 2026 result when requested."""
    calculations: list[tuple[bytes, int]] = []

    def record(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
        calculations.append((normalized_constant_bytes, epoch))
        if (normalized_constant_bytes, epoch) == (CAFE_UNDER_STARS.encode("utf-8"), 2026):
            return CAFE_UNDER_STARS_2026
        return bytes(32)

    monkeypatch.setattr(observatory, "derive_epoch_key", record)
    return calculations


@pytest.fixture(scope="module")
def derived_epoch_keys() -> dict[int, bytes]:
    """Derive the real 2 GiB epoch key once per epoch used in multi-body sweeps."""
    normalized = CAFE_UNDER_STARS.encode("utf-8")
    return {
        1900: derive_epoch_key(normalized, 1900),
        2000: derive_epoch_key(normalized, 2000),
        2026: CAFE_UNDER_STARS_2026,
        2028: derive_epoch_key(normalized, 2028),
    }


@pytest.fixture
def cached_epoch_keys(monkeypatch: pytest.MonkeyPatch, derived_epoch_keys: dict[int, bytes]) -> None:
    def lookup(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
        assert normalized_constant_bytes == CAFE_UNDER_STARS.encode("utf-8")
        return derived_epoch_keys[epoch]

    monkeypatch.setattr(observatory, "derive_epoch_key", lookup)


class TestInvalidBodyValidation:
    def test_validate_celestial_body_rejects_empty_string(self) -> None:
        with pytest.raises(InvalidConstellationError) as excinfo:
            validate_celestial_body("")

        error = excinfo.value
        assert isinstance(error, ParadeError)
        assert isinstance(error, ValueError)
        assert error.reason == "invalid_body"

    @pytest.mark.parametrize("body", [item for item in INVALID_BODIES if item])
    def test_validate_celestial_body_raises_safe_constellation_error(self, body: str) -> None:
        with pytest.raises(InvalidConstellationError) as excinfo:
            validate_celestial_body(body)

        error = excinfo.value
        assert isinstance(error, ParadeError)
        assert isinstance(error, ValueError)
        assert error.reason == "invalid_body"
        assert body not in str(error)

    def test_observe_phase_rejects_empty_body_before_epoch_calculation(
        self, epoch_calculations: list[tuple[bytes, int]]
    ) -> None:
        with pytest.raises(InvalidConstellationError) as excinfo:
            observe_phase("", 2026, 1, CAFE_UNDER_STARS)

        assert excinfo.value.reason == "invalid_body"
        assert epoch_calculations == []

    @pytest.mark.parametrize("body", [item for item in INVALID_BODIES if item])
    def test_observe_phase_rejects_invalid_body_before_epoch_calculation(
        self, epoch_calculations: list[tuple[bytes, int]], body: str
    ) -> None:
        with pytest.raises(InvalidConstellationError) as excinfo:
            observe_phase(body, 2026, 1, CAFE_UNDER_STARS)

        error = excinfo.value
        assert error.reason == "invalid_body"
        assert body not in str(error)
        assert epoch_calculations == []


class TestObservePhaseReference:
    def test_package_reexports_observe_phase(self) -> None:
        assert parade.observe_phase is observe_phase

    @pytest.mark.parametrize("constant", [CAFE_UNDER_STARS, CAFE_UNDER_STARS_DECOMPOSED])
    @pytest.mark.parametrize("model", ["02", "2", 2])
    @pytest.mark.parametrize(("body", "cycle", "expected"), REFERENCE_2026)
    def test_matches_2026_reference_observations(
        self, constant: str, model: str | int, body: str, cycle: int, expected: int
    ) -> None:
        phase = observe_phase(body, 2026, cycle, constant, orbital_model=model)

        assert phase == expected


class TestObservePhasePreValidation:
    @pytest.mark.parametrize("cycle", [0, 13, -1, 47, True, False, "1", 1.0])
    def test_rejects_invalid_cycle_before_epoch_calculation(
        self, epoch_calculations: list[tuple[bytes, int]], cycle: object
    ) -> None:
        with pytest.raises(InvalidCycleError) as excinfo:
            # Intentional invalid cycle types to verify runtime validation rejects them safely.
            observe_phase("c", 2026, cycle, CAFE_UNDER_STARS)  # type: ignore[arg-type]

        assert "47" not in str(excinfo.value)
        assert epoch_calculations == []

    @pytest.mark.parametrize("epoch", [0, 10000, -1, True])
    def test_rejects_invalid_epoch_before_epoch_calculation(
        self, epoch_calculations: list[tuple[bytes, int]], epoch: int
    ) -> None:
        with pytest.raises(InvalidEpochError):
            observe_phase("c", epoch, 1, CAFE_UNDER_STARS)

        assert epoch_calculations == []

    @pytest.mark.parametrize("model", ["", "1", "01", "03", "002"])
    def test_rejects_unsupported_model_before_epoch_calculation(
        self, epoch_calculations: list[tuple[bytes, int]], model: str
    ) -> None:
        with pytest.raises(InvalidOrbitalModelError):
            observe_phase("c", 2026, 1, CAFE_UNDER_STARS, orbital_model=model)

        assert epoch_calculations == []

    def test_rejects_unassigned_unicode_before_epoch_calculation(
        self, epoch_calculations: list[tuple[bytes, int]]
    ) -> None:
        with pytest.raises(UnsupportedUnicodeError) as excinfo:
            observe_phase("c", 2026, 1, f"{CAFE_UNDER_STARS}\u0378")

        assert "\u0378" not in str(excinfo.value)
        assert CAFE_UNDER_STARS not in str(excinfo.value)
        assert epoch_calculations == []

    def test_reports_insufficient_memory_without_fallback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        memory_costs: list[int] = []

        def fail(**kwargs: object) -> bytes:
            memory_cost = kwargs["memory_cost"]
            assert isinstance(memory_cost, int)
            memory_costs.append(memory_cost)
            raise HashingError("Memory allocation error")

        monkeypatch.setattr(model02, "hash_secret_raw", fail)

        with pytest.raises(InsufficientMemoryError):
            observe_phase("c", 2026, 1, CAFE_UNDER_STARS)

        assert memory_costs == [2_097_152]


class TestBijectionAndRoundTrip:
    @pytest.mark.usefixtures("cached_epoch_keys")
    @pytest.mark.parametrize("cycle", range(1, 13))
    def test_all_27_bodies_map_bijectively_and_round_trip_across_all_12_cycles(self, cycle: int) -> None:
        available = set(available_phases(2026, cycle))

        assigned = {body: observe_phase(body, 2026, cycle, CAFE_UNDER_STARS) for body in CONSTELLATION_CATALOG}

        assert len(assigned) == 27
        assert set(assigned.values()) == available
        for body, phase in assigned.items():
            assert interpret_phase(phase, 2026, cycle, CAFE_UNDER_STARS) == body

    @pytest.mark.usefixtures("cached_epoch_keys")
    @pytest.mark.parametrize(("epoch", "cycle", "expected_days"), MONTH_LENGTH_CASES)
    def test_all_27_bodies_map_bijectively_and_round_trip_for_every_month_length(
        self, epoch: int, cycle: int, expected_days: int
    ) -> None:
        available = set(available_phases(epoch, cycle))

        assigned = {body: observe_phase(body, epoch, cycle, CAFE_UNDER_STARS) for body in CONSTELLATION_CATALOG}

        assert days_in_cycle(epoch, cycle) == expected_days
        assert len(assigned) == 27
        assert set(assigned.values()) == available
        for body, phase in assigned.items():
            assert interpret_phase(phase, epoch, cycle, CAFE_UNDER_STARS) == body

    @pytest.mark.parametrize(("epoch", "cycle", "expected_days"), MONTH_LENGTH_CASES)
    def test_unmocked_observe_phase_round_trips_for_every_month_length(
        self, epoch: int, cycle: int, expected_days: int
    ) -> None:
        phase = observe_phase("c", epoch, cycle, CAFE_UNDER_STARS)

        assert days_in_cycle(epoch, cycle) == expected_days
        assert phase in available_phases(epoch, cycle)
        assert interpret_phase(phase, epoch, cycle, CAFE_UNDER_STARS) == "c"


class TestNoRandomModuleUsage:
    def test_parade_package_imports_no_prng(self) -> None:
        package_dir = Path(parade.__file__).parent
        offenders: list[str] = []

        for path in sorted(package_dir.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in PRNG_MODULES:
                            offenders.append(f"{path}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    module = (node.module or "").split(".")[0]
                    if module in PRNG_MODULES:
                        offenders.append(f"{path}:{node.lineno}: from {node.module} import ...")
                elif isinstance(node, ast.Attribute) and node.attr in PRNG_ATTRIBUTES:
                    offenders.append(f"{path}:{node.lineno}: .{node.attr}")

        assert offenders == []


@dataclass(frozen=True)
class Session:
    screen: str
    output: str


def _observe(
    capsys: pytest.CaptureFixture[str], keys: list[str], *, ending: type[BaseException] | None = None
) -> Session:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            run_observe(terminal)
        else:
            with pytest.raises(ending):
                run_observe(terminal)

    captured = capsys.readouterr()
    return Session(backend.screen, captured.out + captured.err + backend.normal_screen)


class TestRunObserveSession:
    @pytest.mark.parametrize("model", ["02", "2"])
    @pytest.mark.parametrize(("body", "cycle", "expected_phase"), REFERENCE_2026)
    def test_agrees_with_observe_phase_without_showing_body_or_constant(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_calculations: list[tuple[bytes, int]],
        model: str,
        body: str,
        cycle: int,
        expected_phase: int,
    ) -> None:
        keys = [*keystrokes(model, "2026", str(cycle), CAFE_UNDER_STARS, CAFE_UNDER_STARS, body), "ENTER"]

        session = _observe(capsys, keys)

        assert observe_phase(body, 2026, cycle, CAFE_UNDER_STARS, orbital_model=model) == expected_phase
        assert session.screen == (
            f"{EPOCH_REMINDER}Orbital model: {model}\n"
            "Epoch: 2026\n"
            f"Cycle: {cycle}\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Celestial body: \n" + _results(f"Epoch 2026    Cycle {cycle}    Phase {expected_phase}")
        )
        assert session.output == ""
        assert CAFE_UNDER_STARS not in session.screen
        assert epoch_calculations == [(CAFE_UNDER_STARS.encode("utf-8"), 2026)] * 2

    def test_accepts_leading_zero_cycle_and_displays_normalized_number(
        self, capsys: pytest.CaptureFixture[str], epoch_calculations: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", "01", CAFE_UNDER_STARS, CAFE_UNDER_STARS, " "), "ENTER"]

        session = _observe(capsys, keys)

        assert session.screen.endswith(_results("Epoch 2026    Cycle 1    Phase 1"))
        assert session.output == ""
        assert epoch_calculations == [(CAFE_UNDER_STARS.encode("utf-8"), 2026)]

    @pytest.mark.parametrize("entry", INVALID_CYCLE_STRINGS)
    def test_retries_invalid_cycle_before_constant_without_quoting_entry(
        self, capsys: pytest.CaptureFixture[str], epoch_calculations: list[tuple[bytes, int]], entry: str
    ) -> None:
        session = _observe(capsys, keystrokes("02", "2026", entry), ending=EOFError)

        assert session.screen == (
            f"{EPOCH_REMINDER}Orbital model: 02\nEpoch: 2026\nCycle: {entry}\n{CYCLE_CORRECTION}Cycle: "
        )
        assert session.output == ""
        assert epoch_calculations == []

    @pytest.mark.parametrize("entry", INVALID_BODIES)
    def test_retries_invalid_body_hidden_and_before_epoch_calculation(
        self, capsys: pytest.CaptureFixture[str], epoch_calculations: list[tuple[bytes, int]], entry: str
    ) -> None:
        keys = keystrokes("02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, entry)

        session = _observe(capsys, keys, ending=EOFError)

        assert session.screen == (
            f"{EPOCH_REMINDER}Orbital model: 02\n"
            "Epoch: 2026\n"
            "Cycle: 1\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            f"Celestial body: \n{BODY_CORRECTION}Celestial body: "
        )
        assert session.output == ""
        assert epoch_calculations == []

    def test_mismatching_confirmation_restarts_both_entries_before_body_prompt(
        self, capsys: pytest.CaptureFixture[str], epoch_calculations: list[tuple[bytes, int]]
    ) -> None:
        keys = [
            *keystrokes(
                "02",
                "2026",
                "1",
                CAFE_UNDER_STARS,
                "cafe under stars",
                CAFE_UNDER_STARS,
                CAFE_UNDER_STARS_DECOMPOSED,
                "c",
            ),
            "ENTER",
        ]

        session = _observe(capsys, keys)

        assert session.screen == (
            f"{EPOCH_REMINDER}Orbital model: 02\n"
            "Epoch: 2026\n"
            "Cycle: 1\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Gravitational constants do not match. Enter both again.\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Celestial body: \n" + _results("Epoch 2026    Cycle 1    Phase 24")
        )
        assert session.output == ""
        assert epoch_calculations == [(CAFE_UNDER_STARS.encode("utf-8"), 2026)]


@pytest.fixture(params=list(ENTRY_POINTS))
def parade_command(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    home = tmp_path / "observer"
    home.mkdir()
    return home


def _environment(workspace: Path) -> dict[str, str]:
    return {
        **os.environ,
        "HOME": str(workspace),
        "USERPROFILE": str(workspace),
        "TMPDIR": str(workspace),
        "XDG_CACHE_HOME": str(workspace),
        "XDG_CONFIG_HOME": str(workspace),
        "XDG_STATE_HOME": str(workspace),
        "XDG_DATA_HOME": str(workspace),
    }


def _files(workspace: Path) -> list[Path]:
    return [path for path in workspace.rglob("*") if path.is_file()]


def _shows_next(prompt: str, after: int) -> Callable[[VirtualTerminal], bool]:
    return lambda shown: len(shown.alternate_screen) > after and shown.alternate_screen.endswith(prompt)


def _type_entries(session: TerminalSession, entries: list[tuple[str, str]]) -> int:
    shown = -1
    for prompt, entry in entries:
        session.wait_for(_shows_next(prompt, shown))
        shown = len(session.terminal.alternate_screen)
        session.type(f"{entry}\r")
    return shown


@dataclass(frozen=True)
class TerminalObservation:
    status: int
    terminal: VirtualTerminal


def _observe_at_the_terminal(argv: list[str], entries: list[tuple[str, str]], workspace: Path) -> TerminalObservation:
    terminal = VirtualTerminal("supported", normal_screen=SHELL)
    with TerminalSession(argv, terminal, cwd=workspace, env=_environment(workspace)) as session:
        shown = _type_entries(session, entries)
        session.wait_for(_shows_next(RESULTS_FOOTER, shown))
        session.type("\r")
        status = session.wait()
    return TerminalObservation(status, terminal)


def _cancel_at_the_terminal(
    argv: list[str], entries: list[tuple[str, str]], prompt: str, workspace: Path
) -> TerminalObservation:
    terminal = VirtualTerminal("supported", normal_screen=SHELL)
    with TerminalSession(argv, terminal, cwd=workspace, env=_environment(workspace)) as session:
        shown = _type_entries(session, entries)
        session.wait_for(_shows_next(prompt, shown))
        session.type("\x03")
        status = session.wait()
    return TerminalObservation(status, terminal)


@posix_only
class TestAtTheTerminal:
    @pytest.mark.parametrize(
        ("model", "constant", "body", "phase"),
        [
            pytest.param("02", CAFE_UNDER_STARS, "c", 24, id="c-phase-24"),
            pytest.param("2", CAFE_UNDER_STARS_DECOMPOSED, " ", 1, id="void-phase-1"),
        ],
    )
    def test_shows_phase_without_reproducing_body_or_constant(
        self, parade_command: list[str], workspace: Path, model: str, constant: str, body: str, phase: int
    ) -> None:
        entries = [
            ("Orbital model: ", model),
            ("Epoch: ", "2026"),
            ("Cycle: ", "1"),
            ("Gravitational constant: ", constant),
            ("Confirm gravitational constant: ", constant),
            ("Celestial body: ", body),
        ]

        observation = _observe_at_the_terminal([*parade_command, "observe"], entries, workspace)

        assert observation.status == 0
        assert observation.terminal.alternate_screen == (
            f"{EPOCH_REMINDER}Orbital model: {model}\n"
            "Epoch: 2026\n"
            "Cycle: 1\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Celestial body: \n" + _results(f"Epoch 2026    Cycle 1    Phase {phase}")
        )
        assert observation.terminal.erasures == [True]
        requests = observation.terminal.alternate_screen_requests
        assert requests == [ENTER, QUERY, *[QUERY] * (len(requests) - 3), LEAVE]
        assert observation.terminal.normal_screen == SHELL
        assert _files(workspace) == []

    def test_retries_invalid_cycle_safely_before_constant(self, parade_command: list[str], workspace: Path) -> None:
        entries = [("Orbital model: ", "02"), ("Epoch: ", "2026")] + [
            ("Cycle: ", entry) for entry in ("0", "13", "-1", CYCLE_SENTINEL, "1")
        ]

        cancelled = _cancel_at_the_terminal(
            [*parade_command, "observe"], entries, "Gravitational constant: ", workspace
        )

        assert cancelled.status == 130
        assert cancelled.terminal.alternate_screen == (
            f"{EPOCH_REMINDER}Orbital model: 02\nEpoch: 2026\n"
            f"Cycle: 0\n{CYCLE_CORRECTION}"
            f"Cycle: 13\n{CYCLE_CORRECTION}"
            f"Cycle: -1\n{CYCLE_CORRECTION}"
            f"Cycle: {CYCLE_SENTINEL}\n{CYCLE_CORRECTION}"
            "Cycle: 1\nGravitational constant: "
        )
        assert cancelled.terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert _files(workspace) == []

    def test_retries_invalid_body_without_revealing_private_input(
        self, parade_command: list[str], workspace: Path
    ) -> None:
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Cycle: ", "1"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            *[("Celestial body: ", entry) for entry in ("A", "?", "ab", BODY_SENTINEL)],
        ]

        cancelled = _cancel_at_the_terminal([*parade_command, "observe"], entries, "Celestial body: ", workspace)

        assert cancelled.status == 130
        assert cancelled.terminal.alternate_screen == (
            f"{EPOCH_REMINDER}Orbital model: 02\n"
            "Epoch: 2026\n"
            "Cycle: 1\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            f"Celestial body: \n{BODY_CORRECTION}"
            f"Celestial body: \n{BODY_CORRECTION}"
            f"Celestial body: \n{BODY_CORRECTION}"
            f"Celestial body: \n{BODY_CORRECTION}"
            "Celestial body: "
        )
        for secret in (CAFE_UNDER_STARS, "?", "ab", BODY_SENTINEL):
            assert secret not in cancelled.terminal.alternate_screen
            assert secret not in cancelled.terminal.normal_screen
        assert cancelled.terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert _files(workspace) == []

    def test_recovers_after_cycle_and_body_retries(self, parade_command: list[str], workspace: Path) -> None:
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Cycle: ", "0"),
            ("Cycle: ", "13"),
            ("Cycle: ", "1"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            ("Celestial body: ", BODY_SENTINEL),
            ("Celestial body: ", "c"),
        ]

        observation = _observe_at_the_terminal([*parade_command, "observe"], entries, workspace)

        assert observation.status == 0
        assert observation.terminal.alternate_screen == (
            f"{EPOCH_REMINDER}Orbital model: 02\n"
            "Epoch: 2026\n"
            f"Cycle: 0\n{CYCLE_CORRECTION}"
            f"Cycle: 13\n{CYCLE_CORRECTION}"
            "Cycle: 1\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            f"Celestial body: \n{BODY_CORRECTION}"
            "Celestial body: \n" + _results("Epoch 2026    Cycle 1    Phase 24")
        )
        assert observation.terminal.normal_screen == SHELL
        assert _files(workspace) == []
