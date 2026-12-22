import io
import os
import shutil
import subprocess
import sys
import sysconfig

import pytest

from parade.print import renderer as print_renderer
from parade.print.cli import _default_filename, main
from tests.ephemeris_halves import BOTTOM, TOP, assert_heading, assert_planetary_arc, half_of
from tests.pdf_layout import read_pages
from tests.test_cli import closed_pipe

_COUNT_ERROR = "Epoch count must be at least 1."
_RANGE_ERROR = "First and last epochs must be between 0001 and 9999."
_INVALID_ARGS_ERROR = "Invalid printing arguments. Run 'parade-print --help' to see the options."
_RENDER_FAILED_ERROR = "Unable to write the ephemeris PDF."
_OUTPUT_FAILED_ERROR = "Unable to write to standard output."
_PRINT_DEP_ERROR = (
    "Printing requires the optional print dependency. Install with: pip install 'parade-of-planets[print]'."
)
_SENTINEL = "fictional-sentinel-42"

_REJECTED_RANGES = [
    pytest.param("2026", "0", _COUNT_ERROR, id="zero-count"),
    pytest.param("2026", "-1", _COUNT_ERROR, id="negative-count"),
    pytest.param("0", "1", _RANGE_ERROR, id="start-before-0001"),
    pytest.param("10000", "1", _RANGE_ERROR, id="start-after-9999"),
    pytest.param("9999", "2", _RANGE_ERROR, id="last-after-9999"),
]

_ACCEPTED_RANGES = [
    pytest.param("1", "1", "parade_1_1y.pdf", id="single-0001"),
    pytest.param("9999", "1", "parade_9999_1y.pdf", id="single-9999"),
    pytest.param("9998", "2", "parade_9998_2y.pdf", id="9998-through-9999"),
]


class TestDefaultFilename:
    def test_basic(self):
        assert _default_filename(2026, 6) == "parade_2026_6y.pdf"

    def test_single_year(self):
        assert _default_filename(2026, 1) == "parade_2026_1y.pdf"

    def test_large_count(self):
        assert _default_filename(2030, 12) == "parade_2030_12y.pdf"


class TestPrintCli:
    def test_generates_pdf_with_default_name(self, capsys, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        main(["--start", "2026", "--years", "2"])
        captured = capsys.readouterr()
        expected = "parade_2026_2y.pdf"
        assert expected in captured.out
        assert (tmp_path / expected).exists()

    def test_generates_pdf_with_custom_output(self, capsys, tmp_path):
        output = str(tmp_path / "custom.pdf")
        main(["--start", "2026", "--years", "2", "--output", output])
        assert os.path.exists(output)

    @pytest.mark.parametrize(("start", "years", "message"), _REJECTED_RANGES)
    def test_rejects_range_without_default_output(self, capsys, tmp_path, monkeypatch, start, years, message):
        monkeypatch.chdir(tmp_path)

        with pytest.raises(SystemExit) as excinfo:
            main(["--start", start, "--years", years])

        captured = capsys.readouterr()
        assert excinfo.value.code != 0
        assert captured.err.strip() == message
        assert captured.out == ""
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(("start", "years", "message"), _REJECTED_RANGES)
    def test_rejects_range_without_custom_output(self, capsys, tmp_path, start, years, message):
        output = tmp_path / "custom.pdf"

        with pytest.raises(SystemExit) as excinfo:
            main(["--start", start, "--years", years, "--output", str(output)])

        captured = capsys.readouterr()
        assert excinfo.value.code != 0
        assert captured.err.strip() == message
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(("start", "years", "expected"), _ACCEPTED_RANGES)
    def test_accepts_boundary_range_with_default_output(self, capsys, tmp_path, monkeypatch, start, years, expected):
        monkeypatch.chdir(tmp_path)

        main(["--start", start, "--years", years])

        captured = capsys.readouterr()
        assert captured.out.strip() == expected
        assert captured.err == ""
        assert [entry.name for entry in tmp_path.iterdir()] == [expected]

    def test_missing_start_exits(self):
        with pytest.raises(SystemExit):
            main(["--years", "2"])

    def test_missing_years_exits(self):
        with pytest.raises(SystemExit):
            main(["--start", "2026"])

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(["--start", "2026", "--years", "2", "--constant", _SENTINEL], id="obsolete-constant"),
            pytest.param(["--start", "2026", "--years", "2", "-g", _SENTINEL], id="obsolete-short-constant"),
            pytest.param(["--start", "2026", "--years", "2", f"--constellation={_SENTINEL}"], id="obsolete-eq"),
            pytest.param(["--start", _SENTINEL, "--years", "2"], id="non-numeric-start"),
            pytest.param(["--start", "2026", "--years", _SENTINEL], id="non-numeric-years"),
            pytest.param(["--start", "2026", "--years", "2", _SENTINEL], id="extra-positional"),
        ],
    )
    def test_rejects_invalid_arguments_without_echoing_private_text(self, capsys, tmp_path, monkeypatch, argv):
        monkeypatch.chdir(tmp_path)

        with pytest.raises(SystemExit) as excinfo:
            main(argv)

        captured = capsys.readouterr()
        assert excinfo.value.code == 2
        assert captured.out == ""
        assert captured.err == f"{_INVALID_ARGS_ERROR}\n"
        assert _SENTINEL not in captured.out + captured.err
        assert "--constant" not in captured.err
        assert list(tmp_path.iterdir()) == []

    def test_reports_renderer_failure_without_traceback_or_details(self, capsys, tmp_path, monkeypatch):
        def failing_render(start: int, years: int, output: str) -> None:
            raise OSError(_SENTINEL)

        monkeypatch.setattr(print_renderer, "render_ephemeris_pdf", failing_render)

        with pytest.raises(SystemExit) as excinfo:
            main(["--start", "2026", "--years", "2", "--output", str(tmp_path / "out.pdf")])

        captured = capsys.readouterr()
        assert excinfo.value.code == 1
        assert captured.out == ""
        assert captured.err == f"{_RENDER_FAILED_ERROR}\n"
        assert _SENTINEL not in captured.out + captured.err
        assert "Traceback" not in captured.err

    def test_help_works_without_reportlab_installed(self, tmp_path):
        result = _run_without_reportlab(tmp_path, ["--help"])

        assert result.returncode == 0
        assert "parade-print" in result.stdout
        assert result.stderr == ""

    def test_missing_reportlab_reports_safe_install_diagnostic(self, tmp_path):
        result = _run_with_reportlab_failure(tmp_path, ["--start", "2026", "--years", "1"], "ModuleNotFoundError")

        assert result.returncode == 1
        assert result.stdout == ""
        assert result.stderr == f"{_PRINT_DEP_ERROR}\n"
        assert "Traceback" not in result.stderr

    @pytest.mark.parametrize("error_name", ["ImportError", "OSError"])
    def test_broken_renderer_import_reports_safe_diagnostic(self, tmp_path, error_name):
        result = _run_with_reportlab_failure(tmp_path, ["--start", "2026", "--years", "1"], error_name)

        assert result.returncode == 1
        assert result.stdout == ""
        assert result.stderr == f"{_RENDER_FAILED_ERROR}\n"
        assert _SENTINEL not in result.stdout + result.stderr
        assert "Traceback" not in result.stderr


def _run_without_reportlab(cwd, argv: list[str]) -> subprocess.CompletedProcess[str]:
    return _run_with_reportlab_failure(cwd, argv, "ModuleNotFoundError")


def _run_with_reportlab_failure(cwd, argv: list[str], error_name: str) -> subprocess.CompletedProcess[str]:
    script = (
        "import sys\n"
        "class _BlockReportlab:\n"
        "    def find_spec(self, name, *args):\n"
        "        if name.startswith('reportlab'):\n"
        f"            raise {error_name}({_SENTINEL!r})\n"
        "sys.meta_path.insert(0, _BlockReportlab())\n"
        "from parade.print.cli import main\n"
        f"main({argv!r})\n"
    )
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def _installed_command() -> list[str]:
    script = shutil.which("parade-print", path=sysconfig.get_path("scripts"))
    assert script is not None, "parade-print is not installed in this environment"
    return [script]


_ENTRY_POINTS = [
    pytest.param(_installed_command, id="parade-print"),
    pytest.param(lambda: [sys.executable, "-m", "parade.print.cli"], id="python-m"),
]


class TestPrintEntryPoints:
    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    def test_identifies_each_occupied_half(self, tmp_path, command):
        result = subprocess.run(
            [*command(), "--start", "1", "--years", "3"],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        first, second = read_pages(str(tmp_path / "parade_1_3y.pdf"))
        for page, half, epoch in [(first, TOP, "0001"), (first, BOTTOM, "0002"), (second, TOP, "0003")]:
            assert_heading(page, half, epoch)
            assert_planetary_arc(page, half)
        assert half_of(second, BOTTOM).texts == []
        assert half_of(second, BOTTOM).paths == []

    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    def test_prints_range_ending_at_9999(self, tmp_path, command):
        result = subprocess.run(
            [*command(), "--start", "9998", "--years", "2"],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        assert result.stdout.strip() == "parade_9998_2y.pdf"
        assert result.stderr == ""
        assert [entry.name for entry in tmp_path.iterdir()] == ["parade_9998_2y.pdf"]

    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    def test_rejects_range_past_9999_without_default_output(self, tmp_path, command):
        result = subprocess.run(
            [*command(), "--start", "9999", "--years", "2"],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode != 0
        assert result.stderr.strip() == _RANGE_ERROR
        assert result.stdout == ""
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    def test_rejects_range_past_9999_without_custom_output(self, tmp_path, command):
        output = tmp_path / "custom.pdf"

        result = subprocess.run(
            [*command(), "--start", "9999", "--years", "2", "--output", str(output)],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode != 0
        assert result.stderr.strip() == _RANGE_ERROR
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    @pytest.mark.parametrize(
        "extra_args",
        [
            pytest.param(["--start", "2026", "--years", "2", "--constant", _SENTINEL], id="obsolete-constant"),
            pytest.param(["--start", _SENTINEL, "--years", "2"], id="invalid-start"),
        ],
    )
    def test_subprocess_rejects_private_or_invalid_arguments_safely(self, tmp_path, command, extra_args):
        result = subprocess.run(
            [*command(), *extra_args],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 2
        assert result.stdout == ""
        assert result.stderr == f"{_INVALID_ARGS_ERROR}\n"
        assert _SENTINEL not in result.stdout + result.stderr
        assert "Traceback" not in result.stderr
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    @pytest.mark.parametrize(
        ("argv", "files"),
        [
            pytest.param(["--help"], [], id="help"),
            pytest.param(["--start", "2026", "--years", "1"], ["parade_2026_1y.pdf"], id="default-filename"),
        ],
    )
    def test_closed_output_pipe_is_reported_without_details(self, tmp_path, command, argv, files):
        stdout = closed_pipe()
        try:
            result = subprocess.run(
                [*command(), *argv],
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

        assert result.returncode == 1
        assert result.stderr == f"{_OUTPUT_FAILED_ERROR}\n"
        assert [entry.name for entry in tmp_path.iterdir()] == files

    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    def test_subprocess_reports_unwritable_output_safely(self, tmp_path, command):
        missing_dir = tmp_path / _SENTINEL / "out.pdf"

        result = subprocess.run(
            [*command(), "--start", "2026", "--years", "2", "--output", str(missing_dir)],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 1
        assert result.stdout == ""
        assert result.stderr == f"{_RENDER_FAILED_ERROR}\n"
        assert _SENTINEL not in result.stdout + result.stderr
        assert "Traceback" not in result.stderr

    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    @pytest.mark.parametrize(
        ("argv", "expected_code", "expected_err"),
        [
            pytest.param(["--help"], 0, "", id="help"),
            pytest.param(["--start", "0", "--years", "1"], 1, f"{_RANGE_ERROR}\n", id="invalid-range"),
            pytest.param(
                ["--start", "2026", "--years", "2", "--constant", _SENTINEL],
                2,
                f"{_INVALID_ARGS_ERROR}\n",
                id="invalid-args-with-sentinel",
            ),
        ],
    )
    def test_broken_argon2_binding_does_not_break_print_cli_or_leak_tracebacks(
        self, tmp_path, command, argv, expected_code, expected_err
    ):
        broken_lib = tmp_path / "broken_lib"
        broken_lib.mkdir()
        (broken_lib / "_argon2_cffi_bindings.py").write_text(
            'raise OSError("simulated broken argon2 native binding")\n', encoding="utf-8"
        )
        workdir = tmp_path / "work"
        workdir.mkdir()
        existing_pythonpath = os.environ.get("PYTHONPATH")
        env = {
            **os.environ,
            "PYTHONPATH": f"{broken_lib}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else str(broken_lib),
        }

        result = subprocess.run(
            [*command(), *argv],
            cwd=workdir,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == expected_code
        assert result.stderr == expected_err
        assert _SENTINEL not in result.stdout + result.stderr
        assert "Traceback" not in result.stdout + result.stderr
        assert list(workdir.iterdir()) == []

    def test_absent_stdout_in_process_reports_safe_output_failure(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "stdout", None)

        with pytest.raises(SystemExit) as excinfo:
            main(["--help"])

        captured = capsys.readouterr()
        assert excinfo.value.code == 1
        assert captured.err == "Unable to write to standard output.\n"
        assert "Traceback" not in captured.err

    def test_closed_stdout_stream_reports_safe_output_failure(self, capsys, monkeypatch):
        closed_stream = io.StringIO()
        closed_stream.close()
        monkeypatch.setattr(sys, "stdout", closed_stream)

        with pytest.raises(SystemExit) as excinfo:
            main(["--help"])

        captured = capsys.readouterr()
        assert excinfo.value.code == 1
        assert captured.err == "Unable to write to standard output.\n"
        assert "Traceback" not in captured.err

    def test_closed_stdout_fd_after_startup_exits_without_shutdown_error(self, tmp_path):
        script = "import os; from parade.print.cli import main; os.close(1); main(['--help'])"

        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 1
        assert result.stderr == "Unable to write to standard output.\n"
        assert "Traceback" not in result.stderr

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX preexec_fn closes fd 1 before Python initializes stdout")
    @pytest.mark.parametrize("command", _ENTRY_POINTS)
    def test_closed_stdout_fd_reports_safe_output_failure(self, tmp_path, command):
        result = subprocess.run(
            [*command(), "--help"],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            preexec_fn=lambda: os.close(1),
            check=False,
        )

        assert result.returncode == 1
        assert result.stderr == "Unable to write to standard output.\n"
        assert "Traceback" not in result.stderr
