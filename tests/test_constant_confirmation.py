"""Choosing and confirming a gravitational constant for a new observation, and reading with any accepted one."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from parade import observatory
from parade.cli import main
from parade.constant import normalize_gravitational_constant_text, validate_new_gravitational_constant
from parade.errors import UnsupportedUnicodeError, WeakGravitationalConstantError
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS_2026

CAFE_COMPOSED = "caf\u00e9 under stars"
CAFE_DECOMPOSED = "cafe\u0301 under stars"
# Sixteen code points, but only fifteen characters once the accent is composed.
CAFE_DECOMPOSED_FIFTEEN = "cafe\u0301 under star"
CAFE_BYTES = bytes.fromhex("63 61 66 C3 A9 20 75 6E 64 65 72 20 73 74 61 72 73")
TOO_SHORT = "Gravitational constant must be at least 16 characters."
MISMATCH = "Gravitational constants do not match. Enter both again.\n"
UNSUPPORTED_CHARACTER = (
    "Unsupported character in gravitational constant. "
    "Update the observatory software and keep the orbital model printed on the chart.\n"
)
CONSTANT_PROMPT = "Gravitational constant: \n"
PAIR = CONSTANT_PROMPT + "Confirm gravitational constant: \n"
DISMISS = ["ENTER"]


class TestNewConstantLength:
    def test_decomposed_sixteen_code_point_entry_normalizes_to_fifteen_characters(self):
        normalized = normalize_gravitational_constant_text(CAFE_DECOMPOSED_FIFTEEN)

        assert len(normalized) == 15
        assert normalized == "caf\u00e9 under star"

    @pytest.mark.parametrize(
        "phrase",
        ["", "quiet comet pat", "caf\u00e9 under star", CAFE_DECOMPOSED_FIFTEEN],
        ids=["empty", "15 ascii", "15 composed", "16 code points, 15 after nfc"],
    )
    def test_fewer_than_16_characters_after_nfc_are_refused_without_quoting_the_entry(self, phrase):
        with pytest.raises(WeakGravitationalConstantError) as caught:
            validate_new_gravitational_constant(phrase)

        assert caught.value.args == (TOO_SHORT,)
        assert caught.value.reason == "too_short"

    @pytest.mark.parametrize(
        ("phrase", "text"),
        [
            ("quiet comet path", "quiet comet path"),
            ("nightjarsmoonlit", "nightjarsmoonlit"),
            (CAFE_COMPOSED, "caf\u00e9 under stars"),
            (CAFE_DECOMPOSED, "caf\u00e9 under stars"),
        ],
        ids=["16 ascii with spaces", "16 lowercase letters", "16 composed", "17 code points, 16 after nfc"],
    )
    def test_16_characters_after_nfc_are_accepted_as_nfc_text(self, phrase, text):
        assert validate_new_gravitational_constant(phrase) == text

    def test_capitals_digits_and_punctuation_are_not_required(self):
        text = validate_new_gravitational_constant("all lowercase ok")

        assert text == "all lowercase ok"

    @pytest.mark.parametrize("phrase", ["ab\u0378", CAFE_COMPOSED + "\u0378"], ids=["short", "long"])
    def test_unassigned_code_point_stops_before_the_length_check(self, phrase):
        with pytest.raises(UnsupportedUnicodeError):
            validate_new_gravitational_constant(phrase)


def _results(*rows: str) -> str:
    return "Observation results\n\n" + "".join(f"{row}\n" for row in rows) + "\nPress Enter to exit"


@dataclass(frozen=True)
class Creation:
    """A command that makes a new observation, split around its gravitational constant."""

    command: str
    before: list[str]
    after: list[str]
    opening: str
    closing: str


CREATIONS = [
    Creation(
        "observe",
        ["02", "2026", "1"],
        ["c"],
        EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\nCycle: 1\n",
        "Celestial body: \n" + _results("Epoch 2026    Cycle 1    Phase 24"),
    ),
    Creation(
        "chart",
        ["02", "2026"],
        ["cat", "", ""],
        EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n",
        "Constellation for epoch 2026: \n"
        "Epoch 2026    Orbital model 02\n"
        "January     24\n"
        "February     9\n"
        "March        9\n"
        "Copy check (enter copied phases, or press Enter to skip): \n"
        "Constellation for epoch 2027: \n",
    ),
]
MISMATCHES = [
    pytest.param(CAFE_COMPOSED, "cafe under stars", id="plain e"),
    pytest.param("Caf\u00e9 under stars", CAFE_COMPOSED, id="case"),
    pytest.param(" caf\u00e9 under stars", CAFE_COMPOSED, id="leading space"),
    pytest.param(CAFE_COMPOSED, "caf\u00e9 under stars ", id="trailing space"),
    pytest.param("caf\u00e9  under stars", CAFE_COMPOSED, id="internal space"),
    pytest.param(CAFE_COMPOSED, "caf\u00e9 under stars!", id="punctuation"),
]


@dataclass(frozen=True)
class Session:
    status: int
    screen: str
    output: str
    backend: FakeTerminalBackend


@pytest.fixture
def epoch_calculations(monkeypatch):
    """Record the constant and epoch of each epoch calculation and serve the recorded 2026 result."""
    calculations = []

    def calculate(normalized_constant_bytes, epoch, **kwargs):
        calculations.append((normalized_constant_bytes, epoch))
        return CAFE_UNDER_STARS_2026

    monkeypatch.setattr(observatory, "derive_epoch_key", calculate)
    return calculations


def _session(capsys, command: str, keys: list[str]) -> Session:
    backend = FakeTerminalBackend(keys=keys)

    status = main([command], terminal=lambda: backend)

    captured = capsys.readouterr()
    return Session(status, backend.screen, captured.out + captured.err + backend.normal_screen, backend)


def _create(capsys, creation: Creation, *constants: str) -> Session:
    keys = keystrokes(*creation.before, *constants, *creation.after) + DISMISS
    return _session(capsys, creation.command, keys)


@pytest.mark.parametrize("creation", CREATIONS, ids=lambda creation: creation.command)
class TestNewObservationConstant:
    @pytest.mark.parametrize(
        ("first", "second"),
        [(CAFE_COMPOSED, CAFE_COMPOSED), (CAFE_COMPOSED, CAFE_DECOMPOSED), (CAFE_DECOMPOSED, CAFE_COMPOSED)],
        ids=["identical", "composed then decomposed", "decomposed then composed"],
    )
    def test_matching_confirmation_shows_the_results(self, capsys, epoch_calculations, creation, first, second):
        session = _create(capsys, creation, first, second)

        assert session.status == 0
        assert session.screen == creation.opening + PAIR + creation.closing
        assert epoch_calculations == [(CAFE_BYTES, 2026)]

    @pytest.mark.parametrize(("first", "second"), MISMATCHES)
    def test_mismatch_asks_for_both_entries_again_before_any_phase(
        self, capsys, epoch_calculations, creation, first, second
    ):
        session = _create(capsys, creation, first, second, CAFE_COMPOSED, CAFE_COMPOSED)

        assert session.status == 0
        assert session.screen == creation.opening + PAIR + MISMATCH + PAIR + creation.closing
        assert epoch_calculations == [(CAFE_BYTES, 2026)]

    @pytest.mark.parametrize(("first", "second"), MISMATCHES)
    def test_mismatched_entries_never_leave_the_terminal(self, capsys, epoch_calculations, creation, first, second):
        session = _create(capsys, creation, first, second, CAFE_COMPOSED, CAFE_COMPOSED)

        assert session.output == ""

    @pytest.mark.parametrize(
        "phrase", ["", "quiet comet pat", CAFE_DECOMPOSED_FIFTEEN], ids=["empty", "15 ascii", "15 after nfc"]
    )
    def test_short_entry_is_asked_for_again_before_confirmation(self, capsys, epoch_calculations, creation, phrase):
        session = _create(capsys, creation, phrase, CAFE_COMPOSED, CAFE_COMPOSED)

        assert session.status == 0
        assert session.screen == creation.opening + CONSTANT_PROMPT + TOO_SHORT + "\n" + PAIR + creation.closing
        assert session.output == ""
        assert epoch_calculations == [(CAFE_BYTES, 2026)]

    def test_16_lowercase_characters_are_enough(self, capsys, epoch_calculations, creation):
        session = _create(capsys, creation, "quiet comet path", "quiet comet path")

        assert session.status == 0
        assert session.screen == creation.opening + PAIR + creation.closing
        assert epoch_calculations == [(b"quiet comet path", 2026)]

    def test_unassigned_code_point_in_confirmation_stops_before_calculation(self, capsys, epoch_calculations, creation):
        session = _session(
            capsys, creation.command, keystrokes(*creation.before, CAFE_COMPOSED, CAFE_COMPOSED + "\u0378")
        )

        assert session.status == 1
        assert session.screen == creation.opening + PAIR
        assert session.output == UNSUPPORTED_CHARACTER
        assert epoch_calculations == []

    def test_unassigned_code_point_in_a_short_entry_stops_instead_of_asking_again(
        self, capsys, epoch_calculations, creation
    ):
        keys = keystrokes(*creation.before, "ab\u0378", CAFE_COMPOSED, CAFE_COMPOSED)

        session = _session(capsys, creation.command, keys)

        assert session.status == 1
        assert session.screen == creation.opening + CONSTANT_PROMPT
        assert session.output == UNSUPPORTED_CHARACTER
        assert epoch_calculations == []


class TestReadingConstant:
    @pytest.mark.parametrize(
        ("command", "entries", "screen"),
        [
            (
                "interpret",
                ["02", "2026", "3", "abc", "9"],
                "Orbital model: 02\nEpoch: 2026\nCycle: 3\nGravitational constant: \nPhase: 9\n"
                + _results('Epoch 2026    Cycle 3    Phase 9    "t"'),
            ),
            (
                "read",
                ["02", "2026", "abc", "24,9,9", ""],
                "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
                "Phases for epoch 2026: 24,9,9\nPhases for epoch 2027: \n" + _results('Epoch 2026    "cat"'),
            ),
        ],
    )
    def test_short_constant_is_asked_for_once(self, capsys, epoch_calculations, command, entries, screen):
        session = _session(capsys, command, keystrokes(*entries) + DISMISS)

        assert session.status == 0
        assert session.screen == screen
        assert epoch_calculations == [(b"abc", 2026)]

    @pytest.mark.parametrize(
        ("command", "entries"), [("interpret", ["02", "2026", "3", "ab\u0378"]), ("read", ["02", "2026", "ab\u0378"])]
    )
    def test_unassigned_code_point_in_a_short_constant_stops_before_calculation(
        self, capsys, epoch_calculations, command, entries
    ):
        session = _session(capsys, command, keystrokes(*entries))

        assert session.status == 1
        assert session.screen.endswith(CONSTANT_PROMPT)
        assert session.output == UNSUPPORTED_CHARACTER
        assert epoch_calculations == []
