import pytest
from argon2.exceptions import HashingError

from parade import model02
from parade.model02 import (
    InsufficientMemoryError,
    InvalidCycleError,
    InvalidEpochError,
    InvalidOrbitalModelError,
    InvalidPhaseError,
    available_phases,
    cycle_body_order,
    days_in_cycle,
    derive_epoch_key,
    pair_cycle,
    parse_orbital_model,
    silent_phases,
    validate_cycle,
    validate_epoch,
    validate_phase,
)


class TestParseOrbitalModel:
    @pytest.mark.parametrize("model", ["2", "02", 2])
    def test_accepts_both_spellings_of_model_02(self, model):
        parsed = parse_orbital_model(model)

        assert parsed == "02"

    @pytest.mark.parametrize(
        "model",
        [
            "",
            "1",
            "01",
            "03",
            "002",
            " 2",
            "02 ",
            "+2",
            "0_2",
            "２",
            "٢",
            "two",
            0,
            1,
            3,
            True,
            False,
            2.0,
            None,
        ],
    )
    def test_rejects_missing_or_unsupported_model(self, model):
        with pytest.raises(InvalidOrbitalModelError):
            parse_orbital_model(model)

    def test_rejection_is_a_value_error(self):
        with pytest.raises(ValueError):
            parse_orbital_model("03")

    def test_rejection_does_not_quote_the_entry(self):
        with pytest.raises(InvalidOrbitalModelError) as excinfo:
            parse_orbital_model("0731")

        assert "0731" not in str(excinfo.value)


class TestValidateEpoch:
    @pytest.mark.parametrize("epoch", [1, 2026, 9999])
    def test_accepts_gregorian_epochs_0001_through_9999(self, epoch):
        validated = validate_epoch(epoch)

        assert validated == epoch

    @pytest.mark.parametrize("epoch", [0, 10000, -1, -2026, True, False, "2026", 2026.0, None])
    def test_rejects_epoch_outside_range_or_not_an_integer(self, epoch):
        with pytest.raises(InvalidEpochError):
            validate_epoch(epoch)

    def test_rejection_is_a_value_error(self):
        with pytest.raises(ValueError):
            validate_epoch(10000)

    def test_rejection_does_not_quote_the_epoch(self):
        with pytest.raises(InvalidEpochError) as excinfo:
            validate_epoch(12345)

        assert "12345" not in str(excinfo.value)


class TestValidateCycle:
    @pytest.mark.parametrize("cycle", [1, 6, 12])
    def test_accepts_cycles_1_through_12(self, cycle):
        validated = validate_cycle(cycle)

        assert validated == cycle

    @pytest.mark.parametrize("cycle", [0, 13, -1, True, False, "1", 1.0, None])
    def test_rejects_cycle_outside_range_or_not_an_integer(self, cycle):
        with pytest.raises(InvalidCycleError):
            validate_cycle(cycle)

    def test_rejection_is_a_value_error(self):
        with pytest.raises(ValueError):
            validate_cycle(13)

    def test_rejection_does_not_quote_the_cycle(self):
        with pytest.raises(InvalidCycleError) as excinfo:
            validate_cycle(47)

        assert "47" not in str(excinfo.value)


class TestDaysInCycle:
    @pytest.mark.parametrize(
        ("epoch", "cycle", "expected"),
        [
            (2026, 1, 31),
            (2026, 2, 28),
            (2026, 4, 30),
            (2026, 12, 31),
            (2028, 2, 29),
            (1900, 2, 28),
            (2000, 2, 29),
            (1, 1, 31),
            (1, 2, 28),
            (4, 2, 29),
            (100, 2, 28),
            (400, 2, 29),
            (9999, 2, 28),
            (9999, 12, 31),
        ],
    )
    def test_counts_proleptic_gregorian_days(self, epoch, cycle, expected):
        days = days_in_cycle(epoch, cycle)

        assert days == expected

    @pytest.mark.parametrize("epoch", [0, 10000])
    def test_rejects_epoch_outside_range(self, epoch):
        with pytest.raises(InvalidEpochError):
            days_in_cycle(epoch, 1)

    @pytest.mark.parametrize("cycle", [0, 13])
    def test_rejects_cycle_outside_range(self, cycle):
        with pytest.raises(InvalidCycleError):
            days_in_cycle(2026, cycle)


class TestSilentPhases:
    @pytest.mark.parametrize(
        ("epoch", "cycle", "expected"),
        [
            (1, 1, (12, 20, 21, 29)),
            (1900, 2, (25,)),
            (2000, 2, (7, 28)),
            (2026, 1, (5, 12, 21, 22)),
            (2028, 2, (12, 13)),
            (9999, 12, (6, 19, 23, 24)),
        ],
    )
    def test_matches_fixed_calendar_checks(self, epoch, cycle, expected):
        silent = silent_phases(epoch, cycle)

        assert silent == expected

    @pytest.mark.parametrize(
        ("epoch", "cycle", "expected_count"),
        [
            (2026, 2, 1),
            (2028, 2, 2),
            (2026, 4, 3),
            (2026, 1, 4),
        ],
    )
    def test_leaves_every_day_beyond_27_silent(self, epoch, cycle, expected_count):
        silent = silent_phases(epoch, cycle)

        assert len(silent) == expected_count

    @pytest.mark.parametrize("model", ["2", "02", 2])
    def test_both_model_spellings_select_the_same_rules(self, model):
        silent = silent_phases(2026, 1, orbital_model=model)

        assert silent == (5, 12, 21, 22)

    def test_rejects_unsupported_model(self):
        with pytest.raises(InvalidOrbitalModelError):
            silent_phases(2026, 1, orbital_model="03")

    def test_rejects_epoch_outside_range(self):
        with pytest.raises(InvalidEpochError):
            silent_phases(10000, 1)

    def test_rejects_cycle_outside_range(self):
        with pytest.raises(InvalidCycleError):
            silent_phases(2026, 13)


class TestAvailablePhases:
    def test_january_2026_keeps_every_day_except_its_silent_phases(self):
        available = available_phases(2026, 1)

        assert available == (
            1, 2, 3, 4, 6, 7, 8, 9, 10, 11, 13, 14, 15, 16,
            17, 18, 19, 20, 23, 24, 25, 26, 27, 28, 29, 30, 31,
        )  # fmt: skip

    def test_february_1900_has_no_29th(self):
        available = available_phases(1900, 2)

        assert available == (
            1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14,
            15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 26, 27, 28,
        )  # fmt: skip

    def test_february_2000_keeps_the_29th(self):
        available = available_phases(2000, 2)

        assert available == (
            1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14, 15,
            16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 29,
        )  # fmt: skip

    @pytest.mark.parametrize("epoch", [1, 1900, 2000, 2026, 2028, 9999])
    @pytest.mark.parametrize("cycle", range(1, 13))
    def test_keeps_27_distinct_days_in_calendar_order(self, epoch, cycle):
        available = available_phases(epoch, cycle)

        assert len(available) == 27
        assert list(available) == sorted(set(available))

    @pytest.mark.parametrize(
        ("epoch", "february_days"),
        [(1, 28), (1900, 28), (2000, 29), (2026, 28), (2028, 29), (9999, 28)],
    )
    @pytest.mark.parametrize(
        ("cycle", "month_days"),
        [
            (1, 31),
            (2, None),
            (3, 31),
            (4, 30),
            (5, 31),
            (6, 30),
            (7, 31),
            (8, 31),
            (9, 30),
            (10, 31),
            (11, 30),
            (12, 31),
        ],
    )
    def test_available_and_silent_phases_partition_the_real_days(self, epoch, february_days, cycle, month_days):
        expected_days = february_days if month_days is None else month_days

        available = available_phases(epoch, cycle)
        silent = silent_phases(epoch, cycle)

        assert set(available).isdisjoint(silent)
        assert set(available) | set(silent) == set(range(1, expected_days + 1))
        assert list(silent) == sorted(silent)

    @pytest.mark.parametrize("model", ["2", "02", 2])
    def test_both_model_spellings_select_the_same_rules(self, model):
        available = available_phases(2028, 2, orbital_model=model)

        assert 12 not in available
        assert 13 not in available
        assert 29 in available

    def test_rejects_unsupported_model_before_epoch_and_cycle(self):
        with pytest.raises(InvalidOrbitalModelError):
            available_phases(10000, 13, orbital_model="1")

    def test_rejects_epoch_before_cycle(self):
        with pytest.raises(InvalidEpochError):
            available_phases(0, 13)

    def test_rejects_cycle_outside_range(self):
        with pytest.raises(InvalidCycleError):
            available_phases(2026, 0)


REFERENCE_PHASES = [
    (2026, (24, 9, 9)),
    (2027, (16, 25, 4)),
    (2028, (30, 20, 20)),
    (2029, (4, 24, 18, 27, 8, 7, 24, 31, 12, 16, 10, 21)),
]


class TestValidatePhase:
    @pytest.mark.parametrize(
        ("phase", "epoch", "cycle"),
        [(phase, epoch, cycle) for epoch, phases in REFERENCE_PHASES for cycle, phase in enumerate(phases, start=1)],
    )
    def test_accepts_every_reference_observation_phase(self, phase, epoch, cycle):
        validated = validate_phase(phase, epoch, cycle)

        assert validated == phase

    def test_accepts_february_29_in_2000(self):
        validated = validate_phase(29, 2000, 2)

        assert validated == 29

    @pytest.mark.parametrize(
        ("phase", "epoch", "cycle"),
        [
            (0, 2026, 1),
            (-1, 2026, 1),
            (32, 2026, 1),
            (31, 2026, 4),
            (29, 2026, 2),
            (31, 2027, 2),
            (30, 2028, 2),
            (29, 1900, 2),
            (32, 9999, 12),
            (True, 2026, 1),
            ("24", 2026, 1),
            (24.0, 2026, 1),
        ],
    )
    def test_rejects_impossible_date(self, phase, epoch, cycle):
        with pytest.raises(InvalidPhaseError) as excinfo:
            validate_phase(phase, epoch, cycle)

        assert excinfo.value.reason == "impossible"
        assert excinfo.value.cycle == cycle

    @pytest.mark.parametrize(
        ("phase", "epoch", "cycle"),
        [
            (12, 1, 1),
            (29, 1, 1),
            (25, 1900, 2),
            (7, 2000, 2),
            (28, 2000, 2),
            (5, 2026, 1),
            (22, 2026, 1),
            (12, 2028, 2),
            (13, 2028, 2),
            (6, 9999, 12),
            (24, 9999, 12),
        ],
    )
    def test_rejects_silent_phase(self, phase, epoch, cycle):
        with pytest.raises(InvalidPhaseError) as excinfo:
            validate_phase(phase, epoch, cycle)

        assert excinfo.value.reason == "silent"
        assert excinfo.value.cycle == cycle

    @pytest.mark.parametrize("model", ["2", "02", 2])
    def test_both_model_spellings_select_the_same_rules(self, model):
        with pytest.raises(InvalidPhaseError) as excinfo:
            validate_phase(5, 2026, 1, orbital_model=model)

        assert excinfo.value.reason == "silent"

    def test_rejection_is_a_value_error(self):
        with pytest.raises(ValueError):
            validate_phase(31, 2027, 2)

    @pytest.mark.parametrize(("phase", "epoch", "cycle"), [(31, 2026, 4), (22, 2026, 1)])
    def test_rejection_identifies_cycle_without_quoting_the_day(self, phase, epoch, cycle):
        with pytest.raises(InvalidPhaseError) as excinfo:
            validate_phase(phase, epoch, cycle)

        message = str(excinfo.value)
        assert f"Cycle {cycle}" in message
        assert str(phase) not in message

    def test_checks_model_before_epoch_cycle_and_phase(self):
        with pytest.raises(InvalidOrbitalModelError):
            validate_phase(99, 10000, 13, orbital_model="03")

    def test_checks_epoch_before_cycle_and_phase(self):
        with pytest.raises(InvalidEpochError):
            validate_phase(99, 10000, 13)

    def test_checks_cycle_before_phase(self):
        with pytest.raises(InvalidCycleError):
            validate_phase(99, 2026, 13)


CATALOG = "abcdefghijklmnopqrstuvwxyz "

# `café under stars` in NFC and UTF-8, from the reference entries for model 02.
CAFE_UNDER_STARS = bytes.fromhex("63 61 66 C3 A9 20 75 6E 64 65 72 20 73 74 61 72 73")

# Epoch result for `café under stars` in 2026, from the reference argon2 command-line tool:
#   printf '%s' 'café under stars' | argon2 parade/02/y/2026 -id -t 1 -k 2097152 -p 4 -l 32 -v 13 -r
CAFE_UNDER_STARS_2026 = bytes.fromhex("10c59c0da91774b636164253553344f11f56ea1a7290ae7ec61891097a87c484")

JANUARY_2026_AVAILABLE = set(range(1, 32)) - {5, 12, 21, 22}


@pytest.fixture
def argon2_calls(monkeypatch):
    calls = []

    def record(**kwargs):
        calls.append(kwargs)
        return bytes(32)

    monkeypatch.setattr(model02, "hash_secret_raw", record)
    return calls


def _fail_argon2_with(monkeypatch, error):
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise error

    monkeypatch.setattr(model02, "hash_secret_raw", fail)
    return calls


class TestDeriveEpochKey:
    def test_matches_the_reference_argon2id_result(self):
        epoch_key = derive_epoch_key(CAFE_UNDER_STARS, 2026)

        assert epoch_key == CAFE_UNDER_STARS_2026

    def test_rejects_unsupported_model_before_the_calculation(self, argon2_calls):
        with pytest.raises(InvalidOrbitalModelError):
            derive_epoch_key(CAFE_UNDER_STARS, 2026, orbital_model="03")

        assert argon2_calls == []

    @pytest.mark.parametrize("epoch", [0, 10000])
    def test_rejects_epoch_outside_range_before_the_calculation(self, argon2_calls, epoch):
        with pytest.raises(InvalidEpochError):
            derive_epoch_key(CAFE_UNDER_STARS, epoch)

        assert argon2_calls == []

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(HashingError("Memory allocation error"), id="memory-allocation-error"),
            # Under a memory cap just above 2 GiB the memory fits but the four lanes' thread stacks do not.
            pytest.param(HashingError("Threading failure"), id="threading-failure"),
            pytest.param(MemoryError(), id="python-memory-error"),
        ],
    )
    def test_reports_insufficient_memory(self, monkeypatch, error):
        _fail_argon2_with(monkeypatch, error)

        with pytest.raises(InsufficientMemoryError) as excinfo:
            derive_epoch_key(CAFE_UNDER_STARS, 2026)

        assert str(excinfo.value) == "Insufficient memory for orbital model 02 (requires 2 GiB)."

    def test_insufficient_memory_is_a_memory_error(self, monkeypatch):
        _fail_argon2_with(monkeypatch, HashingError("Memory allocation error"))

        with pytest.raises(MemoryError):
            derive_epoch_key(CAFE_UNDER_STARS, 2026)

    def test_never_retries_with_a_smaller_profile(self, monkeypatch):
        calls = _fail_argon2_with(monkeypatch, HashingError("Memory allocation error"))

        with pytest.raises(InsufficientMemoryError):
            derive_epoch_key(CAFE_UNDER_STARS, 2026)

        assert [call["memory_cost"] for call in calls] == [2_097_152]

    def test_passes_other_calculation_failures_through(self, monkeypatch):
        _fail_argon2_with(monkeypatch, HashingError("Output is too short"))

        with pytest.raises(HashingError) as excinfo:
            derive_epoch_key(CAFE_UNDER_STARS, 2026)

        assert not isinstance(excinfo.value, InsufficientMemoryError)


class TestCycleBodyOrder:
    def test_orders_every_catalog_body_once(self):
        order = cycle_body_order(CAFE_UNDER_STARS_2026, 2026, 1)

        assert sorted(order) == sorted(CATALOG)

    @pytest.mark.parametrize("model", ["2", "02", 2])
    def test_january_2026_reference_positions(self, model):
        order = cycle_body_order(CAFE_UNDER_STARS_2026, 2026, 1, orbital_model=model)

        assert (order[0], order[19], order[26]) == (" ", "c", "u")

    def test_rejects_unsupported_model(self):
        with pytest.raises(InvalidOrbitalModelError):
            cycle_body_order(CAFE_UNDER_STARS_2026, 2026, 1, orbital_model="03")

    def test_rejects_epoch_outside_range(self):
        with pytest.raises(InvalidEpochError):
            cycle_body_order(CAFE_UNDER_STARS_2026, 10000, 1)

    def test_rejects_cycle_outside_range(self):
        with pytest.raises(InvalidCycleError):
            cycle_body_order(CAFE_UNDER_STARS_2026, 2026, 13)


class TestPairCycle:
    @pytest.mark.parametrize(("phase", "body"), [(1, " "), (24, "c"), (31, "u")])
    def test_january_2026_reference_days(self, phase, body):
        _, day_to_body = pair_cycle(CAFE_UNDER_STARS_2026, 2026, 1)

        assert day_to_body[phase] == body

    @pytest.mark.parametrize(("cycle", "body", "phase"), [(1, "c", 24), (2, "a", 9), (3, "t", 9)])
    def test_reference_chart_cat_in_2026(self, cycle, body, phase):
        body_to_day, _ = pair_cycle(CAFE_UNDER_STARS_2026, 2026, cycle)

        assert body_to_day[body] == phase

    def test_pairs_every_available_day_with_one_catalog_body(self):
        _, day_to_body = pair_cycle(CAFE_UNDER_STARS_2026, 2026, 1)

        assert set(day_to_body) == JANUARY_2026_AVAILABLE
        assert sorted(day_to_body.values()) == sorted(CATALOG)

    def test_uses_the_same_pairs_in_both_directions(self):
        body_to_day, day_to_body = pair_cycle(CAFE_UNDER_STARS_2026, 2026, 1)

        assert {day: body for body, day in body_to_day.items()} == day_to_body

    def test_rejects_unsupported_model(self):
        with pytest.raises(InvalidOrbitalModelError):
            pair_cycle(CAFE_UNDER_STARS_2026, 2026, 1, orbital_model="1")
