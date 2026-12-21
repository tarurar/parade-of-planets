"""Reserving an unreadable cycle with a question mark (Issue #25).

The public-operation and real-terminal tests execute the full 2 GiB orbital
model 02 calculation against the recorded 2026 reference inputs directly,
never deriving expected days from ``chart_constellation``. Validation tests
replace ``derive_epoch_key`` with a spy to prove malformed tokens and
all-unknown charts skip Argon2id entirely while partial-unknown charts derive
the epoch key once.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from argon2.exceptions import HashingError

from parade import model02, observatory
from parade.catalog import CONSTELLATION_CATALOG
from parade.cli import main
from parade.errors import (
    InvalidConstellationError,
    InvalidPhaseError,
    UnsupportedUnicodeError,
)
from parade.observatory import chart_constellation, observe_phase, read_constellation_chart
from parade.session import prompt_phases, run_chart, run_observe, run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import (
    ANOTHER_CONSTANT,
    CAFE_UNDER_STARS,
    CAFE_UNDER_STARS_2026,
    CAFE_UNDER_STARS_DECOMPOSED,
)

if sys.platform != "win32":
    from tests.pty_harness import TerminalSession, VirtualTerminal

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
EXCESS_POSITIONS = (
    "A chart holds at most 12 positions. Enter one to twelve marked days separated by commas, such as 24,9,9.\n"
)
BODY_CORRECTION = "Enter one celestial body: a lowercase letter from a to z, or a space for a void.\n"
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids.\n"


class _QuestionMarkSubclass(str):
    pass


class _EqualToQuestionMark:
    def __eq__(self, other: object) -> bool:
        return other == "?"


def _empty(cycle: int, month: str) -> str:
    return f"Cycle {cycle} ({month}) is empty. Enter a day or ?.\n"


def _impossible(cycle: int, month: str) -> str:
    return f"Cycle {cycle} ({month}) has no such day. Check the date on the ephemeris.\n"


def _silent(cycle: int, month: str) -> str:
    return f"Cycle {cycle} ({month}) has a silent phase that represents no celestial body.\n"


def _results(row: str) -> str:
    return f"Observation results\n\n{row}\n{RESULTS_FOOTER}"


@pytest.fixture
def epoch_key_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, int]]:
    """Record every Argon2id derivation and serve the recorded 2026 key for the reference constant."""
    calls: list[tuple[bytes, int]] = []

    def derive(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
        calls.append((normalized_constant_bytes, epoch))
        if (normalized_constant_bytes, epoch) == (CAFE_UNDER_STARS.encode(), 2026):
            return CAFE_UNDER_STARS_2026
        return bytes(32)

    monkeypatch.setattr(observatory, "derive_epoch_key", derive)
    return calls


@pytest.fixture
def insufficient_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(**kwargs: object) -> bytes:
        raise HashingError("Memory allocation error")

    monkeypatch.setattr(model02, "hash_secret_raw", fail)


def _run_session(
    capsys: pytest.CaptureFixture[str],
    runner: Callable[[ProtectedTerminal], None],
    keys: list[str],
    *,
    ending: type[BaseException] | None = None,
) -> tuple[str, str]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            runner(terminal)
        else:
            with pytest.raises(ending):
                runner(terminal)

    captured = capsys.readouterr()
    return backend.screen, captured.out + captured.err + backend.normal_screen


class TestPublicUnknownPhase:
    @pytest.mark.parametrize(
        ("phases", "expected"),
        [
            pytest.param([24, "?", 9], "c?t", id="middle"),
            pytest.param(["?", 9, 9], "?at", id="beginning"),
            pytest.param([24, 9, "?"], "ca?", id="end"),
            pytest.param(["?", 9, "?"], "?a?", id="multiple"),
            pytest.param([1, "?", 9], " ?t", id="void-distinct-from-unknown"),
            pytest.param(["?", "?"], "??", id="all-unknown"),
        ],
    )
    def test_reads_reference_2026_charts_with_unknown_phases(self, phases: list[int | str], expected: str) -> None:
        reading = read_constellation_chart(phases, 2026, CAFE_UNDER_STARS)

        assert reading == expected

    def test_reads_unknown_phase_with_decomposed_constant_and_model_2(self) -> None:
        assert read_constellation_chart([24, "?", 9], 2026, CAFE_UNDER_STARS_DECOMPOSED, orbital_model="2") == "c?t"
        assert read_constellation_chart([24, "?", 9], 2026, CAFE_UNDER_STARS, orbital_model=2) == "c?t"

    def test_different_constant_preserves_unknown_position(self) -> None:
        reading = read_constellation_chart([24, "?", 9], 2026, ANOTHER_CONSTANT)

        assert len(reading) == 3
        assert reading[1] == "?"
        assert reading[0] in CONSTELLATION_CATALOG
        assert reading[2] in CONSTELLATION_CATALOG

    @pytest.mark.parametrize(
        ("phases", "expected"),
        [
            (["?"], "?"),
            (["?", "?"], "??"),
            (["?"] * 12, "?" * 12),
        ],
    )
    def test_all_unknown_phases_skip_argon2(
        self, epoch_key_spy: list[tuple[bytes, int]], phases: list[int | str], expected: str
    ) -> None:
        reading = read_constellation_chart(phases, 2026, CAFE_UNDER_STARS)

        assert reading == expected
        assert epoch_key_spy == []

    @pytest.mark.usefixtures("insufficient_memory")
    def test_all_unknown_phases_succeed_without_2gib_memory(self) -> None:
        assert read_constellation_chart(["?", "?"], 2026, CAFE_UNDER_STARS) == "??"

    def test_all_unknown_phases_still_reject_unassigned_unicode(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        with pytest.raises(UnsupportedUnicodeError):
            read_constellation_chart(["?", "?"], 2026, CAFE_UNDER_STARS + "\u0378")

        assert epoch_key_spy == []

    def test_partial_unknown_derives_epoch_key_once(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        reading = read_constellation_chart([24, "?", 9], 2026, CAFE_UNDER_STARS)

        assert reading == "c?t"
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_rejects_thirteen_unknown_phases_before_argon2(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        with pytest.raises(ValueError, match="one to twelve"):
            read_constellation_chart(["?"] * 13, 2026, CAFE_UNDER_STARS)

        assert epoch_key_spy == []

    @pytest.mark.parametrize(
        "bad_token",
        [
            "??",
            " ?",
            "? ",
            " ? ",
            "9?",
            "?9",
            "-",
            " ",
            "",
            "9",
            True,
            False,
            _QuestionMarkSubclass("?"),
            _EqualToQuestionMark(),
        ],
    )
    def test_rejects_non_exact_unknown_token_before_argon2(
        self, epoch_key_spy: list[tuple[bytes, int]], bad_token: object
    ) -> None:
        with pytest.raises(InvalidPhaseError) as caught:
            # Intentional non-int/non-'?' token to verify runtime phase validation rejects it.
            read_constellation_chart([24, bad_token, 9], 2026, CAFE_UNDER_STARS)  # type: ignore[list-item]

        assert caught.value.cycle == 2
        assert caught.value.reason == "impossible"
        assert epoch_key_spy == []

    @pytest.mark.parametrize(
        ("epoch", "phases", "cycle", "month", "reason"),
        [
            (2026, [24, 31, "?"], 2, "February", "impossible"),
            (1900, ["?", 29, 9], 2, "February", "impossible"),
            (2026, [24, "?", 13], 3, "March", "silent"),
        ],
    )
    def test_validates_other_cycles_when_unknown_phase_is_present(
        self,
        epoch_key_spy: list[tuple[bytes, int]],
        epoch: int,
        phases: list[int | str],
        cycle: int,
        month: str,
        reason: str,
    ) -> None:
        with pytest.raises(InvalidPhaseError) as caught:
            read_constellation_chart(phases, epoch, CAFE_UNDER_STARS)

        assert caught.value.cycle == cycle
        assert caught.value.reason == reason
        assert f"Cycle {cycle} ({month})" in str(caught.value)
        assert epoch_key_spy == []


class TestRejectsQuestionMarkAsBody:
    def test_observe_phase_rejects_question_mark_before_argon2(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            observe_phase("?", 2026, 1, CAFE_UNDER_STARS)

        assert "?" not in str(caught.value)
        assert epoch_key_spy == []

    @pytest.mark.parametrize("constellation", ["?", "c?t"])
    def test_chart_constellation_rejects_question_mark_before_argon2(
        self, epoch_key_spy: list[tuple[bytes, int]], constellation: str
    ) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            chart_constellation(constellation, 2026, CAFE_UNDER_STARS)

        assert "?" not in str(caught.value)
        assert epoch_key_spy == []

    def test_run_observe_rejects_question_mark_before_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "?", "c"), "ENTER"]

        screen, output = _run_session(capsys, run_observe, keys)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\nCycle: 1\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Celestial body: \n{BODY_CORRECTION}Celestial body: \n" + _results("Epoch 2026    Cycle 1    Phase 24")
        )
        assert "?" not in BODY_CORRECTION
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize("constellation", ["?", "c?t"])
    def test_run_chart_rejects_question_mark_before_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]], constellation: str
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, constellation, "cat", "", "")

        screen, output = _run_session(capsys, run_chart, keys)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Constellation for epoch 2026: \n{CONSTELLATION_CORRECTION}Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\nFebruary     9\nMarch        9\n"
            "Copy check (enter copied phases, or press Enter to skip): \n"
            "Constellation for epoch 2027: \n"
        )
        assert "?" not in CONSTELLATION_CORRECTION
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestPromptAndSessionUnknownPhase:
    @pytest.mark.parametrize(
        ("entry", "expected"),
        [
            ("24,?,9", [24, "?", 9]),
            ("?,9,9", ["?", 9, 9]),
            ("24,9,?", [24, 9, "?"]),
            ("?,9,?", ["?", 9, "?"]),
            ("24,?,?,10", [24, "?", "?", 10]),
            ("?,?", ["?", "?"]),
            ("1,?,9", [1, "?", 9]),
            ("?", ["?"]),
            (",".join(["?"] * 12), ["?"] * 12),
        ],
    )
    def test_prompt_phases_parses_exact_question_marks(self, entry: str, expected: list[int | str]) -> None:
        backend = FakeTerminalBackend(keys=keystrokes(entry))

        with ProtectedTerminal(backend) as terminal:
            parsed = prompt_phases(terminal, 2026, "02")

        assert parsed == expected

    @pytest.mark.parametrize(
        ("entry", "expected_row", "expected_calls"),
        [
            pytest.param("24,?,9", 'Epoch 2026    "c?t"', 1, id="middle"),
            pytest.param("?,9,9", 'Epoch 2026    "?at"', 1, id="beginning"),
            pytest.param("24,9,?", 'Epoch 2026    "ca?"', 1, id="end"),
            pytest.param("?,9,?", 'Epoch 2026    "?a?"', 1, id="multiple"),
            pytest.param("1,?,9", 'Epoch 2026    " ?t"', 1, id="void-and-unknown"),
            pytest.param("?,?", 'Epoch 2026    "??"', 0, id="all-unknown"),
        ],
    )
    def test_run_read_quotes_unknown_phases_and_voids(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        entry: str,
        expected_row: str,
        expected_calls: int,
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, entry, ""), "ENTER"]

        screen, output = _run_session(capsys, run_read, keys)

        assert screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: {entry}\n"
            "Phases for epoch 2027: \n" + _results(expected_row)
        )
        assert output == ""
        assert len(epoch_key_spy) == expected_calls

    def test_run_read_empty_field_prompts_for_day_or_question_mark_then_retries(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,,9", "24,?,9", ""), "ENTER"]

        screen, output = _run_session(capsys, run_read, keys)

        assert screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: 24,,9\n{_empty(2, 'February')}"
            "Phases for epoch 2026: 24,?,9\n"
            "Phases for epoch 2027: \n" + _results('Epoch 2026    "c?t"')
        )
        assert "24,,9" not in _empty(2, "February")
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize(
        ("rejected", "correction"),
        [
            pytest.param(",9", _empty(1, "January"), id="empty-leading"),
            pytest.param("24,", _empty(2, "February"), id="empty-trailing"),
            pytest.param("24,??,9", _impossible(2, "February"), id="double-question-mark"),
            pytest.param("24,? ,9", _impossible(2, "February"), id="trailing-space-question-mark"),
            pytest.param("24, ?,9", _impossible(2, "February"), id="leading-space-question-mark"),
            pytest.param("24,9?,9", _impossible(2, "February"), id="day-then-question-mark"),
            pytest.param("24,?9,9", _impossible(2, "February"), id="question-mark-then-day"),
            pytest.param("24,-,9", _impossible(2, "February"), id="dash-in-list"),
            pytest.param("24, ,9", _impossible(2, "February"), id="space-in-list"),
            pytest.param(" ", _impossible(1, "January"), id="bare-space"),
            pytest.param("24,31,?", _impossible(2, "February"), id="feb-31-with-unknown"),
            pytest.param("24,?,?,9", _silent(4, "April"), id="silent-apr-after-two-unknowns"),
            pytest.param("24,?,13", _silent(3, "March"), id="silent-mar-with-unknown"),
            pytest.param(",".join(["?"] * 13), EXCESS_POSITIONS, id="13-unknowns"),
        ],
    )
    def test_run_read_rejects_malformed_unknown_tokens_before_argon2(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        rejected: str,
        correction: str,
    ) -> None:
        screen, output = _run_session(
            capsys, run_read, keystrokes("02", "2026", CAFE_UNDER_STARS, rejected), ending=EOFError
        )

        assert screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: {rejected}\n{correction}Phases for epoch 2026: "
        )
        if rejected.strip():
            assert rejected not in correction
        assert output == ""
        assert epoch_key_spy == []

    def test_run_read_all_unknown_with_unassigned_unicode_stops_without_results(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        backend = FakeTerminalBackend(keys=keystrokes("02", "2026", CAFE_UNDER_STARS + "\u0378", "?,?"))

        status = main(["read"], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status == 1
        assert "Unsupported character in gravitational constant." in captured.err
        assert "Observation results" not in backend.screen
        assert epoch_key_spy == []

    @pytest.mark.usefixtures("insufficient_memory")
    def test_run_read_all_unknown_succeeds_when_memory_is_insufficient(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        backend = FakeTerminalBackend(keys=[*keystrokes("02", "2026", CAFE_UNDER_STARS, "?,?", ""), "ENTER"])

        status = main(["read"], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status == 0
        assert captured.err == ""
        assert backend.screen.endswith(_results('Epoch 2026    "??"'))

    def test_run_read_keeps_distinct_length_for_unused_months(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "1,?,9", ""), "ENTER"]

        screen, output = _run_session(capsys, run_read, keys)

        assert screen.endswith(_results('Epoch 2026    " ?t"'))
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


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


def _shows_next(prompt: str, after: int) -> Callable[[VirtualTerminal], bool]:
    return lambda shown: len(shown.alternate_screen) > after and shown.alternate_screen.endswith(prompt)


def _type_entries(session: TerminalSession, entries: list[tuple[str, str]]) -> int:
    shown = -1
    for prompt, entry in entries:
        session.wait_for(_shows_next(prompt, shown))
        shown = len(session.terminal.alternate_screen)
        session.type(f"{entry}\r")
    return shown


@posix_only
class TestUnknownPhaseAtTheTerminal:
    @pytest.mark.parametrize(
        ("phases", "expected"),
        [
            pytest.param("24,?,9", "c?t", id="middle"),
            pytest.param("?,9,9", "?at", id="beginning"),
            pytest.param("24,9,?", "ca?", id="end"),
            pytest.param("?,9,?", "?a?", id="multiple"),
            pytest.param("1,?,9", " ?t", id="void-and-unknown"),
            pytest.param("?,?", "??", id="all-unknown"),
        ],
    )
    def test_reads_unknown_phases_quoted_in_real_pty(
        self, tmp_path: Path, parade: list[str], phases: str, expected: str
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", phases),
            ("Phases for epoch 2027: ", ""),
        ]

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next(RESULTS_FOOTER, shown))
            session.type("\r")
            status = session.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: {phases}\n"
            "Phases for epoch 2027: \n" + _results(f'Epoch 2026    "{expected}"')
        )
        assert terminal.normal_screen == SHELL
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert list(workspace.rglob("*")) == []

    def test_empty_field_prompts_for_february_then_accepts_unknown_in_real_pty(
        self, tmp_path: Path, parade: list[str]
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", "24,,9"),
            ("Phases for epoch 2026: ", "24,?,9"),
            ("Phases for epoch 2027: ", ""),
        ]

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next(RESULTS_FOOTER, shown))
            session.type("\r")
            status = session.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: 24,,9\n{_empty(2, 'February')}"
            "Phases for epoch 2026: 24,?,9\n"
            "Phases for epoch 2027: \n" + _results('Epoch 2026    "c?t"')
        )
        assert terminal.normal_screen == SHELL
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen

    def test_multiple_consecutive_unknown_phases_keep_later_cycle_aligned_in_real_pty(
        self, tmp_path: Path, parade: list[str]
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", "24,?,?,9"),
            ("Phases for epoch 2026: ", "24,?,?,10"),
            ("Phases for epoch 2027: ", ""),
        ]

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next(RESULTS_FOOTER, shown))
            session.type("\r")
            status = session.wait()

        assert status == 0
        assert f"Phases for epoch 2026: 24,?,?,9\n{_silent(4, 'April')}Phases for epoch 2026: 24,?,?,10\n" in (
            terminal.alternate_screen
        )
        reading_line = terminal.alternate_screen.split("Observation results\n\n", 1)[1].split("\n", 1)[0]
        assert reading_line.startswith('Epoch 2026    "')
        assert reading_line.endswith('"')
        bodies = reading_line.removeprefix('Epoch 2026    "').removesuffix('"')
        assert len(bodies) == 4
        assert bodies[:3] == "c??"
        assert bodies[3] in CONSTELLATION_CATALOG
        assert terminal.normal_screen == SHELL
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
