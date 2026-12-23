"""Checking a hand-copied chart during the session (Issue #24).

The reference mismatch tests execute the real 2 GiB orbital model 02
calculation against the recorded observations from
``docs/orbital-model-02.md``, both in-process and in real POSIX
pseudo-terminals for ``parade chart`` and ``python -m parade chart``.
Edge-case, series, privacy and protection tests replace
``derive_epoch_key`` with a spy serving the recorded 2026 key so the
suite stays fast while exercising the real ``run_chart`` seam.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from parade import observatory
from parade.cli import main
from parade.errors import ProtectionLostError
from parade.session import run_chart
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import ALTERNATE_SCREEN_LOST, HIDDEN_INPUT_LOST, FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import TerminalSession, VirtualTerminal, assert_protected_requests, termios

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): "
COPY_CHECK_PASSED = "Copy check passed.\n"


@pytest.fixture
def epoch_key_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, int]]:
    """Record every epoch-key derivation and serve the recorded 2026 key for the reference constant."""
    calls: list[tuple[bytes, int]] = []

    def derive(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
        calls.append((normalized_constant_bytes, epoch))
        if (normalized_constant_bytes, epoch) == (CAFE_UNDER_STARS.encode(), 2026):
            return CAFE_UNDER_STARS_2026
        return bytes(32)

    monkeypatch.setattr(observatory, "derive_epoch_key", derive)
    return calls


def _run_chart(capsys: pytest.CaptureFixture[str], keys: list[str]) -> tuple[str, str, FakeTerminalBackend]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        run_chart(terminal)

    captured = capsys.readouterr()
    return backend.screen, captured.out + captured.err + backend.normal_screen, backend


class TestCopyCheckSkip:
    def test_empty_line_skips_copy_check_and_advances_unchanged(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "")

        screen, output, backend = _run_chart(capsys, keys)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
        )
        assert COPY_CHECK_PASSED not in screen
        assert "Mismatch" not in screen
        assert "cat" not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestCopyCheckMatch:
    @pytest.mark.parametrize("entered", ["24,9,9", "24,09,09", "024,009,9"])
    def test_matching_phases_pass_and_advance(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]], entered: str
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", entered, "")

        screen, output, backend = _run_chart(capsys, keys)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}{entered}\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2027: \n"
        )
        assert "Mismatch" not in screen
        assert "cat" not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestCopyCheckMismatch:
    def test_march_mismatch_reports_cycle_and_both_days_then_retries_to_pass(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "24,9,10", "24,9,9", "")

        screen, output, backend = _run_chart(capsys, keys)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}24,9,10\n"
            "Mismatch in March: expected 9, entered 10.\n"
            f"{COPY_CHECK_PROMPT}24,9,9\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2027: \n"
        )
        assert "cat" not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_empty_line_after_mismatch_skips_and_advances(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "24,9,10", "", "")

        screen, output, backend = _run_chart(capsys, keys)

        assert screen.endswith(
            f"{COPY_CHECK_PROMPT}24,9,10\n"
            "Mismatch in March: expected 9, entered 10.\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
        )
        assert COPY_CHECK_PASSED not in screen
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_multiple_mismatches_report_every_differing_cycle(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "25,9,10", "24,09,09", "")

        screen, output, backend = _run_chart(capsys, keys)

        assert (
            f"{COPY_CHECK_PROMPT}25,9,10\n"
            "Mismatch in January: expected 24, entered 25.\n"
            "Mismatch in March: expected 9, entered 10.\n"
            f"{COPY_CHECK_PROMPT}24,09,09\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2027: \n"
        ) in screen
        assert "Mismatch in February" not in screen
        assert "cat" not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestCopyCheckCountAndMalformedEntries:
    @pytest.mark.parametrize(
        ("constellation", "entered", "expected_message", "fix"),
        [
            pytest.param("cat", "24,9", "Expected 3 phases, entered 2. Missing March.\n", "24,9,9", id="missing-one"),
            pytest.param(
                "cat", "24", "Expected 3 phases, entered 1. Missing February, March.\n", "24,9,9", id="missing-two"
            ),
            pytest.param("cat", "24,9,9,1", "Expected 3 phases, entered 4. Extra April.\n", "24,9,9", id="extra-one"),
            pytest.param(
                "cat",
                "24,9,9,1,2",
                "Expected 3 phases, entered 5. Extra April, May.\n",
                "24,9,9",
                id="extra-two",
            ),
            pytest.param(
                "cat",
                "24,9,9," + ",".join(["1"] * 10),
                "Expected 3 phases, entered 13. Too many cycles entered.\n",
                "24,9,9",
                id="more-than-twelve",
            ),
            pytest.param(
                "cat",
                "24,9,10,1",
                "Expected 3 phases, entered 4. Extra April.\nMismatch in March: expected 9, entered 10.\n",
                "24,9,9",
                id="extra-and-mismatch",
            ),
            pytest.param(
                "cat",
                "25,9",
                "Expected 3 phases, entered 2. Missing March.\nMismatch in January: expected 24, entered 25.\n",
                "24,9,9",
                id="missing-and-mismatch",
            ),
        ],
    )
    def test_wrong_cycle_count_reports_discrepancy_and_retries(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        constellation: str,
        entered: str,
        expected_message: str,
        fix: str,
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, constellation, entered, fix, "")

        screen, output, backend = _run_chart(capsys, keys)

        assert (
            f"{COPY_CHECK_PROMPT}{entered}\n{expected_message}{COPY_CHECK_PROMPT}{fix}\n{COPY_CHECK_PASSED}" in screen
        )
        assert constellation not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_single_cycle_extra_phase_uses_singular_phrase_and_retries(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c", "24,9", "24", "")

        screen, output, backend = _run_chart(capsys, keys)

        assert (
            f"{COPY_CHECK_PROMPT}24,9\nExpected 1 phase, entered 2. Extra February.\n"
            f"{COPY_CHECK_PROMPT}24\n{COPY_CHECK_PASSED}"
        ) in screen
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize(
        ("entered", "expected_messages"),
        [
            pytest.param("24,,9", ["Invalid entry in February: empty entry."], id="empty-field"),
            pytest.param("24,abc,9", ["Invalid entry in February: enter a day number."], id="non-numeric"),
            pytest.param("24,0,9", ["Invalid entry in February: enter a day number."], id="zero-day"),
            pytest.param("24,?,9", ["Invalid entry in February: enter a day number."], id="question-mark"),
            pytest.param("24,-,9", ["Invalid entry in February: enter a day number."], id="dash"),
            pytest.param("24, 9,9", ["Invalid entry in February: enter a day number."], id="leading-space"),
            pytest.param(
                "24,abc,10",
                ["Invalid entry in February: enter a day number.", "Mismatch in March: expected 9, entered 10."],
                id="malformed-and-mismatch",
            ),
            pytest.param(
                "24,0000000009,9",
                ["Invalid entry in February: enter a day number."],
                id="ten-digits-rejected",
            ),
        ],
    )
    def test_malformed_or_empty_field_reports_cycle_without_crashing_and_retries(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        entered: str,
        expected_messages: list[str],
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", entered, "24,9,9", "")

        screen, output, backend = _run_chart(capsys, keys)

        expected_block = "".join(f"{message}\n" for message in expected_messages)
        assert f"{COPY_CHECK_PROMPT}{entered}\n{expected_block}{COPY_CHECK_PROMPT}24,9,9\n{COPY_CHECK_PASSED}" in screen
        assert "cat" not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_malformed_value_is_not_echoed_in_diagnostic(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "24,sentinel,9", "", "")

        screen, output, _ = _run_chart(capsys, keys)

        after_entry = screen.split(f"{COPY_CHECK_PROMPT}24,sentinel,9\n", 1)[1]
        assert after_entry == (
            f"Invalid entry in February: enter a day number.\n{COPY_CHECK_PROMPT}\nConstellation for epoch 2027: \n"
        )
        assert "sentinel" not in after_entry + output
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestCopyCheckSeriesAndBoundaries:
    def test_single_void_copy_check_matches_and_mismatches(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, " ", "2", "1", "")

        screen, output, backend = _run_chart(capsys, keys)

        assert screen.endswith(
            "Epoch 2026    Orbital model 02\n"
            "January      1\n"
            f"{COPY_CHECK_PROMPT}2\n"
            "Mismatch in January: expected 1, entered 2.\n"
            f"{COPY_CHECK_PROMPT}1\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2027: \n"
        )
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_series_compares_each_epoch_against_its_own_chart_without_repeating_reminder(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        # Under the fake all-zero 2027 epoch key, "c" in January 2027 falls on day 27.
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "c", "27", "")

        screen, output, backend = _run_chart(capsys, keys)

        assert screen.count(EPOCH_REMINDER) == 1
        assert f"March        9\n{COPY_CHECK_PROMPT}\nConstellation for epoch 2027: \n" in screen
        assert (
            "Epoch 2027    Orbital model 02\n"
            "January     27\n"
            f"{COPY_CHECK_PROMPT}27\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2028: \n"
        ) in screen
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [
            (CAFE_UNDER_STARS.encode(), 2026),
            (CAFE_UNDER_STARS.encode(), 2027),
        ]

    def test_epoch_9999_runs_copy_check_before_press_enter_to_exit(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9999", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c", "11"), "ENTER"]

        screen, output, backend = _run_chart(capsys, keys)

        assert screen.endswith(
            "Epoch 9999    Orbital model 02\n"
            "January     11\n"
            f"{COPY_CHECK_PROMPT}11\n"
            f"{COPY_CHECK_PASSED}"
            "\nPress Enter to exit"
        )
        assert "10000" not in screen
        assert output == ""
        assert list(backend.keys) == []
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 9999)]

    def test_fresh_session_retains_no_comparison_data(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        first_keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "24,9,10", "24,9,9", "")
        second_keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "")

        _run_chart(capsys, first_keys)
        second_screen, second_output, _ = _run_chart(capsys, second_keys)

        assert "Copy check" not in second_screen
        assert "Mismatch" not in second_screen
        assert "24,9,10" not in second_screen + second_output
        assert "24,9,9" not in second_screen + second_output
        assert second_output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize(
        ("loss", "expected_message"),
        [
            (ALTERNATE_SCREEN_LOST, "Alternate screen lost during observation. Session stopped.\n"),
            (HIDDEN_INPUT_LOST, "Hidden input lost during observation. Session stopped.\n"),
        ],
    )
    def test_losing_protection_during_copy_check_stops_safely(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        loss: str,
        expected_message: str,
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat"), loss, *keystrokes("24,9,9", "")]
        backend = FakeTerminalBackend(keys=keys)

        status = main(["chart"], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status == 1
        assert captured.err == expected_message
        assert captured.out == ""
        assert backend.normal_screen == ""
        assert backend.screen.endswith(COPY_CHECK_PROMPT)
        assert "24,9,9" not in backend.screen
        assert "cat" not in backend.screen + captured.err
        assert CAFE_UNDER_STARS not in backend.screen + captured.err
        assert not backend.on_alternate_screen
        assert not backend.input_hidden
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_protection_loss_raises_from_run_chart_during_copy_check(
        self, epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat"), ALTERNATE_SCREEN_LOST, "2"]
        backend = FakeTerminalBackend(keys=keys)

        with ProtectedTerminal(backend) as terminal, pytest.raises(ProtectionLostError):
            run_chart(terminal)

        assert backend.normal_screen == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestCopyCheckReferenceRealArgon2:
    def test_2026_mismatch_then_match_and_2027_series_isolation(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        keys = keystrokes(
            "02",
            "2026",
            CAFE_UNDER_STARS,
            CAFE_UNDER_STARS,
            "cat",
            "24,9,10",
            "24,9,9",
            "cat",
            "24,9,9",
            "16,25,4",
            "",
        )

        screen, output, backend = _run_chart(capsys, keys)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}24,9,10\n"
            "Mismatch in March: expected 9, entered 10.\n"
            f"{COPY_CHECK_PROMPT}24,9,9\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2027: \n"
            "Epoch 2027    Orbital model 02\n"
            "January     16\n"
            "February    25\n"
            "March        4\n"
            f"{COPY_CHECK_PROMPT}24,9,9\n"
            "Mismatch in January: expected 16, entered 24.\n"
            "Mismatch in February: expected 25, entered 9.\n"
            "Mismatch in March: expected 4, entered 9.\n"
            f"{COPY_CHECK_PROMPT}16,25,4\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2028: \n"
        )
        assert screen.count(EPOCH_REMINDER) == 1
        assert "cat" not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []
        assert list(tmp_path.rglob("*")) == []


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
class TestCopyCheckAtTheTerminal:
    def test_2026_mismatch_then_match_in_pty(self, tmp_path: Path, parade_command: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            ("Constellation for epoch 2026: ", "cat"),
            (COPY_CHECK_PROMPT, "24,9,10"),
            (COPY_CHECK_PROMPT, "24,9,9"),
        ]

        with TerminalSession([*parade_command, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            shown = _type_entries(sess, entries)
            sess.wait_for(_shows_next("Constellation for epoch 2027: ", shown))
            sess.type("\r")
            status = sess.wait()
            lflag = sess.input_settings()[3]

        assert status == 0
        assert terminal.alternate_screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}24,9,10\n"
            "Mismatch in March: expected 9, entered 10.\n"
            f"{COPY_CHECK_PROMPT}24,9,9\n"
            f"{COPY_CHECK_PASSED}"
            "Constellation for epoch 2027: \n"
        )
        assert "cat" not in terminal.alternate_screen + terminal.normal_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.erasures == []
        assert_protected_requests(terminal.alternate_screen_requests, min_rechecks=10)
        assert terminal.normal_screen == SHELL
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert list(workspace.rglob("*")) == []

    def test_2026_mismatch_then_skip_in_pty(self, tmp_path: Path, parade_command: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            ("Constellation for epoch 2026: ", "cat"),
            (COPY_CHECK_PROMPT, "24,9,10"),
            (COPY_CHECK_PROMPT, ""),
        ]

        with TerminalSession([*parade_command, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            shown = _type_entries(sess, entries)
            sess.wait_for(_shows_next("Constellation for epoch 2027: ", shown))
            sess.type("\r")
            status = sess.wait()

        assert status == 0
        assert (
            f"{COPY_CHECK_PROMPT}24,9,10\n"
            "Mismatch in March: expected 9, entered 10.\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
        ) in terminal.alternate_screen
        assert COPY_CHECK_PASSED not in terminal.alternate_screen
        assert "cat" not in terminal.alternate_screen + terminal.normal_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []
