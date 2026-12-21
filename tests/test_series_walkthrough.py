"""Complete walkthrough of a reading series with damaged and missing marks (Issue #32).

Every reference session and POSIX pseudo-terminal walkthrough runs the real
2 GiB orbital model 02 calculation against the recorded inputs for
``café under stars`` in both NFC and NFD spellings. Documentation parity tests
compare the published walkthrough blocks in ``README.md`` directly against the
actual session and terminal output so the guide cannot drift from behavior.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from parade import observatory
from parade.cli import main
from parade.session import run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_DECOMPOSED

if sys.platform != "win32":
    from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal, termios

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

ROOT = Path(__file__).resolve().parent.parent
README_PATH = ROOT / "README.md"
SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
FEBRUARY_ERROR = "Cycle 2 (February) has no such day. Check the date on the ephemeris.\n"
CAFE_EXPECTED_UTF8 = bytes.fromhex("63 61 66 C3 A9 20 75 6E 64 65 72 20 73 74 61 72 73")

EXPECTED_TRANSCRIPT = (
    "Orbital model: 02\n"
    "Epoch: 2026\n"
    "Gravitational constant: \n"
    "Phases for epoch 2026: 24,?,9\n"
    "Phases for epoch 2027: 16,31\n"
    f"{FEBRUARY_ERROR}"
    "Phases for epoch 2027: -\n"
    "Phases for epoch 2028: 30,20,20\n"
    "Phases for epoch 2029: \n"
)
EXPECTED_RESULT_ROWS = (
    'Epoch 2026    "c?t"',
    "Epoch 2027    [missing]",
    'Epoch 2028    "a b"',
)
EXPECTED_RESULTS = "Observation results\n\n" + "".join(f"{row}\n" for row in EXPECTED_RESULT_ROWS) + RESULTS_FOOTER

_WALKTHROUGH_HEADING = "#### Walkthrough: damaged and missing marks"
_FENCED_TEXT_BLOCK = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
_OBSERVATION_CMD = r"(?:python\s+-m\s+parade|parade)\s+(?:observe|interpret|chart|read)\b"
_BAD_CMD_ARGS = re.compile(rf"{_OBSERVATION_CMD}[ \t]+[^\n\"'`#]+")
_BAD_CMD_ENV = re.compile(rf"\b[A-Z_][A-Z0-9_]*=[^\s]+[ \t]+{_OBSERVATION_CMD}")
_BAD_CMD_PIPE = re.compile(rf"\|[ \t]*{_OBSERVATION_CMD}")
_SUPERSEDED_FLAGS = (
    "--constant",
    "--constellation",
    "--body",
    "--phase",
    "--epoch",
    "--cycle",
    "--phrase",
    "--passphrase",
    "--secret",
)


def _walkthrough_section(readme: str) -> str:
    assert _WALKTHROUGH_HEADING in readme, f"Missing '{_WALKTHROUGH_HEADING}' section in README.md"
    after_heading = readme.split(_WALKTHROUGH_HEADING, 1)[1]
    next_heading = re.search(r"^#{2,4}\s", after_heading, re.MULTILINE)
    return after_heading[: next_heading.start()] if next_heading else after_heading


def _extract_walkthrough_blocks(readme: str) -> tuple[str, str]:
    section = _walkthrough_section(readme)
    blocks = _FENCED_TEXT_BLOCK.findall(section)
    assert len(blocks) == 2, f"Expected 2 fenced text blocks in walkthrough section, found {len(blocks)}"
    return blocks[0], blocks[1]


def _normalized_lines(text: str) -> list[str]:
    return [line.rstrip(" ") for line in text.splitlines()]


def _run_walkthrough_session(
    capsys: pytest.CaptureFixture[str], constant: str, keys: list[str] | None = None
) -> tuple[str, str, str, FakeTerminalBackend]:
    sequence = (
        keys
        if keys is not None
        else [*keystrokes("02", "2026", constant, "24,?,9", "16,31", "-", "30,20,20", ""), "x", "SPACE", "ENTER"]
    )
    backend = FakeTerminalBackend(keys=sequence)

    with ProtectedTerminal(backend) as terminal:
        run_read(terminal)

    captured = capsys.readouterr()
    return backend.screen, backend.visible_screen, captured.out + captured.err + backend.normal_screen, backend


@pytest.fixture
def real_derive_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, int]]:
    """Record every call while running the real, unpatched 2 GiB Argon2id derivation."""
    calls: list[tuple[bytes, int]] = []
    real_derive = observatory.derive_epoch_key

    def spy(normalized_constant_bytes: bytes, epoch: int, *, orbital_model: str | int = "02") -> bytes:
        calls.append((normalized_constant_bytes, epoch))
        return real_derive(normalized_constant_bytes, epoch, orbital_model=orbital_model)

    monkeypatch.setattr(observatory, "derive_epoch_key", spy)
    return calls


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


class TestSeriesWalkthroughSession:
    def test_invalid_2027_identifies_february_and_remains_at_2027_without_deriving(
        self, capsys: pytest.CaptureFixture[str], real_derive_spy: list[tuple[bytes, int]]
    ) -> None:
        backend = FakeTerminalBackend(keys=keystrokes("02", "2026", CAFE_UNDER_STARS, "24,?,9", "16,31"))

        with ProtectedTerminal(backend) as terminal, pytest.raises(EOFError):
            run_read(terminal)

        captured = capsys.readouterr()
        assert backend.screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,?,9\n"
            "Phases for epoch 2027: 16,31\n"
            f"{FEBRUARY_ERROR}"
            "Phases for epoch 2027: "
        )
        assert "February" in FEBRUARY_ERROR
        assert "16,31" not in FEBRUARY_ERROR
        assert "Observation results" not in backend.screen
        assert real_derive_spy == [(CAFE_EXPECTED_UTF8, 2026)]
        assert captured.out + captured.err + backend.normal_screen == ""

    @pytest.mark.parametrize(
        "constant",
        [
            pytest.param(CAFE_UNDER_STARS, id="nfc"),
            pytest.param(CAFE_UNDER_STARS_DECOMPOSED, id="nfd"),
        ],
    )
    def test_walkthrough_preserves_2026_skips_missing_2027_and_orders_three_results(
        self, capsys: pytest.CaptureFixture[str], real_derive_spy: list[tuple[bytes, int]], constant: str
    ) -> None:
        screen, visible, outside, backend = _run_walkthrough_session(capsys, constant)

        assert screen == EXPECTED_TRANSCRIPT + EXPECTED_RESULTS
        assert visible == EXPECTED_RESULTS
        assert visible.split("Observation results\n\n", 1)[1].removesuffix(RESULTS_FOOTER).splitlines() == list(
            EXPECTED_RESULT_ROWS
        )
        assert screen.count("Orbital model: ") == 1
        assert screen.count("Epoch: ") == 1
        assert screen.count("Gravitational constant: ") == 1
        assert real_derive_spy == [(CAFE_EXPECTED_UTF8, 2026), (CAFE_EXPECTED_UTF8, 2028)]
        assert list(backend.keys) == []
        assert outside == ""
        assert EPOCH_REMINDER not in screen
        assert CAFE_UNDER_STARS not in screen + outside
        assert CAFE_UNDER_STARS_DECOMPOSED not in screen + outside

    def test_walkthrough_cli_exits_cleanly_and_restores_terminal(self, capsys: pytest.CaptureFixture[str]) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,?,9", "16,31", "-", "30,20,20", ""), "ENTER"]
        backend = FakeTerminalBackend(keys=keys)

        status = main(["read"], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status == 0
        assert backend.screen == EXPECTED_TRANSCRIPT + EXPECTED_RESULTS
        assert backend.visible_screen == EXPECTED_RESULTS
        assert (captured.out, captured.err, backend.normal_screen) == ("", "", "")
        assert not backend.on_alternate_screen
        assert not backend.input_hidden
        assert CAFE_UNDER_STARS not in backend.screen


@posix_only
class TestSeriesWalkthroughAtTheTerminal:
    def test_complete_walkthrough_in_real_pty_matches_readme(self, tmp_path: Path, parade: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        readme_transcript, readme_results = _extract_walkthrough_blocks(README_PATH.read_text(encoding="utf-8"))

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(
                session,
                [
                    ("Orbital model: ", "02"),
                    ("Epoch: ", "2026"),
                    ("Gravitational constant: ", CAFE_UNDER_STARS),
                    ("Phases for epoch 2026: ", "24,?,9"),
                    ("Phases for epoch 2027: ", "16,31"),
                ],
            )
            session.wait_for(_shows_next(f"{FEBRUARY_ERROR}Phases for epoch 2027: ", shown))
            assert "Observation results" not in terminal.alternate_screen
            shown = len(terminal.alternate_screen)
            session.type("-\r")
            session.wait_for(_shows_next("Phases for epoch 2028: ", shown))
            shown = len(terminal.alternate_screen)
            session.type("30,20,20\r")
            session.wait_for(_shows_next("Phases for epoch 2029: ", shown))
            assert "Observation results" not in terminal.alternate_screen
            transcript = terminal.alternate_screen
            shown = len(transcript)
            session.type("\r")
            session.wait_for(_shows_next(RESULTS_FOOTER, shown))
            results_screen = terminal.visible_alternate_screen
            assert terminal.on_alternate_screen
            assert results_screen == EXPECTED_RESULTS
            queries_before = terminal.alternate_screen_requests.count(QUERY)
            session.type("x ")
            session.wait_for(lambda state: state.alternate_screen_requests.count(QUERY) >= queries_before + 2)
            assert terminal.on_alternate_screen
            assert terminal.visible_alternate_screen == EXPECTED_RESULTS
            assert terminal.normal_screen == SHELL
            session.type("\r")
            status = session.wait()
            lflag = session.input_settings()[3]

        assert status == 0
        assert terminal.alternate_screen == EXPECTED_TRANSCRIPT + EXPECTED_RESULTS
        assert _normalized_lines(transcript) == _normalized_lines(readme_transcript)
        assert _normalized_lines(results_screen) == _normalized_lines(readme_results)
        assert terminal.erasures == [True]
        requests = terminal.alternate_screen_requests
        assert requests == [ENTER, QUERY, *[QUERY] * (len(requests) - 3), LEAVE]
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert terminal.normal_screen == SHELL
        for leaked in (CAFE_UNDER_STARS, "c?t", "[missing]", "a b", "Observation results"):
            assert leaked not in terminal.normal_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert EPOCH_REMINDER not in terminal.alternate_screen
        assert list(workspace.rglob("*")) == []


class TestReadmeWalkthroughParity:
    def test_readme_walkthrough_blocks_match_actual_session_output(self, capsys: pytest.CaptureFixture[str]) -> None:
        readme_transcript, readme_results = _extract_walkthrough_blocks(README_PATH.read_text(encoding="utf-8"))

        screen, visible, outside, _ = _run_walkthrough_session(capsys, CAFE_UNDER_STARS)

        actual_transcript = screen.removesuffix(visible)
        assert _normalized_lines(readme_transcript) == _normalized_lines(actual_transcript)
        assert _normalized_lines(readme_results) == _normalized_lines(visible)
        assert outside == ""

    def test_readme_walkthrough_documents_markers_retry_and_scroll_keys(self) -> None:
        section = _walkthrough_section(README_PATH.read_text(encoding="utf-8"))

        for required in (
            "`café under stars`",
            "`02`",
            "`2026`",
            "`24,?,9`",
            "`16,31`",
            "`-`",
            "`30,20,20`",
            "`?`",
            "`Up`",
            "`Down`",
            "`j`",
            "`k`",
            "`Page Up`",
            "`Page Down`",
            "`Space`",
            "`Home`",
            "`End`",
            "Enter",
        ):
            assert required in section, f"Walkthrough section missing {required!r}"

    def test_readme_contains_no_superseded_cli_private_value_invocations(self) -> None:
        readme = README_PATH.read_text(encoding="utf-8")

        assert _BAD_CMD_ARGS.findall(readme) == []
        assert _BAD_CMD_ENV.findall(readme) == []
        assert _BAD_CMD_PIPE.findall(readme) == []
        lowered = readme.lower()
        assert [flag for flag in _SUPERSEDED_FLAGS if flag in lowered] == []
