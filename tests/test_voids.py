"""Preserving voids through a full chart and reading (Issue #23).

The reference checks and real pseudo-terminal tests execute the full 2 GiB
orbital model 02 calculation against the recorded literals from
``docs/orbital-model-02.md``. Charting and reading are checked independently
in both directions — expected day lists are never derived from
``chart_constellation``. The broad edge-case matrix replaces
``derive_epoch_key`` with a spy serving the recorded 2026 key so every void
shape (single, all-void, 12-void, adjacent, leading, trailing, both edges)
runs fast while exercising the real pairing, session and terminal code.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from parade import observatory
from parade.cli import main
from parade.errors import InvalidConstellationError, InvalidPhaseError
from parade.observatory import chart_constellation, interpret_phase, observe_phase, read_constellation_chart
from parade.session import run_chart, run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026, CAFE_UNDER_STARS_DECOMPOSED

if sys.platform != "win32":
    from tests.pty_harness import TerminalSession, VirtualTerminal, assert_protected_requests

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids.\n"
COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): "

# Fixed reference observations from docs/orbital-model-02.md.
REFERENCE_2026_SINGLE_VOID_DAYS = [1]
REFERENCE_2028_CONSTELLATION = "a b"
REFERENCE_2028_DAYS = [30, 20, 20]
REFERENCE_2029_CONSTELLATION = " abcdefghij "
REFERENCE_2029_DAYS = [4, 24, 18, 27, 8, 7, 24, 31, 12, 16, 10, 21]

# Fixed 2026 edge-case literals for the recorded CAFE_UNDER_STARS_2026 epoch key.
EDGE_2026_CASES = [
    pytest.param(" ", [1], id="single-void"),
    pytest.param("   ", [1, 27, 28], id="three-voids"),
    pytest.param(" " * 12, [1, 27, 28, 12, 20, 2, 30, 8, 8, 12, 20, 5], id="twelve-voids"),
    pytest.param("a  b", [11, 27, 28, 30], id="adjacent-voids"),
    pytest.param(" cat", [1, 7, 25, 28], id="leading-void"),
    pytest.param("cat ", [24, 9, 9, 12], id="trailing-void"),
    pytest.param(" a ", [1, 9, 28], id="both-edges"),
]


def _results(*rows: str) -> str:
    return "Observation results\n\n" + "".join(f"{row}\n" for row in rows) + RESULTS_FOOTER


_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _chart_rows(phases: list[int]) -> list[str]:
    return [f"{_MONTHS[cycle - 1]:<12}{phase:>2}" for cycle, phase in enumerate(phases, start=1)]


def _chart_output(epoch: str, model: str, phases: list[int]) -> str:
    return f"Epoch {epoch}    Orbital model {model}\n" + "".join(f"{row}\n" for row in _chart_rows(phases))


def _cycle_pairs(phases: list[int]) -> list[tuple[int, int]]:
    return list(enumerate(phases, start=1))


def _csv(phases: list[int]) -> str:
    return ",".join(str(day) for day in phases)


def _impossible(cycle: int, month: str) -> str:
    return f"Cycle {cycle} ({month}) has no such day. Check the date on the ephemeris.\n"


@pytest.fixture
def epoch_key_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, int]]:
    """Record every Argon2id call and serve the recorded 2026 key for the reference constant."""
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


def _run_cli(command: str, capsys: pytest.CaptureFixture[str], keys: list[str]) -> SessionOutcome:
    backend = FakeTerminalBackend(keys=keys)

    status = main([command], terminal=lambda: backend)

    captured = capsys.readouterr()
    return SessionOutcome(status, backend.screen, captured.out + captured.err + backend.normal_screen)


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


class TestReferenceVoidsRealArgon2:
    @pytest.mark.parametrize(
        ("constant", "model"),
        [
            pytest.param(CAFE_UNDER_STARS, "02", id="nfc-model-02"),
            pytest.param(CAFE_UNDER_STARS_DECOMPOSED, "02", id="nfd-model-02"),
            pytest.param(CAFE_UNDER_STARS, "2", id="nfc-model-2"),
            pytest.param(CAFE_UNDER_STARS_DECOMPOSED, "2", id="nfd-model-2"),
        ],
    )
    @pytest.mark.parametrize(
        ("epoch", "constellation", "expected_days"),
        [
            pytest.param(2026, " ", REFERENCE_2026_SINGLE_VOID_DAYS, id="2026-single-void"),
            pytest.param(2028, REFERENCE_2028_CONSTELLATION, REFERENCE_2028_DAYS, id="2028-leap-void"),
            pytest.param(2029, REFERENCE_2029_CONSTELLATION, REFERENCE_2029_DAYS, id="2029-edge-voids"),
        ],
    )
    def test_charts_reference_void_constellations(
        self, constant: str, model: str, epoch: int, constellation: str, expected_days: list[int]
    ) -> None:
        chart = chart_constellation(constellation, epoch, constant, orbital_model=model)

        assert chart == _cycle_pairs(expected_days)

    @pytest.mark.parametrize(
        ("constant", "model"),
        [
            pytest.param(CAFE_UNDER_STARS, "02", id="nfc-model-02"),
            pytest.param(CAFE_UNDER_STARS_DECOMPOSED, "02", id="nfd-model-02"),
            pytest.param(CAFE_UNDER_STARS, "2", id="nfc-model-2"),
            pytest.param(CAFE_UNDER_STARS_DECOMPOSED, "2", id="nfd-model-2"),
        ],
    )
    @pytest.mark.parametrize(
        ("epoch", "recorded_days", "expected_constellation"),
        [
            pytest.param(2026, REFERENCE_2026_SINGLE_VOID_DAYS, " ", id="2026-single-void"),
            pytest.param(2028, REFERENCE_2028_DAYS, REFERENCE_2028_CONSTELLATION, id="2028-leap-void"),
            pytest.param(2029, REFERENCE_2029_DAYS, REFERENCE_2029_CONSTELLATION, id="2029-edge-voids"),
        ],
    )
    def test_reads_reference_void_charts_independently(
        self, constant: str, model: str, epoch: int, recorded_days: list[int], expected_constellation: str
    ) -> None:
        reading = read_constellation_chart(recorded_days, epoch, constant, orbital_model=model)

        assert reading == expected_constellation

    @pytest.mark.parametrize(
        ("epoch", "cycle", "recorded_phase"),
        [
            pytest.param(2026, 1, 1, id="2026-jan-1"),
            pytest.param(2028, 2, 20, id="2028-feb-20-leap-year"),
            pytest.param(2029, 1, 4, id="2029-jan-4-leading-void"),
            pytest.param(2029, 12, 21, id="2029-dec-21-trailing-void"),
        ],
    )
    def test_individual_void_positions_agree_with_reference_literals(
        self, epoch: int, cycle: int, recorded_phase: int
    ) -> None:
        observed = observe_phase(" ", epoch, cycle, CAFE_UNDER_STARS, orbital_model="02")
        interpreted = interpret_phase(recorded_phase, epoch, cycle, CAFE_UNDER_STARS, orbital_model="02")

        assert observed == recorded_phase
        assert interpreted == " "


class TestVoidEdgeMatrix:
    @pytest.mark.parametrize(("constellation", "expected_days"), EDGE_2026_CASES)
    def test_chart_constellation_preserves_every_void_shape(
        self, epoch_key_spy: list[tuple[bytes, int]], constellation: str, expected_days: list[int]
    ) -> None:
        chart = chart_constellation(constellation, 2026, CAFE_UNDER_STARS)

        assert chart == _cycle_pairs(expected_days)
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize(("expected_constellation", "recorded_days"), EDGE_2026_CASES)
    def test_read_constellation_chart_preserves_every_void_shape(
        self, epoch_key_spy: list[tuple[bytes, int]], expected_constellation: str, recorded_days: list[int]
    ) -> None:
        reading = read_constellation_chart(recorded_days, 2026, CAFE_UNDER_STARS)

        assert reading == expected_constellation
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_empty_constellation_is_distinct_from_single_void(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            chart_constellation("", 2026, CAFE_UNDER_STARS)

        assert caught.value.reason == "empty"
        assert epoch_key_spy == []

    def test_thirteen_voids_exceed_the_twelve_cycle_limit(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            chart_constellation(" " * 13, 2026, CAFE_UNDER_STARS)

        assert caught.value.reason == "count"
        assert caught.value.position == 13
        assert epoch_key_spy == []

    @pytest.mark.parametrize("whitespace", ["\t", "\n", "\r", "\u00a0", "\u3000", "a\tb", "a\u00a0b"])
    def test_non_space_whitespace_is_not_a_void(self, epoch_key_spy: list[tuple[bytes, int]], whitespace: str) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            chart_constellation(whitespace, 2026, CAFE_UNDER_STARS)

        assert caught.value.reason == "invalid_body"
        assert whitespace not in str(caught.value)
        assert epoch_key_spy == []

    @pytest.mark.parametrize("bad_phases", [[" "], [1, " "], ["24", 9]])
    def test_space_token_is_rejected_as_a_phase_entry(
        self, epoch_key_spy: list[tuple[bytes, int]], bad_phases: list[int | str]
    ) -> None:
        with pytest.raises(InvalidPhaseError) as caught:
            read_constellation_chart(bad_phases, 2026, CAFE_UNDER_STARS)

        assert caught.value.reason == "impossible"
        assert epoch_key_spy == []


class TestVoidSessionsFakeTerminal:
    @pytest.mark.parametrize(("constellation", "expected_days"), EDGE_2026_CASES)
    def test_run_chart_lists_every_occupied_void_cycle_and_hides_constellation(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        constellation: str,
        expected_days: list[int],
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, constellation, "", "")

        outcome = _run_cli("chart", capsys, keys)

        assert outcome.status == 0
        assert outcome.screen == (
            EPOCH_REMINDER
            + "Orbital model: 02\nEpoch: 2026\n"
            + "Gravitational constant: \nConfirm gravitational constant: \n"
            + "Constellation for epoch 2026: \n"
            + _chart_output("2026", "02", expected_days)
            + f"{COPY_CHECK_PROMPT}\n"
            + "Constellation for epoch 2027: \n"
        )
        for unused_month in _MONTHS[len(expected_days) :]:
            assert unused_month not in outcome.screen
        assert CAFE_UNDER_STARS not in outcome.screen + outcome.output
        assert outcome.output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_run_chart_empty_line_ends_input_without_chart_or_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        outcome = _run_cli("chart", capsys, keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, ""))

        assert outcome.status == 0
        assert "Observation results" not in outcome.screen
        assert outcome.output == ""
        assert epoch_key_spy == []

    def test_run_chart_rejects_thirteen_voids_then_accepts_single_void(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, " " * 13, " ", "", "")

        outcome = _run_cli("chart", capsys, keys)

        assert outcome.status == 0
        assert outcome.screen == (
            EPOCH_REMINDER
            + "Orbital model: 02\nEpoch: 2026\n"
            + "Gravitational constant: \nConfirm gravitational constant: \n"
            + f"Constellation for epoch 2026: \n{CONSTELLATION_CORRECTION}"
            + "Constellation for epoch 2026: \n"
            + _chart_output("2026", "02", [1])
            + f"{COPY_CHECK_PROMPT}\n"
            + "Constellation for epoch 2027: \n"
        )
        assert outcome.output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize("non_space", ["\u00a0", "\u3000", "a\u00a0b"])
    def test_run_chart_rejects_non_space_whitespace_without_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]], non_space: str
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, non_space)

        screen, output = _run_session(capsys, run_chart, keys, ending=EOFError)

        assert screen == (
            EPOCH_REMINDER
            + "Orbital model: 02\nEpoch: 2026\n"
            + "Gravitational constant: \nConfirm gravitational constant: \n"
            + f"Constellation for epoch 2026: \n{CONSTELLATION_CORRECTION}"
            + "Constellation for epoch 2026: "
        )
        assert non_space not in screen + output
        assert output == ""
        assert epoch_key_spy == []

    def test_run_chart_backspace_removes_single_void_without_collapsing_others(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [
            *keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS),
            "a",
            " ",
            " ",
            "BACKSPACE",
            " ",
            "b",
            "ENTER",
            "ENTER",
            "ENTER",
        ]

        outcome = _run_cli("chart", capsys, keys)

        assert outcome.status == 0
        assert outcome.screen.endswith(
            _chart_output("2026", "02", [11, 27, 28, 30]) + f"{COPY_CHECK_PROMPT}\nConstellation for epoch 2027: \n"
        )
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_run_chart_backspace_of_only_void_ends_input_without_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS), " ", "BACKSPACE", "ENTER"]

        outcome = _run_cli("chart", capsys, keys)

        assert outcome.status == 0
        assert "Observation results" not in outcome.screen
        assert outcome.output == ""
        assert epoch_key_spy == []

    @pytest.mark.parametrize(("expected_constellation", "recorded_days"), EDGE_2026_CASES)
    def test_run_read_keeps_every_void_verbatim_inside_double_quotes(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        expected_constellation: str,
        recorded_days: list[int],
    ) -> None:
        phase_line = _csv(recorded_days)
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, phase_line, ""), "ENTER"]

        outcome = _run_cli("read", capsys, keys)

        assert outcome.status == 0
        assert outcome.screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: {phase_line}\n"
            "Phases for epoch 2027: \n" + _results(f'Epoch 2026    "{expected_constellation}"')
        )
        assert CAFE_UNDER_STARS not in outcome.screen + outcome.output
        assert outcome.output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_run_read_empty_line_ends_input_without_results_or_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        outcome = _run_cli("read", capsys, keystrokes("02", "2026", CAFE_UNDER_STARS, ""))

        assert outcome.status == 0
        assert "Observation results" not in outcome.screen
        assert outcome.output == ""
        assert epoch_key_spy == []

    @pytest.mark.parametrize(
        ("rejected", "correction"),
        [
            pytest.param(" ", _impossible(1, "January"), id="only-space"),
            pytest.param(" 1", _impossible(1, "January"), id="leading-space"),
            pytest.param("1 ", _impossible(1, "January"), id="trailing-space"),
            pytest.param("24, 9,9", _impossible(2, "February"), id="space-after-comma"),
        ],
    )
    def test_run_read_rejects_whitespace_in_phase_entries_without_argon2(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        rejected: str,
        correction: str,
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, rejected)

        screen, output = _run_session(capsys, run_read, keys, ending=EOFError)

        assert screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: {rejected}\n{correction}Phases for epoch 2026: "
        )
        assert output == ""
        assert epoch_key_spy == []


@pytest.fixture(params=list(ENTRY_POINTS))
def parade_command(request: pytest.FixtureRequest) -> list[str]:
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
class TestVoidsAtTheTerminal:
    @pytest.mark.parametrize(
        ("model", "epoch", "constellation", "expected_days"),
        [
            pytest.param("02", "2026", " ", REFERENCE_2026_SINGLE_VOID_DAYS, id="2026-single-void"),
            pytest.param("02", "2026", "   ", [1, 27, 28], id="2026-all-voids"),
            pytest.param("02", "2028", REFERENCE_2028_CONSTELLATION, REFERENCE_2028_DAYS, id="2028-leap-void"),
            pytest.param("2", "2029", REFERENCE_2029_CONSTELLATION, REFERENCE_2029_DAYS, id="2029-edge-voids"),
        ],
    )
    def test_charts_void_constellations_in_pty(
        self,
        tmp_path: Path,
        parade_command: list[str],
        model: str,
        epoch: str,
        constellation: str,
        expected_days: list[int],
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", model),
            ("Epoch: ", epoch),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            (f"Constellation for epoch {epoch}: ", constellation),
            (COPY_CHECK_PROMPT, ""),
        ]

        next_prompt = f"Constellation for epoch {int(epoch) + 1:04d}: "
        with TerminalSession([*parade_command, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            shown = _type_entries(sess, entries)
            sess.wait_for(_shows_next(next_prompt, shown))
            sess.type("\r")
            status = sess.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            EPOCH_REMINDER
            + f"Orbital model: {model}\nEpoch: {epoch}\n"
            + "Gravitational constant: \nConfirm gravitational constant: \n"
            + f"Constellation for epoch {epoch}: \n"
            + _chart_output(epoch, "02", expected_days)
            + f"{COPY_CHECK_PROMPT}\n"
            + f"{next_prompt}\n"
        )
        for unused_month in _MONTHS[len(expected_days) :]:
            assert unused_month not in terminal.alternate_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.erasures == []
        assert_protected_requests(terminal.alternate_screen_requests, min_rechecks=8)
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []

    @pytest.mark.parametrize(
        ("model", "epoch", "next_epoch", "recorded_days", "expected_constellation"),
        [
            pytest.param("2", "2026", "2027", REFERENCE_2026_SINGLE_VOID_DAYS, " ", id="2026-single-void"),
            pytest.param("02", "2026", "2027", [1, 27, 28], "   ", id="2026-all-voids"),
            pytest.param("02", "2028", "2029", REFERENCE_2028_DAYS, REFERENCE_2028_CONSTELLATION, id="2028-leap-void"),
            pytest.param("02", "2029", "2030", REFERENCE_2029_DAYS, REFERENCE_2029_CONSTELLATION, id="2029-edge-voids"),
        ],
    )
    def test_reads_void_charts_independently_in_pty(
        self,
        tmp_path: Path,
        parade_command: list[str],
        model: str,
        epoch: str,
        next_epoch: str,
        recorded_days: list[int],
        expected_constellation: str,
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        phase_line = _csv(recorded_days)
        entries = [
            ("Orbital model: ", model),
            ("Epoch: ", epoch),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            (f"Phases for epoch {epoch}: ", phase_line),
            (f"Phases for epoch {next_epoch}: ", ""),
        ]

        with TerminalSession([*parade_command, "read"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            shown = _type_entries(sess, entries)
            sess.wait_for(_shows_next(RESULTS_FOOTER, shown))
            sess.type("\r")
            status = sess.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            f"Orbital model: {model}\nEpoch: {epoch}\nGravitational constant: \n"
            f"Phases for epoch {epoch}: {phase_line}\n"
            f"Phases for epoch {next_epoch}: \n" + _results(f'Epoch {epoch}    "{expected_constellation}"')
        )
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.erasures == [True]
        assert_protected_requests(terminal.alternate_screen_requests, min_rechecks=8)
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []

    def test_empty_line_in_pty_ends_chart_without_results(self, tmp_path: Path, parade_command: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            ("Constellation for epoch 2026: ", ""),
        ]

        with TerminalSession([*parade_command, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            _type_entries(sess, entries)
            status = sess.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            EPOCH_REMINDER
            + "Orbital model: 02\nEpoch: 2026\n"
            + "Gravitational constant: \nConfirm gravitational constant: \n"
            + "Constellation for epoch 2026: \n"
        )
        assert "Observation results" not in terminal.alternate_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []
