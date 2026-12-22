"""Cross-platform release compatibility suite for Orbital model 02 (Issue #31).

Every test in this module carries ``@pytest.mark.release`` and runs natively on
Linux, macOS and Windows with zero skips. Reference observations execute the
real 2 GiB Argon2id profile via ``argon2.low_level.hash_secret_raw`` — expected
dates, constellations, voids and silent phases are fixed literals taken from
``docs/orbital-model-02.md`` and are never derived from the implementation.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from argon2.low_level import Type
from argon2.low_level import hash_secret_raw as real_hash_secret_raw

from parade import model02
from parade.catalog import CONSTELLATION_CATALOG
from parade.cli import main
from parade.constant import normalize_gravitational_constant, normalize_gravitational_constant_text
from parade.errors import InvalidPhaseError, UnsupportedUnicodeError
from parade.model02 import (
    ARGON2_HASH_LEN,
    ARGON2_MEMORY_KIB,
    ARGON2_PARALLELISM,
    ARGON2_TIME_COST,
    ARGON2_VERSION,
    available_phases,
    silent_phases,
    validate_phase,
)
from parade.observatory import (
    chart_constellation,
    interpret_phase,
    observe_phase,
    read_constellation_chart,
)
from parade.print.renderer import render_ephemeris_pdf
from parade.terminal import WindowsTerminalBackend
from tests.ephemeris_halves import (
    BOTTOM,
    PAGE_NUMBER,
    TOP,
    assert_blank_days,
    assert_heading,
    assert_month_grid,
    assert_planetary_arc,
    half_of,
)
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, FakeKernel32
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.pdf_layout import is_black, read_pages

pytestmark = pytest.mark.release

# Strictly fictional constants and reference observations from docs/orbital-model-02.md
# and docs/adr/0005-computer-observations.md.
CAFE_NFC = "caf\u00e9 under stars"
CAFE_NFD = "cafe\u0301 under stars"
CAFE_PLAIN_E = "cafe under stars"
CAFE_EXPECTED_UTF8 = bytes.fromhex("63 61 66 C3 A9 20 75 6E 64 65 72 20 73 74 61 72 73")
ANOTHER_CONSTANT = "violet tide over quiet harbors"

REFERENCE_OBSERVATIONS: tuple[tuple[int, str, list[int]], ...] = (
    (2026, "cat", [24, 9, 9]),
    (2027, "cat", [16, 25, 4]),
    (2028, "a b", [30, 20, 20]),
    (2029, " abcdefghij ", [4, 24, 18, 27, 8, 7, 24, 31, 12, 16, 10, 21]),
)

MODEL_AND_CONSTANT_VARIANTS: tuple[tuple[str | int, str, str], ...] = (
    ("02", CAFE_NFC, "model-02-nfc"),
    ("02", CAFE_NFD, "model-02-nfd"),
    ("2", CAFE_NFC, "model-2-str-nfc"),
    (2, CAFE_NFD, "model-2-int-nfd"),
)

FIXED_SILENT_PHASES: tuple[tuple[int, int, tuple[int, ...]], ...] = (
    (1, 1, (12, 20, 21, 29)),
    (1900, 2, (25,)),
    (2000, 2, (7, 28)),
    (2026, 1, (5, 12, 21, 22)),
    (2028, 2, (12, 13)),
    (9999, 12, (6, 19, 23, 24)),
)

PDF_OCCUPIED_HALVES: tuple[tuple[int, int, list[tuple[int, str, str, int]]], ...] = (
    (2026, 1, [(1, TOP, "2026", 365)]),
    (2027, 2, [(1, TOP, "2027", 365), (1, BOTTOM, "2028", 366)]),
    (1, 3, [(1, TOP, "0001", 365), (1, BOTTOM, "0002", 365), (2, TOP, "0003", 365)]),
    (
        2026,
        6,
        [
            (1, TOP, "2026", 365),
            (1, BOTTOM, "2027", 365),
            (2, TOP, "2028", 366),
            (2, BOTTOM, "2029", 365),
            (3, TOP, "2030", 365),
            (3, BOTTOM, "2031", 365),
        ],
    ),
)

PDF_ODD_BLANK_HALVES: tuple[tuple[int, int, int], ...] = (
    (2026, 1, 1),
    (1, 3, 2),
)

RESULTS_FOOTER = "\nPress Enter to exit"


def _assert_no_constant_disclosed(text: str) -> None:
    assert CAFE_NFC not in text
    assert CAFE_NFD not in text


@dataclass(frozen=True)
class Argon2Call:
    kwargs: dict[str, object]
    digest_len: int


def _assert_rfc9106_call(call: Argon2Call, epoch: int, secret: bytes = CAFE_EXPECTED_UTF8) -> None:
    assert call.kwargs == {
        "secret": secret,
        "salt": f"parade/02/y/{epoch:04d}".encode("ascii"),
        "time_cost": 1,
        "memory_cost": 2_097_152,
        "parallelism": 4,
        "hash_len": 32,
        "type": Type.ID,
        "version": 0x13,
    }
    assert call.digest_len == 32


@pytest.fixture
def real_argon2_calls(monkeypatch: pytest.MonkeyPatch) -> list[Argon2Call]:
    """Record every call while executing the real, unpatched 2 GiB Argon2id function."""
    assert model02.hash_secret_raw is real_hash_secret_raw
    recorded: list[Argon2Call] = []

    def pass_through(
        secret: bytes,
        salt: bytes,
        time_cost: int,
        memory_cost: int,
        parallelism: int,
        hash_len: int,
        type: Type,
        version: int = 19,
    ) -> bytes:
        digest = real_hash_secret_raw(
            secret=secret,
            salt=salt,
            time_cost=time_cost,
            memory_cost=memory_cost,
            parallelism=parallelism,
            hash_len=hash_len,
            type=type,
            version=version,
        )
        recorded.append(
            Argon2Call(
                kwargs={
                    "secret": secret,
                    "salt": salt,
                    "time_cost": time_cost,
                    "memory_cost": memory_cost,
                    "parallelism": parallelism,
                    "hash_len": hash_len,
                    "type": type,
                    "version": version,
                },
                digest_len=len(digest),
            )
        )
        return digest

    monkeypatch.setattr(model02, "hash_secret_raw", pass_through)
    return recorded


def _run_fake_cli(
    command: str, capsys: pytest.CaptureFixture[str], keys: list[str]
) -> tuple[int, str, str, bool, bool]:
    backend = FakeTerminalBackend(keys=keys)
    status = main([command], terminal=lambda: backend)
    captured = capsys.readouterr()
    leaked_streams = captured.out + captured.err + backend.normal_screen
    return status, backend.screen, leaked_streams, backend.on_alternate_screen, backend.input_hidden


class TestModel02ProfileAndNormalization:
    def test_argon2id_constants_match_rfc9106_profile(self) -> None:
        assert ARGON2_MEMORY_KIB == 2_097_152
        assert ARGON2_TIME_COST == 1
        assert ARGON2_PARALLELISM == 4
        assert ARGON2_VERSION == 0x13
        assert ARGON2_HASH_LEN == 32

    def test_nfc_and_nfd_reference_constants_produce_exact_16_chars_and_17_bytes(self) -> None:
        nfc_text = normalize_gravitational_constant_text(CAFE_NFC)
        nfd_text = normalize_gravitational_constant_text(CAFE_NFD)
        nfc_bytes = normalize_gravitational_constant(CAFE_NFC)
        nfd_bytes = normalize_gravitational_constant(CAFE_NFD)
        plain_bytes = normalize_gravitational_constant(CAFE_PLAIN_E)

        assert len(nfc_text) == 16
        assert nfc_text == nfd_text
        assert nfc_bytes == CAFE_EXPECTED_UTF8
        assert nfd_bytes == CAFE_EXPECTED_UTF8
        assert len(nfc_bytes) == 17
        assert plain_bytes != CAFE_EXPECTED_UTF8

    def test_unassigned_code_point_is_rejected_without_echo_or_argon2(
        self, real_argon2_calls: list[Argon2Call]
    ) -> None:
        with pytest.raises(UnsupportedUnicodeError) as excinfo:
            interpret_phase(24, 2026, 1, CAFE_NFC + "\u0378")

        assert "\u0378" not in str(excinfo.value)
        assert CAFE_NFC not in str(excinfo.value)
        assert real_argon2_calls == []


class TestModel02ReferenceObservations:
    @pytest.mark.parametrize(
        ("model", "constant", "_variant"),
        [pytest.param(m, c, v, id=v) for m, c, v in MODEL_AND_CONSTANT_VARIANTS],
    )
    @pytest.mark.parametrize(
        ("epoch", "constellation", "expected_days"),
        [pytest.param(e, s, d, id=str(e)) for e, s, d in REFERENCE_OBSERVATIONS],
    )
    def test_charting_matches_fixed_reference_dates_with_real_2gib_argon2(
        self,
        real_argon2_calls: list[Argon2Call],
        model: str | int,
        constant: str,
        _variant: str,
        epoch: int,
        constellation: str,
        expected_days: list[int],
    ) -> None:
        chart = chart_constellation(constellation, epoch, constant, orbital_model=model)

        assert chart == list(enumerate(expected_days, start=1))
        assert len(real_argon2_calls) == 1
        _assert_rfc9106_call(real_argon2_calls[0], epoch)

    @pytest.mark.parametrize(
        ("model", "constant", "_variant"),
        [pytest.param(m, c, v, id=v) for m, c, v in MODEL_AND_CONSTANT_VARIANTS],
    )
    @pytest.mark.parametrize(
        ("epoch", "expected_constellation", "recorded_days"),
        [pytest.param(e, s, d, id=str(e)) for e, s, d in REFERENCE_OBSERVATIONS],
    )
    def test_reading_recorded_dates_recovers_exact_constellation_with_real_2gib_argon2(
        self,
        real_argon2_calls: list[Argon2Call],
        model: str | int,
        constant: str,
        _variant: str,
        epoch: int,
        expected_constellation: str,
        recorded_days: list[int],
    ) -> None:
        reading = read_constellation_chart(recorded_days, epoch, constant, orbital_model=model)

        assert reading == expected_constellation
        assert len(real_argon2_calls) == 1
        _assert_rfc9106_call(real_argon2_calls[0], epoch)

    @pytest.mark.parametrize(
        ("epoch", "cycle", "body", "recorded_phase"),
        [
            pytest.param(2026, 1, " ", 1, id="2026-jan-1-void"),
            pytest.param(2026, 1, "c", 24, id="2026-jan-24-c"),
            pytest.param(2026, 1, "u", 31, id="2026-jan-31-u"),
            pytest.param(2026, 2, "a", 9, id="2026-feb-9-a"),
            pytest.param(2026, 3, "t", 9, id="2026-mar-9-t"),
            pytest.param(2028, 2, " ", 20, id="2028-feb-20-leap-void"),
            pytest.param(2029, 1, " ", 4, id="2029-jan-4-leading-void"),
            pytest.param(2029, 12, " ", 21, id="2029-dec-21-trailing-void"),
        ],
    )
    def test_individual_observe_and_interpret_agree_with_reference_literals(
        self,
        real_argon2_calls: list[Argon2Call],
        epoch: int,
        cycle: int,
        body: str,
        recorded_phase: int,
    ) -> None:
        observed = observe_phase(body, epoch, cycle, CAFE_NFC, orbital_model="02")
        interpreted = interpret_phase(recorded_phase, epoch, cycle, CAFE_NFD, orbital_model="2")

        assert observed == recorded_phase
        assert interpreted == body
        assert len(real_argon2_calls) == 2
        for call in real_argon2_calls:
            _assert_rfc9106_call(call, epoch)

    def test_unknown_phase_in_2026_preserves_alignment(
        self, capsys: pytest.CaptureFixture[str], real_argon2_calls: list[Argon2Call]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_NFD, "24,?,9", ""), "ENTER"]

        reading = read_constellation_chart([24, "?", 9], 2026, CAFE_NFC, orbital_model="02")
        status, screen, outside, on_alt, hidden = _run_fake_cli("read", capsys, keys)

        assert reading == "c?t"
        assert status == 0
        assert 'Epoch 2026    "c?t"' in screen
        _assert_no_constant_disclosed(screen + outside)
        assert outside == ""
        assert not on_alt
        assert not hidden
        assert len(real_argon2_calls) == 2
        for call in real_argon2_calls:
            _assert_rfc9106_call(call, 2026)


class TestFixedCalendarChecks:
    @pytest.mark.parametrize("constant", [CAFE_NFC, CAFE_NFD, ANOTHER_CONSTANT])
    @pytest.mark.parametrize(
        ("epoch", "cycle", "expected_silent"),
        [pytest.param(e, c, s, id=f"{e:04d}-{c:02d}") for e, c, s in FIXED_SILENT_PHASES],
    )
    def test_fixed_silent_phases_match_and_skip_argon2(
        self,
        real_argon2_calls: list[Argon2Call],
        constant: str,
        epoch: int,
        cycle: int,
        expected_silent: tuple[int, ...],
    ) -> None:
        assert silent_phases(epoch, cycle) == expected_silent
        for day in expected_silent:
            with pytest.raises(InvalidPhaseError) as excinfo:
                validate_phase(day, epoch, cycle)
            assert excinfo.value.reason == "silent"
            with pytest.raises(InvalidPhaseError) as excinfo:
                interpret_phase(day, epoch, cycle, constant)
            assert excinfo.value.reason == "silent"
        assert real_argon2_calls == []

    def test_century_leap_year_rules_for_1900_and_2000(self, real_argon2_calls: list[Argon2Call]) -> None:
        with pytest.raises(InvalidPhaseError) as excinfo:
            validate_phase(29, 1900, 2)
        assert excinfo.value.reason == "impossible"
        assert 29 in available_phases(2000, 2)

        body = interpret_phase(29, 2000, 2, ANOTHER_CONSTANT)

        assert body in CONSTELLATION_CATALOG
        assert len(real_argon2_calls) == 1
        _assert_rfc9106_call(real_argon2_calls[0], 2000, secret=ANOTHER_CONSTANT.encode("utf-8"))


class TestCrossPlatformSessionsRelease:
    def test_observe_session_matches_reference_without_disclosure(
        self, capsys: pytest.CaptureFixture[str], real_argon2_calls: list[Argon2Call]
    ) -> None:
        keys = [*keystrokes("02", "2026", "1", CAFE_NFC, CAFE_NFD, "c"), "ENTER"]

        status, screen, outside, on_alt, hidden = _run_fake_cli("observe", capsys, keys)

        assert status == 0
        assert screen == (
            "Use a different epoch for each new constellation observed with the same gravitational constant.\n"
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Cycle: 1\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Celestial body: \n"
            "Observation results\n\n"
            "Epoch 2026    Cycle 1    Phase 24\n\n"
            "Press Enter to exit"
        )
        _assert_no_constant_disclosed(screen + outside)
        assert outside == ""
        assert not on_alt
        assert not hidden
        assert len(real_argon2_calls) == 1
        _assert_rfc9106_call(real_argon2_calls[0], 2026)

    def test_interpret_session_matches_reference_without_disclosure(
        self, capsys: pytest.CaptureFixture[str], real_argon2_calls: list[Argon2Call]
    ) -> None:
        keys = [*keystrokes("2", "2026", "3", CAFE_NFD, "9"), "ENTER"]

        status, screen, outside, on_alt, hidden = _run_fake_cli("interpret", capsys, keys)

        assert status == 0
        assert 'Epoch 2026    Cycle 3    Phase 9    "t"' in screen
        _assert_no_constant_disclosed(screen + outside)
        assert outside == ""
        assert not on_alt
        assert not hidden
        assert len(real_argon2_calls) == 1
        _assert_rfc9106_call(real_argon2_calls[0], 2026)

    def test_chart_session_lists_reference_dates_without_disclosure(
        self, capsys: pytest.CaptureFixture[str], real_argon2_calls: list[Argon2Call]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_NFC, CAFE_NFC, "cat", "", "")

        status, screen, outside, on_alt, hidden = _run_fake_cli("chart", capsys, keys)

        assert status == 0
        assert "Epoch 2026    Orbital model 02\nJanuary     24\nFebruary     9\nMarch        9\n" in screen
        _assert_no_constant_disclosed(screen + outside)
        assert "cat" not in screen + outside
        assert outside == ""
        assert not on_alt
        assert not hidden
        assert len(real_argon2_calls) == 1
        _assert_rfc9106_call(real_argon2_calls[0], 2026)

    def test_read_series_2027_agrees_with_standalone_2027_without_disclosure(
        self, capsys: pytest.CaptureFixture[str], real_argon2_calls: list[Argon2Call]
    ) -> None:
        series_keys = [*keystrokes("02", "2026", CAFE_NFC, "24,9,9", "16,25,4", ""), "ENTER"]
        standalone_keys = [*keystrokes("2", "2027", CAFE_NFD, "16,25,4", ""), "ENTER"]

        series_status, series_screen, series_out, series_alt, series_hidden = _run_fake_cli("read", capsys, series_keys)
        solo_status, solo_screen, solo_out, solo_alt, solo_hidden = _run_fake_cli("read", capsys, standalone_keys)

        assert (series_status, solo_status) == (0, 0)
        assert 'Epoch 2026    "cat"' in series_screen
        assert 'Epoch 2027    "cat"' in series_screen
        assert 'Epoch 2027    "cat"' in solo_screen
        assert RESULTS_FOOTER in series_screen
        assert RESULTS_FOOTER in solo_screen
        _assert_no_constant_disclosed(series_screen + series_out + solo_screen + solo_out)
        assert series_out == ""
        assert solo_out == ""
        assert not (series_alt or series_hidden or solo_alt or solo_hidden)
        assert len(real_argon2_calls) == 3
        _assert_rfc9106_call(real_argon2_calls[0], 2026)
        _assert_rfc9106_call(real_argon2_calls[1], 2027)
        _assert_rfc9106_call(real_argon2_calls[2], 2027)

    def test_windows_console_read_session_recovers_reference_and_restores_console(
        self, capsys: pytest.CaptureFixture[str], real_argon2_calls: list[Argon2Call]
    ) -> None:
        console = FakeKernel32(typed=f"02\r2026\r{CAFE_NFD}\r24,9,9\r\r\r")
        backend = WindowsTerminalBackend(console)

        status = main(["read"], terminal=lambda: backend)

        captured = capsys.readouterr()
        buffer_text = "".join(buffer.text for buffer in console.created_buffers)
        buffer_transcript = "".join(buffer.transcript for buffer in console.created_buffers)
        assert status == 0
        assert 'Epoch 2026    "cat"' in buffer_text
        assert "Gravitational constant: \n" in buffer_transcript
        _assert_no_constant_disclosed(
            buffer_transcript + console.original_buffer.transcript + captured.out + captured.err
        )
        assert captured.out == ""
        assert captured.err == ""
        assert console.original_buffer.transcript == ""
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert len(real_argon2_calls) == 1
        _assert_rfc9106_call(real_argon2_calls[0], 2026)


class TestFinishedPdfRelease:
    @pytest.mark.parametrize(
        ("start", "years", "occupied_halves"),
        [pytest.param(s, y, h, id=f"{s:04d}-{y}y") for s, y, h in PDF_OCCUPIED_HALVES],
    )
    def test_each_occupied_half_identifies_epoch_and_model_in_black(
        self,
        tmp_path: Path,
        start: int,
        years: int,
        occupied_halves: list[tuple[int, str, str, int]],
    ) -> None:
        pdf_path = tmp_path / f"ephemeris_{start:04d}_{years}y.pdf"

        render_ephemeris_pdf(start, years, str(pdf_path))
        pages = read_pages(str(pdf_path))

        expected_pages = (years + 1) // 2
        assert len(pages) == expected_pages
        for index, page in enumerate(pages, start=1):
            footers = [text.text for text in page.texts if PAGE_NUMBER.fullmatch(text.text)]
            assert footers == [f"[{index}/{expected_pages}]"]
            assert page.colors
            assert all(is_black(color) for color in page.colors)
        for page_index, half, epoch, expected_days in occupied_halves:
            page = pages[page_index - 1]
            assert_heading(page, half, epoch)
            assert_planetary_arc(page, half)
            assert_month_grid(half_of(page, half))
            assert_blank_days(half_of(page, half), expected_days)

    @pytest.mark.parametrize(
        ("start", "years", "expected_pages"),
        [pytest.param(s, y, p, id=f"{s:04d}-{y}y") for s, y, p in PDF_ODD_BLANK_HALVES],
    )
    def test_odd_year_counts_leave_final_lower_half_blank(
        self, tmp_path: Path, start: int, years: int, expected_pages: int
    ) -> None:
        pdf_path = tmp_path / f"ephemeris_odd_{start:04d}_{years}y.pdf"

        render_ephemeris_pdf(start, years, str(pdf_path))
        pages = read_pages(str(pdf_path))

        assert len(pages) == expected_pages
        empty_half = half_of(pages[-1], BOTTOM)
        assert empty_half.texts == []
        assert empty_half.paths == []
