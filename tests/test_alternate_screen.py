"""Observation commands in a real pseudo-terminal start only on a confirmed alternate screen."""

from __future__ import annotations

import shutil
import sys
import sysconfig

import pytest

from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal, run_in_terminal
from tests.test_cli import ALTERNATE_SCREEN_REQUIRED, COMMANDS, ENTRY_POINTS, HELP_INVOCATIONS, SESSION_UNAVAILABLE

SHELL = "observer@fictional-observatory:~$ "
SENTINEL = "fictional-sentinel-phrase-42"
UNCONFIRMED_MODES = ["ignored", "unrecognized", "silent"]


def _parade(*arguments: str) -> list[str]:
    return [sys.executable, "-m", "parade", *arguments]


def _installed_parade_print() -> str:
    script = shutil.which("parade-print", path=sysconfig.get_path("scripts"))
    if script is None:
        pytest.fail("The installed parade-print command is missing. Install the package before testing.")
    return script


class TestConfirmedAlternateScreen:
    @pytest.mark.parametrize("command", COMMANDS)
    def test_session_starts_after_confirmation_and_restores_the_screen(self, tmp_path, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        status = run_in_terminal(_parade(command), terminal, cwd=tmp_path)

        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen == ""
        assert terminal.normal_screen == SHELL + SESSION_UNAVAILABLE
        assert status != 0


class TestRefusedAlternateScreen:
    @pytest.mark.parametrize("mode", UNCONFIRMED_MODES)
    @pytest.mark.parametrize("command", COMMANDS)
    def test_unconfirmed_switch_stops_before_any_prompt(self, tmp_path, command, mode):
        terminal = VirtualTerminal(mode, normal_screen=SHELL)

        status = run_in_terminal(_parade(command), terminal, cwd=tmp_path)

        assert status != 0
        assert terminal.normal_screen == SHELL + ALTERNATE_SCREEN_REQUIRED
        assert terminal.alternate_screen == ""
        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]

    @pytest.mark.parametrize("command", COMMANDS)
    def test_redirected_output_is_refused_without_writing_to_it(self, tmp_path, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        output = tmp_path / "observation.txt"

        status = run_in_terminal(_parade(command), terminal, cwd=tmp_path, stdout=output)

        assert status != 0
        assert output.read_bytes() == b""
        assert terminal.normal_screen == SHELL + ALTERNATE_SCREEN_REQUIRED
        assert terminal.alternate_screen_requests == []

    @pytest.mark.parametrize("command", COMMANDS)
    def test_redirected_input_is_refused_without_switching(self, tmp_path, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        status = run_in_terminal(_parade(command), terminal, cwd=tmp_path, stdin=f"{SENTINEL}\n".encode())

        assert status != 0
        assert terminal.normal_screen == SHELL + ALTERNATE_SCREEN_REQUIRED
        assert terminal.alternate_screen_requests == []


class TestCancellation:
    def test_cancelling_while_awaiting_confirmation_restores_the_screen(self, tmp_path):
        terminal = VirtualTerminal("silent", normal_screen=SHELL)

        with TerminalSession(_parade("observe"), terminal, cwd=tmp_path) as session:
            session.wait_for(lambda shown: QUERY in shown.alternate_screen_requests)
            session.type("\x03")
            status = session.wait()

        assert status == 130
        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert terminal.normal_screen == SHELL + "Observation cancelled.\n"


class TestExemptions:
    @pytest.mark.parametrize("arguments", HELP_INVOCATIONS)
    def test_help_needs_no_alternate_screen(self, tmp_path, arguments):
        terminal = VirtualTerminal("unrecognized", normal_screen=SHELL)

        status = run_in_terminal(_parade(*arguments), terminal, cwd=tmp_path)

        assert status == 0
        assert terminal.alternate_screen_requests == []
        assert terminal.normal_screen.startswith(SHELL + "usage: parade")

    def test_blank_printing_needs_no_alternate_screen(self, tmp_path):
        terminal = VirtualTerminal("unrecognized", normal_screen=SHELL)
        output = tmp_path / "ephemeris.pdf"
        arguments = ["--start", "2026", "--years", "1", "--output", str(output)]

        status = run_in_terminal([_installed_parade_print(), *arguments], terminal, cwd=tmp_path)

        assert status == 0
        assert terminal.alternate_screen_requests == []
        assert output.read_bytes().startswith(b"%PDF")


class TestEntryPointsAgree:
    @pytest.mark.parametrize("mode", ["supported", "ignored"])
    def test_installed_command_and_module_check_the_screen_alike(self, tmp_path, mode):
        installed = VirtualTerminal(mode, normal_screen=SHELL)
        module = VirtualTerminal(mode, normal_screen=SHELL)

        installed_status = run_in_terminal([*ENTRY_POINTS["installed"](), "observe"], installed, cwd=tmp_path)
        module_status = run_in_terminal([*ENTRY_POINTS["module"](), "observe"], module, cwd=tmp_path)

        assert installed_status == module_status
        assert installed.alternate_screen_requests == module.alternate_screen_requests
        assert installed.normal_screen == module.normal_screen
