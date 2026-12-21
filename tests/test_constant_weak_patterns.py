"""Declining whitespace and trivial repetitions in a constant for a new observation, and reading with one anyway."""

from __future__ import annotations

import re

import pytest

from parade import observatory
from parade.constant import validate_new_gravitational_constant
from parade.errors import WeakGravitationalConstantError
from parade.observatory import interpret_phase, read_constellation_chart
from tests.fake_terminal import keystrokes
from tests.test_cli import EPOCH_REMINDER
from tests.test_constant_confirmation import (
    CAFE_BYTES,
    CAFE_COMPOSED,
    CAFE_DECOMPOSED,
    CONSTANT_PROMPT,
    CREATIONS,
    DISMISS,
    PAIR,
    _create,
    _results,
    _session,
)
from tests.test_observatory import CAFE_UNDER_STARS_2026

TOO_SHORT = "Gravitational constant must be at least 16 characters."
WHITESPACE_ONLY = "Gravitational constant must contain more than whitespace."
REPEATED_CHARACTER = "Gravitational constant must not repeat one character throughout."
REPEATED_SEQUENCE = "Gravitational constant must not repeat a short sequence throughout."
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids."

# Entries an observer can type at the protected terminal, which ignores control characters such as a tab.
TYPED_REJECTIONS = [
    pytest.param(" " * 16, WHITESPACE_ONLY, id="16 spaces"),
    pytest.param("\u00a0" * 16, WHITESPACE_ONLY, id="16 no-break spaces"),
    pytest.param(" \u3000" * 8, WHITESPACE_ONLY, id="spaces and ideographic spaces"),
    pytest.param("a" * 16, REPEATED_CHARACTER, id="16 copies of a"),
    pytest.param("0" * 64, REPEATED_CHARACTER, id="64 zeroes"),
    pytest.param("abcabcabcabcabcabc", REPEATED_SEQUENCE, id="abc six times"),
    pytest.param("abababababababab", REPEATED_SEQUENCE, id="ab eight times"),
    pytest.param("1234123412341234", REPEATED_SEQUENCE, id="1234 four times"),
    pytest.param("abcabcabcabcabca", REPEATED_SEQUENCE, id="abc with a partial last repetition"),
]
REJECTIONS = [
    *TYPED_REJECTIONS,
    pytest.param("\t" * 16, WHITESPACE_ONLY, id="16 tabs"),
    pytest.param(" \t" * 8, WHITESPACE_ONLY, id="spaces and tabs"),
    pytest.param(" \u2003\t\u00a0" * 4, WHITESPACE_ONLY, id="mixed unicode whitespace"),
    pytest.param("e\u0301" * 16, REPEATED_CHARACTER, id="16 decomposed accents"),
    pytest.param("ab " * 6, REPEATED_SEQUENCE, id="ab and a space six times"),
    pytest.param("abcdefghabcdefgh", REPEATED_SEQUENCE, id="eight characters twice"),
]
REASONS = {
    WHITESPACE_ONLY: "whitespace_only",
    REPEATED_CHARACTER: "repeated_character",
    REPEATED_SEQUENCE: "repeated_sequence",
}
ACCEPTED = [
    pytest.param(CAFE_COMPOSED, id="cafe under stars"),
    pytest.param("alpha beta gamma", id="alpha beta gamma"),
    pytest.param("  starlight over calm water  ", id="leading and trailing spaces"),
    pytest.param("aaaaaaaaaaaaaaab", id="one different last character"),
    pytest.param("abcdefghiabcdefghi", id="nine characters twice"),
]
PREVIOUSLY_USED = [
    pytest.param("a" * 16, b"a" * 16, id="16 copies of a"),
    pytest.param("0" * 64, b"0" * 64, id="64 zeroes"),
    pytest.param("abcabcabcabcabcabc", b"abcabcabcabcabcabc", id="abc six times"),
    pytest.param(" " * 16, b" " * 16, id="16 spaces"),
    pytest.param("\u00a0" * 16, b"\xc2\xa0" * 16, id="16 no-break spaces"),
]


@pytest.fixture
def epoch_calculations(monkeypatch):
    """Record the constant and epoch of each epoch calculation and serve the recorded 2026 result."""
    calculations = []

    def calculate(normalized_constant_bytes, epoch, **kwargs):
        calculations.append((normalized_constant_bytes, epoch))
        return CAFE_UNDER_STARS_2026

    monkeypatch.setattr(observatory, "derive_epoch_key", calculate)
    return calculations


class TestNewConstantPatterns:
    @pytest.mark.parametrize(("phrase", "message"), REJECTIONS)
    def test_repetitive_entry_is_refused_without_quoting_it(self, phrase, message):
        with pytest.raises(WeakGravitationalConstantError) as caught:
            validate_new_gravitational_constant(phrase)

        assert caught.value.args == (message,)
        assert caught.value.reason == REASONS[message]

    @pytest.mark.parametrize("phrase", [" " * 15, "a" * 15, "abcabcabcabcabc"], ids=["spaces", "a", "abc"])
    def test_short_repetitive_entry_is_refused_for_its_length(self, phrase):
        with pytest.raises(WeakGravitationalConstantError) as caught:
            validate_new_gravitational_constant(phrase)

        assert caught.value.reason == "too_short"

    @pytest.mark.parametrize("phrase", ACCEPTED)
    def test_nonrepeating_phrase_keeps_its_spaces(self, phrase):
        assert validate_new_gravitational_constant(phrase) == phrase

    def test_decomposed_accent_in_a_nonrepeating_phrase_is_accepted_as_nfc_text(self):
        assert validate_new_gravitational_constant(CAFE_DECOMPOSED) == "caf\u00e9 under stars"


@pytest.mark.parametrize("creation", CREATIONS, ids=lambda creation: creation.command)
class TestNewObservationPatterns:
    @pytest.mark.parametrize(("phrase", "message"), TYPED_REJECTIONS)
    def test_repetitive_entry_is_asked_for_again_before_confirmation(
        self, capsys, epoch_calculations, creation, phrase, message
    ):
        session = _create(capsys, creation, phrase, CAFE_COMPOSED, CAFE_COMPOSED)

        assert session.status == 0
        assert session.screen == creation.opening + CONSTANT_PROMPT + message + "\n" + PAIR + creation.closing
        assert session.output == ""
        assert epoch_calculations == [(CAFE_BYTES, 2026)]

    @pytest.mark.parametrize(
        ("phrase", "constant_bytes"),
        [
            ("alpha beta gamma", b"alpha beta gamma"),
            ("  starlight over calm water  ", b"  starlight over calm water  "),
        ],
        ids=["alpha beta gamma", "leading and trailing spaces"],
    )
    def test_nonrepeating_phrase_is_used_with_its_spaces(
        self, capsys, epoch_calculations, creation, phrase, constant_bytes
    ):
        session = _create(capsys, creation, phrase, phrase)

        assert session.status == 0
        assert session.screen == creation.opening + PAIR + creation.closing
        assert epoch_calculations == [(constant_bytes, 2026)]


CHART_OPENING = EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n" + CONSTANT_PROMPT + WHITESPACE_ONLY + "\n" + PAIR
CONSTELLATION_PROMPT = "Constellation for epoch 2026: \n"
COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): \n"
MONTH_ROW = re.compile(r"(\w+) +\d+")


class TestVoidsAfterARefusedConstant:
    def test_single_void_is_charted(self, capsys, epoch_calculations):
        keys = keystrokes("02", "2026", " " * 16, CAFE_COMPOSED, CAFE_COMPOSED, " ", "", "")

        session = _session(capsys, "chart", keys)

        assert session.status == 0
        assert session.screen == (
            CHART_OPENING
            + CONSTELLATION_PROMPT
            + f"Epoch 2026    Orbital model 02\nJanuary      1\n{COPY_CHECK_PROMPT}Constellation for epoch 2027: \n"
        )
        assert epoch_calculations == [(CAFE_BYTES, 2026)]

    def test_constellation_of_voids_is_charted_one_month_per_void(self, capsys, epoch_calculations):
        keys = keystrokes("02", "2026", " " * 16, CAFE_COMPOSED, CAFE_COMPOSED, "   ", "", "")

        session = _session(capsys, "chart", keys)

        assert session.status == 0
        assert session.screen.startswith(CHART_OPENING + CONSTELLATION_PROMPT + "Epoch 2026    Orbital model 02\n")
        assert CONSTELLATION_CORRECTION not in session.screen
        rows = (
            session.screen.split("Epoch 2026    Orbital model 02\n")[1]
            .split(f"\n{COPY_CHECK_PROMPT}Constellation for epoch 2027: \n")[0]
            .splitlines()
        )
        assert [MONTH_ROW.fullmatch(row).group(1) for row in rows] == ["January", "February", "March"]
        assert rows[0] == "January      1"
        assert epoch_calculations == [(CAFE_BYTES, 2026)]


class TestReadingWithARepetitiveConstant:
    @pytest.mark.parametrize(("constant", "constant_bytes"), PREVIOUSLY_USED)
    def test_interpret_asks_once_and_reads_the_phase(self, capsys, epoch_calculations, constant, constant_bytes):
        session = _session(capsys, "interpret", keystrokes("02", "2026", "3", constant, "9") + DISMISS)

        assert session.status == 0
        assert session.screen == (
            "Orbital model: 02\nEpoch: 2026\nCycle: 3\nGravitational constant: \nPhase: 9\n"
            + _results('Epoch 2026    Cycle 3    Phase 9    "t"')
        )
        assert epoch_calculations == [(constant_bytes, 2026)]

    @pytest.mark.parametrize(("constant", "constant_bytes"), PREVIOUSLY_USED)
    def test_read_asks_once_and_reads_the_chart(self, capsys, epoch_calculations, constant, constant_bytes):
        session = _session(capsys, "read", keystrokes("02", "2026", constant, "24,9,9", "") + DISMISS)

        assert session.status == 0
        assert session.screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\nPhases for epoch 2027: \n" + _results('Epoch 2026    "cat"')
        )
        assert epoch_calculations == [(constant_bytes, 2026)]

    @pytest.mark.parametrize(("constant", "constant_bytes"), PREVIOUSLY_USED)
    def test_interpret_phase_uses_the_constant(self, epoch_calculations, constant, constant_bytes):
        body = interpret_phase(9, 2026, 3, constant)

        assert body == "t"
        assert epoch_calculations == [(constant_bytes, 2026)]

    @pytest.mark.parametrize(("constant", "constant_bytes"), PREVIOUSLY_USED)
    def test_read_constellation_chart_uses_the_constant(self, epoch_calculations, constant, constant_bytes):
        constellation = read_constellation_chart([24, 9, 9], 2026, constant)

        assert constellation == "cat"
        assert epoch_calculations == [(constant_bytes, 2026)]
