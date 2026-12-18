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


class TestSafeMessages:
    def test_phase_error_message_omits_cycle_details(self):
        error = InvalidPhaseError("Enter a day or ? for February.", cycle=2, reason="empty")

        assert str(error) == "Enter a day or ? for February."
        assert (error.cycle, error.reason) == (2, "empty")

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
