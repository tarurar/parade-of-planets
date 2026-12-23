import subprocess
import sys

import pytest
from argon2.exceptions import HashingError

from parade import model02, observatory
from parade.catalog import CONSTELLATION_CATALOG
from parade.constant import UnsupportedUnicodeError
from parade.model02 import (
    InsufficientMemoryError,
    InvalidCycleError,
    InvalidEpochError,
    InvalidOrbitalModelError,
    InvalidPhaseError,
    derive_epoch_key,
    pair_cycle,
)
from parade.observatory import (
    chart_constellation,
    interpret_phase,
    observe_phase,
    read_constellation_chart,
)

# Fictional gravitational constants. The reference constant is spelled with
# U+00E9 and with U+0065 U+0301.
CAFE_UNDER_STARS = "café under stars"
CAFE_UNDER_STARS_DECOMPOSED = "cafe\u0301 under stars"
ANOTHER_CONSTANT = "violet tide over quiet harbors"

# Epoch result for `café under stars` in 2026, from the reference argon2 command-line tool:
#   printf '%s' 'café under stars' | argon2 parade/02/y/2026 -id -t 1 -k 2097152 -p 4 -l 32 -v 13 -r
CAFE_UNDER_STARS_2026 = bytes.fromhex("10c59c0da91774b636164253553344f11f56ea1a7290ae7ec61891097a87c484")

JANUARY_2026_AVAILABLE = set(range(1, 32)) - {5, 12, 21, 22}

SILENT_PHASES = [
    (1, 1, (12, 20, 21, 29)),
    (1900, 2, (25,)),
    (2000, 2, (7, 28)),
    (2026, 1, (5, 12, 21, 22)),
    (2028, 2, (12, 13)),
    (9999, 12, (6, 19, 23, 24)),
]

REFERENCE_CHARTS = [
    (2026, "cat", [24, 9, 9]),
    (2027, "cat", [16, 25, 4]),
    (2028, "a b", [30, 20, 20]),
    (2029, " abcdefghij ", [4, 24, 18, 27, 8, 7, 24, 31, 12, 16, 10, 21]),
]


@pytest.fixture
def epoch_calculations(monkeypatch):
    epochs = []

    def record(normalized_constant_bytes, epoch, **kwargs):
        epochs.append(epoch)
        return bytes(32)

    monkeypatch.setattr(observatory, "derive_epoch_key", record)
    return epochs


@pytest.fixture
def insufficient_memory(monkeypatch):
    def fail(**kwargs):
        raise HashingError("Memory allocation error")

    monkeypatch.setattr(model02, "hash_secret_raw", fail)


class TestInterpretPhase:
    @pytest.mark.parametrize("constant", [CAFE_UNDER_STARS, CAFE_UNDER_STARS_DECOMPOSED])
    @pytest.mark.parametrize(("phase", "expected"), [(1, " "), (24, "c"), (31, "u")])
    def test_recovers_january_2026_reference_bodies(self, constant, phase, expected):
        body = interpret_phase(phase, 2026, 1, constant)

        assert body == expected

    @pytest.mark.parametrize("model", ["02", "2", 2])
    def test_both_model_spellings_select_the_same_rules(self, model):
        body = interpret_phase(24, 2026, 1, CAFE_UNDER_STARS, orbital_model=model)

        assert body == "c"

    @pytest.mark.parametrize("constant", [CAFE_UNDER_STARS, ANOTHER_CONSTANT])
    @pytest.mark.parametrize(
        ("epoch", "cycle", "phase"),
        [(epoch, cycle, phase) for epoch, cycle, phases in SILENT_PHASES for phase in phases],
    )
    def test_rejects_silent_phase_without_epoch_calculation(self, epoch_calculations, epoch, cycle, phase, constant):
        with pytest.raises(InvalidPhaseError) as excinfo:
            interpret_phase(phase, epoch, cycle, constant)

        assert excinfo.value.reason == "silent"
        assert epoch_calculations == []

    @pytest.mark.parametrize("constant", [CAFE_UNDER_STARS, ANOTHER_CONSTANT])
    @pytest.mark.parametrize(
        ("phase", "epoch", "cycle"),
        [(0, 2026, 1), (32, 2026, 1), (29, 2026, 2), (29, 1900, 2), (30, 2028, 2), (31, 2026, 4)],
    )
    def test_rejects_impossible_phase_without_epoch_calculation(
        self, epoch_calculations, phase, epoch, cycle, constant
    ):
        with pytest.raises(InvalidPhaseError) as excinfo:
            interpret_phase(phase, epoch, cycle, constant)

        assert excinfo.value.reason == "impossible"
        assert epoch_calculations == []

    @pytest.mark.parametrize(
        ("error", "epoch", "cycle", "model"),
        [
            (InvalidOrbitalModelError, 2026, 1, "03"),
            (InvalidEpochError, 10000, 1, "02"),
            (InvalidCycleError, 2026, 13, "02"),
        ],
    )
    def test_rejects_model_epoch_and_cycle_without_epoch_calculation(
        self, epoch_calculations, error, epoch, cycle, model
    ):
        with pytest.raises(error):
            interpret_phase(24, epoch, cycle, CAFE_UNDER_STARS, orbital_model=model)

        assert epoch_calculations == []

    def test_rejects_unassigned_character_without_epoch_calculation(self, epoch_calculations):
        with pytest.raises(UnsupportedUnicodeError):
            interpret_phase(24, 2026, 1, CAFE_UNDER_STARS + "\u0378")

        assert epoch_calculations == []

    @pytest.mark.usefixtures("insufficient_memory")
    def test_reports_insufficient_memory_for_available_phase(self):
        with pytest.raises(InsufficientMemoryError):
            interpret_phase(24, 2026, 1, CAFE_UNDER_STARS)

    @pytest.mark.usefixtures("insufficient_memory")
    def test_rejects_silent_phase_when_memory_is_insufficient(self):
        with pytest.raises(InvalidPhaseError):
            interpret_phase(5, 2026, 1, CAFE_UNDER_STARS)


class TestInterpretPhaseWithAnotherConstant:
    @pytest.mark.parametrize(
        ("epoch", "cycle", "last_day"), [(2026, 2, 28), (2028, 2, 29), (2026, 4, 30), (2026, 1, 31)]
    )
    def test_reads_the_last_day_of_each_month_length(self, epoch, cycle, last_day):
        body = interpret_phase(last_day, epoch, cycle, ANOTHER_CONSTANT)

        assert body in set(" abcdefghijklmnopqrstuvwxyz")


@pytest.fixture(scope="module")
def another_epoch_key():
    return derive_epoch_key(ANOTHER_CONSTANT.encode("utf-8"), 2026)


class TestAvailablePhasesUnderAnotherConstant:
    def test_january_2026_keeps_the_same_available_days(self, another_epoch_key):
        _, day_to_body = pair_cycle(another_epoch_key, 2026, 1)

        assert set(day_to_body) == JANUARY_2026_AVAILABLE

    @pytest.mark.parametrize("cycle", range(1, 13))
    def test_keeps_the_reference_constant_days_in_every_cycle(self, another_epoch_key, cycle):
        _, day_to_body = pair_cycle(another_epoch_key, 2026, cycle)
        _, reference_day_to_body = pair_cycle(CAFE_UNDER_STARS_2026, 2026, cycle)

        assert set(day_to_body) == set(reference_day_to_body)

    @pytest.mark.parametrize("cycle", range(1, 13))
    def test_every_available_day_yields_one_catalog_body(self, another_epoch_key, cycle):
        _, day_to_body = pair_cycle(another_epoch_key, 2026, cycle)

        assert sorted(day_to_body.values()) == sorted(CONSTELLATION_CATALOG)


class TestObservePhase:
    @pytest.mark.parametrize(("body", "expected"), [(" ", 1), ("c", 24), ("u", 31)])
    def test_observes_january_2026_reference_phases(self, body, expected):
        phase = observe_phase(body, 2026, 1, CAFE_UNDER_STARS)

        assert phase == expected

    def test_rejects_unknown_body_without_epoch_calculation(self, epoch_calculations):
        with pytest.raises(ValueError) as excinfo:
            observe_phase("Q", 2026, 1, CAFE_UNDER_STARS)

        assert "Q" not in str(excinfo.value)
        assert epoch_calculations == []

    def test_rejects_cycle_outside_range_without_epoch_calculation(self, epoch_calculations):
        with pytest.raises(InvalidCycleError):
            observe_phase("c", 2026, 13, CAFE_UNDER_STARS)

        assert epoch_calculations == []


class TestChartConstellation:
    @pytest.mark.parametrize(
        ("epoch", "constellation", "phases"),
        [REFERENCE_CHARTS[0], REFERENCE_CHARTS[3]],
    )
    def test_charts_reference_constellations(self, epoch, constellation, phases):
        chart = chart_constellation(constellation, epoch, CAFE_UNDER_STARS)

        assert chart == list(enumerate(phases, start=1))

    def test_calculates_the_epoch_once_per_chart(self, epoch_calculations):
        chart_constellation("abcdefghijkl", 2026, CAFE_UNDER_STARS)

        assert epoch_calculations == [2026]

    @pytest.mark.parametrize("constellation", ["", "a" * 13])
    def test_rejects_length_without_epoch_calculation(self, epoch_calculations, constellation):
        with pytest.raises(ValueError, match="one to twelve"):
            chart_constellation(constellation, 2026, CAFE_UNDER_STARS)

        assert epoch_calculations == []

    def test_rejects_unknown_body_without_epoch_calculation(self, epoch_calculations):
        with pytest.raises(ValueError) as excinfo:
            chart_constellation("caQ", 2026, CAFE_UNDER_STARS)

        assert "Q" not in str(excinfo.value)
        assert epoch_calculations == []


class TestReadConstellationChart:
    @pytest.mark.parametrize(("epoch", "constellation", "phases"), REFERENCE_CHARTS)
    def test_reads_reference_charts(self, epoch, constellation, phases):
        reading = read_constellation_chart(phases, epoch, CAFE_UNDER_STARS)

        assert reading == constellation

    def test_different_valid_day_changes_only_its_cycle(self):
        reading = read_constellation_chart([24, 10, 9], 2026, CAFE_UNDER_STARS)

        assert (reading[0], reading[2]) == ("c", "t")
        assert reading[1] != "a"

    def test_calculates_the_epoch_once_per_chart(self, epoch_calculations):
        read_constellation_chart([4, 24, 18, 27, 8, 7, 24, 31, 12, 16, 10, 21], 2029, CAFE_UNDER_STARS)

        assert epoch_calculations == [2029]

    def test_rejects_silent_phase_in_a_later_cycle_without_epoch_calculation(self, epoch_calculations):
        with pytest.raises(InvalidPhaseError) as excinfo:
            read_constellation_chart([30, 12], 2028, CAFE_UNDER_STARS)

        assert (excinfo.value.cycle, excinfo.value.reason) == (2, "silent")
        assert epoch_calculations == []

    @pytest.mark.parametrize("phases", [[], [1] * 13])
    def test_rejects_count_without_epoch_calculation(self, epoch_calculations, phases):
        with pytest.raises(ValueError, match="one to twelve"):
            read_constellation_chart(phases, 2026, CAFE_UNDER_STARS)

        assert epoch_calculations == []

    def test_rejects_epoch_outside_range_without_epoch_calculation(self, epoch_calculations):
        with pytest.raises(InvalidEpochError):
            read_constellation_chart([24], 10000, CAFE_UNDER_STARS)

        assert epoch_calculations == []


class TestPackageExports:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("observe_phase", observe_phase),
            ("interpret_phase", interpret_phase),
            ("chart_constellation", chart_constellation),
            ("read_constellation_chart", read_constellation_chart),
        ],
    )
    def test_top_level_package_lazily_exports_observatory_functions(self, name, expected):
        import parade

        assert getattr(parade, name) is expected

    def test_top_level_package_raises_attribute_error_for_unknown_name(self):
        import parade

        with pytest.raises(AttributeError):
            _ = parade.nonexistent_export  # type: ignore[attr-defined]

    def test_importing_parade_defers_loading_observatory_model02_and_argon2(self):
        script = (
            "import sys, parade\n"
            "for name in ('parade.observatory', 'parade.model02', 'argon2', '_argon2_cffi_bindings'):\n"
            "    assert name not in sys.modules, f'eagerly loaded {name}'\n"
            "fn = parade.observe_phase\n"
            "assert callable(fn)\n"
            "assert 'parade.observatory' in sys.modules\n"
        )

        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)

        assert result.returncode == 0, result.stderr
