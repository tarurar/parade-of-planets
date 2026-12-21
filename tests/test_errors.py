import importlib

import pytest

from parade.errors import (
    AlternateScreenRequiredError,
    HiddenInputRequiredError,
    InsufficientMemoryError,
    InvalidConstellationError,
    InvalidCycleError,
    InvalidEpochError,
    InvalidOrbitalModelError,
    InvalidPhaseError,
    ParadeError,
    ProtectionLostError,
    TerminalProtectionError,
    UnsupportedUnicodeError,
    WeakGravitationalConstantError,
)


class TestErrorFamilies:
    @pytest.mark.parametrize(
        ("error_type", "family"),
        [
            (InvalidOrbitalModelError, ValueError),
            (InvalidEpochError, ValueError),
            (InvalidCycleError, ValueError),
            (InvalidPhaseError, ValueError),
            (InvalidConstellationError, ValueError),
            (UnsupportedUnicodeError, ValueError),
            (WeakGravitationalConstantError, ValueError),
            (InsufficientMemoryError, MemoryError),
            (TerminalProtectionError, ParadeError),
            (AlternateScreenRequiredError, TerminalProtectionError),
            (HiddenInputRequiredError, TerminalProtectionError),
            (ProtectionLostError, TerminalProtectionError),
        ],
    )
    def test_belongs_to_its_family(self, error_type, family):
        assert issubclass(error_type, family)
        assert issubclass(error_type, ParadeError)

    def test_terminal_protection_is_not_an_entry_error(self):
        assert not issubclass(TerminalProtectionError, ValueError)

    @pytest.mark.parametrize(
        ("module", "name", "expected", "trigger"),
        [
            pytest.param(
                "parade.model02",
                "InvalidOrbitalModelError",
                InvalidOrbitalModelError,
                lambda: importlib.import_module("parade.model02").parse_orbital_model("01"),
                id="invalid-model",
            ),
            pytest.param(
                "parade.model02",
                "InvalidEpochError",
                InvalidEpochError,
                lambda: importlib.import_module("parade.model02").validate_epoch(0),
                id="invalid-epoch",
            ),
            pytest.param(
                "parade.model02",
                "InvalidCycleError",
                InvalidCycleError,
                lambda: importlib.import_module("parade.model02").validate_cycle(13),
                id="invalid-cycle",
            ),
            pytest.param(
                "parade.model02",
                "InvalidPhaseError",
                InvalidPhaseError,
                lambda: importlib.import_module("parade.model02").validate_phase(31, 2026, 2),
                id="invalid-phase",
            ),
            pytest.param(
                "parade.constant",
                "UnsupportedUnicodeError",
                UnsupportedUnicodeError,
                lambda: importlib.import_module("parade.constant").normalize_gravitational_constant("\u0378"),
                id="unsupported-unicode",
            ),
        ],
    )
    def test_observation_modules_raise_the_shared_errors(self, module, name, expected, trigger):
        assert getattr(importlib.import_module(module), name) is expected

        with pytest.raises(expected) as caught:
            trigger()

        assert type(caught.value) is expected
        assert isinstance(caught.value, ParadeError)


class TestSafeMessages:
    def test_constellation_error_message_omits_position_details(self):
        error = InvalidConstellationError("A constellation holds at most twelve bodies.", reason="count", position=13)

        assert str(error) == "A constellation holds at most twelve bodies."
        assert (error.reason, error.position) == ("count", 13)

    def test_constellation_error_position_is_optional(self):
        error = InvalidConstellationError("Enter at least one celestial body.", reason="empty")

        assert error.position is None

    def test_weak_constant_message_omits_reason(self):
        error = WeakGravitationalConstantError("Choose a longer gravitational constant.", reason="too_short")

        assert str(error) == "Choose a longer gravitational constant."
        assert error.reason == "too_short"

    def test_alternate_screen_error_tells_the_observer_what_to_do(self):
        error = AlternateScreenRequiredError()

        assert str(error) == "Alternate screen required. Run this command in a terminal that supports it."

    def test_hidden_input_error_tells_the_observer_what_to_do(self):
        error = HiddenInputRequiredError()

        assert str(error) == "Hidden input required. Run this command in a terminal that can hide input."

    @pytest.mark.parametrize(
        ("protection", "message"),
        [
            ("alternate_screen", "Alternate screen lost during observation. Session stopped."),
            ("hidden_input", "Hidden input lost during observation. Session stopped."),
        ],
    )
    def test_lost_protection_error_names_the_protection(self, protection, message):
        error = ProtectionLostError(protection)

        assert str(error) == message
        assert error.protection == protection
