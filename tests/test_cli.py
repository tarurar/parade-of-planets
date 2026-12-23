"""Launching the observatory through the installed command and the module."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

import pytest

from parade import observatory
from parade.cli import main
from parade.terminal import WindowsTerminalBackend
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, FakeKernel32
from tests.fake_terminal import FakeTerminalBackend, keystrokes

SENTINEL = "fictional-sentinel-phrase-42"
ALTERNATE_SCREEN_REQUIRED = "Alternate screen required. Run this command in a terminal that supports it.\n"
HIDDEN_INPUT_REQUIRED = "Hidden input required. Run this command in a terminal that can hide input.\n"
OBSERVATION_CANCELLED = "Observation cancelled.\n"
FIRST_PROMPT = "Orbital model: "
EPOCH_REMINDER = "Use a different epoch for each new constellation observed with the same gravitational constant.\n"
COMMANDS = ["observe", "interpret", "chart", "read"]
# What each observation command shows before its first prompt: new observations open with the reminder.
OPENING = {"observe": EPOCH_REMINDER, "interpret": "", "chart": EPOCH_REMINDER, "read": ""}
HELP_FLAGS = ["-h", "--help"]

HELP_INVOCATIONS = [[flag] for flag in HELP_FLAGS] + [[command, flag] for command in COMMANDS for flag in HELP_FLAGS]

FAILED_LAUNCHES = [
    [SENTINEL],
    [SENTINEL, "--help"],
    ["--help", SENTINEL],
    ["--constant", SENTINEL],
    ["-g", SENTINEL],
    ["--constellation", SENTINEL],
    [f"--secret={SENTINEL}"],
    [f"--unknown-flag={SENTINEL}"],
    ["observe", "--constant", SENTINEL],
    ["observe", "-g", SENTINEL],
    ["observe", "--body", SENTINEL],
    ["interpret", f"--unknown-flag={SENTINEL}"],
    ["interpret", "--phase", SENTINEL],
    ["chart", "--constellation", SENTINEL],
    ["chart", "-n", SENTINEL],
    ["chart", "-h", SENTINEL],
    ["read", "-g", SENTINEL],
    ["read", "--phases", SENTINEL],
    ["read", "--constant", SENTINEL, "--help"],
    ["observe", SENTINEL],
    ["observe", "chart"],
]


@dataclass(frozen=True)
class Launch:
    returncode: int
    stdout: str
    stderr: str
    written: bytes


def _installed_parade() -> list[str]:
    script = shutil.which("parade", path=sysconfig.get_path("scripts"))
    if script is None:
        pytest.fail("The installed parade command is missing. Install the package before testing.")
    return [script]


def _module_parade() -> list[str]:
    return [sys.executable, "-m", "parade"]


ENTRY_POINTS = {"installed": _installed_parade, "module": _module_parade}


def _written_files(directory: Path) -> bytes:
    return b"".join(path.read_bytes() for path in sorted(directory.rglob("*")) if path.is_file())


def closed_pipe() -> int:
    """The writing end of a pipe that nobody reads any more."""
    reading, writing = os.pipe()
    os.close(reading)
    return writing


def _launch(entry_point: str, arguments: list[str], workspace: Path, stdin: str | None = None) -> Launch:
    workspace.mkdir(parents=True, exist_ok=True)
    environment = {
        **os.environ,
        "HOME": str(workspace),
        "USERPROFILE": str(workspace),
        "TMPDIR": str(workspace),
        "XDG_CACHE_HOME": str(workspace),
        "XDG_STATE_HOME": str(workspace),
        "XDG_DATA_HOME": str(workspace),
    }
    completed = subprocess.run(
        [*ENTRY_POINTS[entry_point](), *arguments],
        cwd=workspace,
        env=environment,
        input=stdin,
        stdin=None if stdin is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return Launch(completed.returncode, completed.stdout, completed.stderr, _written_files(workspace))


@pytest.fixture(params=list(ENTRY_POINTS))
def entry_point(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def _rejected_tokens(arguments: list[str]) -> list[str]:
    accepted = {*COMMANDS, *HELP_FLAGS}
    return [token for token in arguments if token not in accepted]


class TestHelp:
    @pytest.mark.parametrize("flag", HELP_FLAGS)
    def test_overview_lists_every_observation_command(self, entry_point, tmp_path, flag):
        launch = _launch(entry_point, [flag], tmp_path)

        assert launch.returncode == 0
        assert launch.stderr == ""
        assert launch.stdout.startswith("usage: parade <command>\n")
        for command in COMMANDS:
            assert re.search(rf"^  {command} ", launch.stdout, re.MULTILINE)

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("flag", HELP_FLAGS)
    def test_command_help_names_its_command(self, entry_point, tmp_path, command, flag):
        launch = _launch(entry_point, [command, flag], tmp_path)

        assert launch.returncode == 0
        assert launch.stderr == ""
        assert launch.stdout.startswith(f"usage: parade {command}\n")

    @pytest.mark.parametrize("arguments", HELP_INVOCATIONS)
    def test_help_uses_observatory_vocabulary(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        text = " ".join(launch.stdout.lower().split())
        for term in ("orbital model", "epoch", "gravitational constant", "protected terminal session"):
            assert term in text

    @pytest.mark.parametrize("arguments", HELP_INVOCATIONS)
    def test_help_offers_no_option_for_private_entries(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        options = set(re.findall(r"(?<![\w-])--?[a-z][\w-]*", launch.stdout))
        assert options == {"-h", "--help"}

    @pytest.mark.parametrize("arguments", [["--help"], ["read", "--help"]], ids=["overview", "command"])
    def test_closed_output_pipe_is_reported_without_details(self, entry_point, tmp_path, arguments):
        stdout = closed_pipe()
        try:
            completed = subprocess.run(
                [*ENTRY_POINTS[entry_point](), *arguments],
                cwd=tmp_path,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.PIPE,
                text=True,
                timeout=60,
                check=False,
            )
        finally:
            os.close(stdout)

        assert completed.returncode == 1
        assert completed.stderr == "Unexpected failure. The observatory stopped.\n"

    def test_closed_stdout_fd_after_startup_exits_without_shutdown_error(self, tmp_path):
        script = "import os, sys; from parade.cli import main; os.close(1); sys.exit(main(['--help']))"

        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

        assert completed.returncode == 1
        assert completed.stderr == "Unexpected failure. The observatory stopped.\n"

    def test_interrupted_or_absent_stderr_returns_status_without_traceback(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stderr", None)
        assert main([]) == 2
        assert capsys.readouterr().out == ""

        class _InterruptedStderr:
            def write(self, text: str) -> int:
                raise KeyboardInterrupt

        monkeypatch.setattr(sys, "stderr", _InterruptedStderr())
        assert main([]) == 2


class TestFailedLaunch:
    @pytest.mark.parametrize("arguments", [[], *FAILED_LAUNCHES])
    def test_explains_briefly_on_standard_error(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        assert launch.returncode != 0
        assert launch.stdout == ""
        assert launch.stderr.endswith("\n")
        assert launch.stderr.count("\n") == 1
        assert 0 < len(launch.stderr) <= 160
        assert "Traceback" not in launch.stderr

    @pytest.mark.parametrize("arguments", FAILED_LAUNCHES)
    def test_never_repeats_a_rejected_argument(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        for token in _rejected_tokens(arguments):
            assert token not in launch.stdout
            assert token not in launch.stderr
        assert SENTINEL not in launch.stdout + launch.stderr
        assert SENTINEL.encode() not in launch.written

    @pytest.mark.parametrize("command", COMMANDS)
    def test_observation_ignores_redirected_input(self, entry_point, tmp_path, command):
        launch = _launch(entry_point, [command], tmp_path, stdin=f"{SENTINEL}\n")

        assert launch.returncode != 0
        assert launch.stdout == ""
        assert launch.stderr.count("\n") == 1
        assert SENTINEL not in launch.stderr
        assert SENTINEL.encode() not in launch.written


@pytest.fixture
def broken_argon2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a mandatory dependency fail on import in every process the test launches."""
    modules = tmp_path / "broken"
    modules.mkdir()
    (modules / "_argon2_cffi_bindings.py").write_text(f"raise ImportError({SENTINEL!r})\n")
    monkeypatch.setenv("PYTHONPATH", str(modules))


@pytest.mark.usefixtures("broken_argon2")
class TestBrokenDependency:
    @pytest.mark.parametrize(
        ("arguments", "usage"),
        [
            (["--help"], "usage: parade <command>\n"),
            *(([name, "--help"], f"usage: parade {name}\n") for name in COMMANDS),
        ],
    )
    def test_help_still_works(self, entry_point, tmp_path, arguments, usage):
        launch = _launch(entry_point, arguments, tmp_path / "observer")

        assert (launch.returncode, launch.stderr) == (0, "")
        assert launch.stdout.startswith(usage)

    @pytest.mark.parametrize(
        ("arguments", "diagnostic"),
        [
            (
                ["--constant", SENTINEL],
                "Unknown command or option. Run 'parade --help' to see the observation commands.\n",
            ),
            (
                ["observe", SENTINEL],
                "Observation commands take no arguments. "
                "The observatory asks for each entry in a protected terminal session.\n",
            ),
        ],
    )
    def test_rejected_arguments_are_explained_as_usual(self, entry_point, tmp_path, arguments, diagnostic):
        launch = _launch(entry_point, arguments, tmp_path / "observer")

        assert (launch.returncode, launch.stdout, launch.stderr) == (2, "", diagnostic)

    @pytest.mark.parametrize("command", COMMANDS)
    def test_observation_stops_without_a_traceback(self, entry_point, tmp_path, command):
        launch = _launch(entry_point, [command], tmp_path / "observer")

        assert (launch.returncode, launch.stdout) == (1, "")
        assert launch.stderr == "Unexpected failure. The observatory stopped.\n"


class TestEntryPointsAgree:
    @pytest.mark.parametrize("arguments", [[], *HELP_INVOCATIONS, *FAILED_LAUNCHES, *[[c] for c in COMMANDS]])
    def test_installed_command_and_module_behave_alike(self, tmp_path, arguments):
        installed = _launch("installed", arguments, tmp_path / "installed")
        module = _launch("module", arguments, tmp_path / "module")

        assert (installed.returncode, installed.stdout, installed.stderr) == (
            module.returncode,
            module.stdout,
            module.stderr,
        )


class TestTerminalProtections:
    @pytest.mark.parametrize("command", COMMANDS)
    def test_unconfirmed_alternate_screen_stops_before_the_observation(self, capsys, command):
        backend = FakeTerminalBackend(confirms=False)

        status = main([command], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status != 0
        assert captured.out == ""
        assert captured.err == ALTERNATE_SCREEN_REQUIRED
        assert not backend.on_alternate_screen

    @pytest.mark.parametrize("command", COMMANDS)
    def test_observation_prompts_on_the_confirmed_alternate_screen(self, capsys, command):
        backend = FakeTerminalBackend(confirms=True)

        status = main([command], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status == 130
        assert backend.screen == OPENING[command] + FIRST_PROMPT
        assert captured.out == ""
        assert captured.err == OBSERVATION_CANCELLED
        assert not backend.on_alternate_screen
        assert not backend.input_hidden

    @pytest.mark.parametrize("command", COMMANDS)
    def test_unavailable_hidden_input_stops_before_the_observation(self, capsys, command):
        backend = FakeTerminalBackend(hides_input=False)

        status = main([command], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status != 0
        assert captured.out == ""
        assert captured.err == HIDDEN_INPUT_REQUIRED
        assert not backend.on_alternate_screen

    @pytest.mark.parametrize("command", COMMANDS)
    def test_missing_protections_report_the_alternate_screen(self, capsys, command):
        backend = FakeTerminalBackend(confirms=False, hides_input=False)

        status = main([command], terminal=lambda: backend)

        assert status != 0
        assert capsys.readouterr().err == ALTERNATE_SCREEN_REQUIRED

    @pytest.mark.parametrize("arguments", [[], *HELP_INVOCATIONS, *FAILED_LAUNCHES])
    def test_help_and_failed_launches_leave_the_terminal_alone(self, capsys, arguments):
        backend = FakeTerminalBackend()

        main(arguments, terminal=lambda: backend)

        assert backend.requests == []


class _FailingStream:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def write(self, text: str) -> int:
        raise self._error

    def flush(self) -> None:
        pass


class TestUnexpectedFailure:
    def test_reports_failure_without_exception_details(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _FailingStream(RuntimeError(SENTINEL)))

        status = main(["--help"])

        stderr = capsys.readouterr().err
        assert status != 0
        assert stderr.count("\n") == 1
        assert SENTINEL not in stderr
        assert "RuntimeError" not in stderr
        assert "Traceback" not in stderr

    def test_reports_cancellation_without_traceback(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _FailingStream(KeyboardInterrupt()))

        status = main(["--help"])

        stderr = capsys.readouterr().err
        assert status != 0
        assert stderr.count("\n") == 1
        assert "Traceback" not in stderr
        assert "KeyboardInterrupt" not in stderr

    def test_reads_the_process_arguments_by_default(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["parade", "--constant", SENTINEL])

        status = main()

        captured = capsys.readouterr()
        assert status == 2
        assert captured.err == "Unknown command or option. Run 'parade --help' to see the observation commands.\n"
        assert SENTINEL not in captured.out + captured.err

    def test_reads_help_argument_from_process_argv_by_default(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["parade", "--help"])

        status = main()

        captured = capsys.readouterr()
        assert status == 0
        assert "usage: parade <command>" in captured.out
        assert captured.err == ""


_PORTABLE_CONSTANT = "café under stars"
_PORTABLE_EPOCH_KEY = bytes.fromhex("10c59c0da91774b636164253553344f11f56ea1a7290ae7ec61891097a87c484")
_PORTABLE_PRIVATE_ENV = {
    name: f"{SENTINEL} {name}"
    for name in (
        "PARADE_CONSTANT",
        "PARADE_GRAVITATIONAL_CONSTANT",
        "GRAVITATIONAL_CONSTANT",
        "PARADE_CONSTELLATION",
        "PARADE_BODY",
        "PARADE_PHASES",
        "PARADE_SECRET",
    )
}
_PORTABLE_PRIVATE_FILES = {
    ".parade": f"constant={SENTINEL}\n",
    ".env": f"PARADE_CONSTANT={SENTINEL}\n",
    "constant.txt": f"{SENTINEL}\n",
    ".config/parade/constant": f"{SENTINEL}\n",
}
_PORTABLE_SESSION_INPUTS: dict[str, tuple[list[str], str]] = {
    "observe": ([*keystrokes("02", "2026", "1", _PORTABLE_CONSTANT, _PORTABLE_CONSTANT, "c"), "ENTER"], "Phase 24"),
    "interpret": ([*keystrokes("02", "2026", "3", _PORTABLE_CONSTANT, "9"), "ENTER"], '"t"'),
    "chart": (keystrokes("02", "2026", _PORTABLE_CONSTANT, _PORTABLE_CONSTANT, "cat", "", ""), "January     24"),
    "read": ([*keystrokes("02", "2026", _PORTABLE_CONSTANT, "24,9,9", ""), "ENTER"], '"cat"'),
}


def _plant_private_workspace(workspace: Path) -> dict[str, bytes]:
    planted: dict[str, bytes] = {}
    for relative, content in _PORTABLE_PRIVATE_FILES.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = content.encode("utf-8")
        path.write_bytes(raw)
        planted[relative] = raw
    return planted


def _workspace_snapshot(workspace: Path) -> dict[str, bytes]:
    return {
        path.relative_to(workspace).as_posix(): path.read_bytes()
        for path in sorted(workspace.rglob("*"))
        if path.is_file()
    }


class TestPortablePrivacyAndLogs:
    """Cross-platform privacy checks (env vars, planted files, logs) that run on Linux, macOS and Windows."""

    @pytest.mark.parametrize("command", COMMANDS)
    def test_ignores_private_environment_and_files_and_logs_nothing(
        self, tmp_path: Path, capsys, caplog, monkeypatch, command: str
    ):
        planted = _plant_private_workspace(tmp_path)
        monkeypatch.chdir(tmp_path)
        for name, value in _PORTABLE_PRIVATE_ENV.items():
            monkeypatch.setenv(name, value)
        seen_constants: list[bytes] = []

        def fake_epoch_key(normalized_constant: bytes, epoch: int, **kwargs: object) -> bytes:
            seen_constants.append(normalized_constant)
            return _PORTABLE_EPOCH_KEY

        monkeypatch.setattr(observatory, "derive_epoch_key", fake_epoch_key)
        keys, expected_result = _PORTABLE_SESSION_INPUTS[command]
        backend = FakeTerminalBackend(keys=keys)

        with caplog.at_level(logging.DEBUG):
            status = main([command], terminal=lambda: backend)

        captured = capsys.readouterr()
        leaked = captured.out + captured.err + backend.normal_screen + caplog.text
        assert status == 0
        assert seen_constants == [_PORTABLE_CONSTANT.encode("utf-8")]
        assert expected_result in backend.screen
        assert _PORTABLE_CONSTANT not in backend.screen + leaked
        assert SENTINEL not in backend.screen + leaked
        assert captured.out == ""
        assert captured.err == ""
        assert backend.normal_screen == ""
        assert caplog.text == ""
        assert _workspace_snapshot(tmp_path) == planted

    def test_windows_backend_ignores_private_environment_and_files_and_logs_nothing(
        self, tmp_path: Path, capsys, caplog, monkeypatch
    ):
        planted = _plant_private_workspace(tmp_path)
        monkeypatch.chdir(tmp_path)
        for name, value in _PORTABLE_PRIVATE_ENV.items():
            monkeypatch.setenv(name, value)
        seen_constants: list[bytes] = []

        def fake_epoch_key(normalized_constant: bytes, epoch: int, **kwargs: object) -> bytes:
            seen_constants.append(normalized_constant)
            return _PORTABLE_EPOCH_KEY

        monkeypatch.setattr(observatory, "derive_epoch_key", fake_epoch_key)
        console = FakeKernel32(typed=f"02\r2026\r{_PORTABLE_CONSTANT}\r24,9,9\r\r\r")

        with caplog.at_level(logging.DEBUG):
            status = main(["read"], terminal=lambda: WindowsTerminalBackend(console))

        captured = capsys.readouterr()
        alt_text = "".join(buffer.text for buffer in console.created_buffers)
        alt_transcript = "".join(buffer.transcript for buffer in console.created_buffers)
        leaked = captured.out + captured.err + console.original_buffer.transcript + caplog.text
        assert status == 0
        assert seen_constants == [_PORTABLE_CONSTANT.encode("utf-8")]
        assert 'Epoch 2026    "cat"' in alt_text
        assert "Gravitational constant: \n" in alt_transcript
        assert _PORTABLE_CONSTANT not in alt_transcript + leaked
        assert "cafe\u0301 under stars" not in alt_transcript + leaked
        assert SENTINEL not in alt_transcript + leaked
        assert captured.out == ""
        assert captured.err == ""
        assert console.original_buffer.transcript == ""
        assert caplog.text == ""
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert _workspace_snapshot(tmp_path) == planted
