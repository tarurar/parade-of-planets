"""Reading a single paper chart from comma-separated day numbers (Issue #22).

The public-operation and terminal tests execute the full 2 GiB orbital model 02
calculation against the recorded reference inputs directly, never deriving
expected dates from ``chart_constellation``. The session validation tests
replace ``derive_epoch_key`` with a spy to prove whole-line validation rejects
bad input with zero Argon2id calls and valid multi-cycle charts derive the
epoch key exactly once.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from parade import observatory
from parade.catalog import CONSTELLATION_CATALOG
from parade.cli import main
from parade.errors import InvalidPhaseError
from parade.observatory import read_constellation_chart
from parade.session import run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS
from tests.test_observatory import ANOTHER_CONSTANT, CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
EXCESS_POSITIONS = (
    "A chart holds at most 12 positions. Enter one to twelve marked days separated by commas, such as 24,9,9.\n"
)
VERDICT_WORDS = ("wrong", "incorrect", "mismatch", "verified", "original constant", "recognize")
SENTINEL = "99sentinel"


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


@dataclass(frozen=True)
class SessionOutcome:
    status: int
    screen: str
    output: str
    backend: FakeTerminalBackend


def _run_read_cli(capsys: pytest.CaptureFixture[str], keys: list[str]) -> SessionOutcome:
    backend = FakeTerminalBackend(keys=keys)

    status = main(["read"], terminal=lambda: backend)

    captured = capsys.readouterr()
    return SessionOutcome(status, backend.screen, captured.out + captured.err + backend.normal_screen, backend)


def _run_read_session(
    capsys: pytest.CaptureFixture[str], keys: list[str], *, ending: type[BaseException] | None = None
) -> tuple[str, str]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            run_read(terminal)
        else:
            with pytest.raises(ending):
                run_read(terminal)

    captured = capsys.readouterr()
    return backend.screen, captured.out + captured.err + backend.normal_screen


class TestPublicOperation:
    @pytest.mark.parametrize(
        ("epoch", "phases", "expected"),
        [
            (2026, [24, 9, 9], "cat"),
            (2027, [16, 25, 4], "cat"),
        ],
    )
    def test_reads_recorded_reference_charts_directly(self, epoch: int, phases: list[int], expected: str) -> None:
        constellation = read_constellation_chart(phases, epoch, CAFE_UNDER_STARS)

        assert constellation == expected

    def test_changing_one_valid_day_changes_only_its_cycle(self) -> None:
        changed = read_constellation_chart([24, 9, 10], 2026, CAFE_UNDER_STARS)

        assert changed[:2] == "ca"
        assert changed[2] != "t"
        assert changed[2] in CONSTELLATION_CATALOG

    def test_different_accepted_constant_yields_valid_bodies_without_error(self) -> None:
        reading = read_constellation_chart([24, 9, 9], 2026, ANOTHER_CONSTANT)

        assert len(reading) == 3
        assert all(body in CONSTELLATION_CATALOG for body in reading)

    def test_derives_epoch_key_exactly_once_for_multi_cycle_chart(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        reading = read_constellation_chart([24, 9, 9], 2026, CAFE_UNDER_STARS)

        assert reading == "cat"
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize(
        ("epoch", "phases", "cycle", "month", "reason"),
        [
            (2026, [24, 31, 9], 2, "February", "impossible"),
            (1900, [24, 29, 9], 2, "February", "impossible"),
            (2026, [5, 9, 9], 1, "January", "silent"),
        ],
    )
    def test_invalid_phase_identifies_cycle_and_month_before_argon2(
        self,
        epoch_key_spy: list[tuple[bytes, int]],
        epoch: int,
        phases: list[int],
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


class TestWholeLineValidationBeforeArgon2:
    @pytest.mark.parametrize(
        ("epoch", "rejected", "correction"),
        [
            pytest.param("2026", "24,,9", _empty(2, "February"), id="empty-middle"),
            pytest.param("2026", ",9", _empty(1, "January"), id="empty-leading"),
            pytest.param("2026", "24,", _empty(2, "February"), id="empty-trailing"),
            pytest.param("2026", ",", _empty(1, "January"), id="bare-comma"),
            pytest.param("2026", "24,31,9", _impossible(2, "February"), id="feb-31"),
            pytest.param("1900", "24,29,9", _impossible(2, "February"), id="feb-29-1900"),
            pytest.param("2026", "32,9,9", _impossible(1, "January"), id="jan-32"),
            pytest.param("2026", f"24,{SENTINEL},9", _impossible(2, "February"), id="non-numeric-sentinel"),
            pytest.param("2026", "24, 9,9", _impossible(2, "February"), id="leading-space-in-field"),
            pytest.param("2026", "5,9,9", _silent(1, "January"), id="silent-jan-5"),
            pytest.param("2026", "24,9,13", _silent(3, "March"), id="silent-mar-13"),
            pytest.param("2026", "1,2,3,4,6,7,8,9,10,11,13,14,15", EXCESS_POSITIONS, id="13-positions"),
            pytest.param("2026", "24,9,9,1,1,1,1,1,1,1,1,1,", EXCESS_POSITIONS, id="12-plus-trailing-comma"),
        ],
    )
    def test_rejects_without_argon2_or_quoting_the_line(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        epoch: str,
        rejected: str,
        correction: str,
    ) -> None:
        screen, output = _run_read_session(capsys, keystrokes("02", epoch, CAFE_UNDER_STARS, rejected), ending=EOFError)

        assert screen == (
            f"Orbital model: 02\nEpoch: {epoch}\nGravitational constant: \n"
            f"Phases for epoch {epoch}: {rejected}\n{correction}Phases for epoch {epoch}: "
        )
        assert rejected not in correction
        assert SENTINEL not in correction
        assert output == ""
        assert epoch_key_spy == []

    def test_retry_after_rejections_succeeds_at_the_same_epoch_with_one_derivation(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [
            *keystrokes(
                "02",
                "2026",
                CAFE_UNDER_STARS,
                "24,,9",
                "24,31,9",
                "5,9,9",
                "1,2,3,4,6,7,8,9,10,11,13,14,15",
                "24,9,9",
                "",
            ),
            "ENTER",
        ]

        outcome = _run_read_cli(capsys, keys)

        assert outcome.status == 0
        assert outcome.screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: 24,,9\n{_empty(2, 'February')}"
            f"Phases for epoch 2026: 24,31,9\n{_impossible(2, 'February')}"
            f"Phases for epoch 2026: 5,9,9\n{_silent(1, 'January')}"
            f"Phases for epoch 2026: 1,2,3,4,6,7,8,9,10,11,13,14,15\n{EXCESS_POSITIONS}"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: \n" + _results('Epoch 2026    "cat"')
        )
        assert outcome.output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestEmptyLineAndResultsFlow:
    def test_leading_zeroes_are_accepted(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        outcome = _run_read_cli(capsys, [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,09,09", ""), "ENTER"])

        assert outcome.status == 0
        assert outcome.screen.endswith("Phases for epoch 2027: \n" + _results('Epoch 2026    "cat"'))
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_non_empty_entry_at_next_epoch_reads_next_chart(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,25,4", ""), "ENTER"]

        outcome = _run_read_cli(capsys, keys)

        assert outcome.status == 0
        results = outcome.screen.split("Observation results\n\n", 1)[1]
        lines = results.splitlines()
        assert lines[0] == 'Epoch 2026    "cat"'
        assert lines[1].startswith('Epoch 2027    "') and lines[1].endswith('"')
        assert len(lines[1].removeprefix('Epoch 2027    "').removesuffix('"')) == 3
        assert "2028" not in results
        assert outcome.screen.endswith(RESULTS_FOOTER)
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026), (CAFE_UNDER_STARS.encode(), 2027)]

    def test_empty_line_on_first_prompt_exits_without_results_or_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        outcome = _run_read_cli(capsys, keystrokes("02", "2026", CAFE_UNDER_STARS, ""))

        assert outcome.status == 0
        assert "Observation results" not in outcome.screen
        assert outcome.output == ""
        assert epoch_key_spy == []

    def test_epoch_9999_opens_results_directly_without_prompting_10000(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        outcome = _run_read_cli(capsys, [*keystrokes("02", "9999", CAFE_UNDER_STARS, "2"), "ENTER"])

        assert outcome.status == 0
        assert "10000" not in outcome.screen
        assert "Observation results\n\nEpoch 9999    " in outcome.screen
        assert outcome.screen.endswith(RESULTS_FOOTER)
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 9999)]

    def test_results_require_a_separate_enter_to_dismiss(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", ""), "x", "SPACE", "ENTER"]

        outcome = _run_read_cli(capsys, keys)

        assert outcome.status == 0
        assert outcome.screen.endswith(_results('Epoch 2026    "cat"'))
        assert list(outcome.backend.keys) == []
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
class TestAtTheTerminal:
    @pytest.mark.parametrize(
        ("model", "epoch", "next_epoch", "phases"),
        [
            pytest.param("02", "2026", "2027", "24,9,9", id="2026-model-02"),
            pytest.param("2", "2027", "2028", "16,25,4", id="2027-model-2"),
        ],
    )
    def test_reference_chart_opens_on_empty_line_and_requires_separate_enter(
        self, tmp_path: Path, parade: list[str], model: str, epoch: str, next_epoch: str, phases: str
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", model),
            ("Epoch: ", epoch),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            (f"Phases for epoch {epoch}: ", phases),
        ]

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next(f"Phases for epoch {next_epoch}: ", shown))
            assert "Observation results" not in terminal.alternate_screen
            shown = len(terminal.alternate_screen)
            session.type("\r")
            session.wait_for(_shows_next(RESULTS_FOOTER, shown))
            session.type("x\r")
            status = session.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            f"Orbital model: {model}\nEpoch: {epoch}\nGravitational constant: \n"
            f"Phases for epoch {epoch}: {phases}\n"
            f"Phases for epoch {next_epoch}: \n" + _results(f'Epoch {epoch}    "cat"')
        )
        assert terminal.erasures == [True]
        requests = terminal.alternate_screen_requests
        assert requests == [ENTER, QUERY, *[QUERY] * (len(requests) - 3), LEAVE]
        assert terminal.normal_screen == SHELL
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert list(workspace.rglob("*")) == []

    def test_different_constant_gives_valid_bodies_without_verdict(self, tmp_path: Path, parade: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", ANOTHER_CONSTANT),
            ("Phases for epoch 2026: ", "24,9,9"),
            ("Phases for epoch 2027: ", ""),
        ]

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next(RESULTS_FOOTER, shown))
            session.type("\r")
            status = session.wait()

        assert status == 0
        reading_line = terminal.alternate_screen.split("Observation results\n\n", 1)[1].split("\n", 1)[0]
        assert reading_line.startswith('Epoch 2026    "')
        assert reading_line.endswith('"')
        bodies = reading_line.removeprefix('Epoch 2026    "').removesuffix('"')
        assert len(bodies) == 3
        assert all(body in CONSTELLATION_CATALOG for body in bodies)
        lowered = terminal.alternate_screen.lower()
        assert all(word not in lowered for word in VERDICT_WORDS)
        assert terminal.normal_screen == SHELL
        assert ANOTHER_CONSTANT not in terminal.alternate_screen + terminal.normal_screen

    def test_corrections_retry_at_the_same_epoch_in_a_real_terminal(self, tmp_path: Path, parade: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", "24,,9"),
            ("Phases for epoch 2026: ", "24,31,9"),
            ("Phases for epoch 2026: ", "5,9,9"),
            ("Phases for epoch 2026: ", "1,2,3,4,6,7,8,9,10,11,13,14,15"),
            ("Phases for epoch 2026: ", "24,9,9"),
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
            f"Phases for epoch 2026: 24,31,9\n{_impossible(2, 'February')}"
            f"Phases for epoch 2026: 5,9,9\n{_silent(1, 'January')}"
            f"Phases for epoch 2026: 1,2,3,4,6,7,8,9,10,11,13,14,15\n{EXCESS_POSITIONS}"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: \n" + _results('Epoch 2026    "cat"')
        )
        assert terminal.normal_screen == SHELL
