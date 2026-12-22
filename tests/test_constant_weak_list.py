"""Checking new gravitational constants against a bundled offline list, without affecting readings."""

from __future__ import annotations

import socket
import unicodedata

import pytest

from parade import observatory, weak_constants
from parade.constant import normalize_gravitational_constant, validate_new_gravitational_constant
from parade.errors import UnsupportedUnicodeError, WeakGravitationalConstantError
from parade.observatory import interpret_phase, read_constellation_chart
from parade.session import run_interpret, run_read
from parade.terminal import ProtectedTerminal
from parade.weak_constants import COMMON_WEAK_CONSTANTS
from tests.fake_terminal import FakeTerminalBackend, keystrokes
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

COMMON_PHRASE = "That gravitational constant is too common. Choose another phrase."
# Fictional accented phrase used to test NFC/NFD equivalence against the list.
ACCENTED_LISTED_NFC = "r\u00e9sum\u00e9 password12"
ACCENTED_LISTED_NFD = "re\u0301sume\u0301 password12"

LONGER_CONTAINING_LISTED = [
    pytest.param("correct horse battery staple in autumn", id="correct horse battery staple extended"),
    pytest.param("my password12345678 under dark skies", id="password12345678 extended"),
    pytest.param("the quick brown fox watched jupiter", id="quick brown fox extended"),
    pytest.param("parade of planets over quiet seas", id="parade of planets extended"),
    pytest.param("gravitational constant from 2026", id="gravitational constant extended"),
    pytest.param("0123456789abcdef" * 4, id="64 hex chars containing listed prefix"),
]
DISTINCT_VARIANTS = [
    pytest.param("Correct horse battery staple", id="case differs"),
    pytest.param(" password12345678", id="leading space"),
    pytest.param("password12345678 ", id="trailing space"),
    pytest.param("password12345678!", id="trailing punctuation"),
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


@pytest.fixture
def no_network(monkeypatch):
    def forbid(*args, **kwargs):
        raise AssertionError("weak constant lookup must stay offline")

    monkeypatch.setattr(socket, "socket", forbid)
    monkeypatch.setattr(socket, "create_connection", forbid)


class TestBundledWeakList:
    def test_is_a_nonempty_frozenset_of_nfc_phrases_at_least_16_chars(self):
        assert isinstance(COMMON_WEAK_CONSTANTS, frozenset)
        assert COMMON_WEAK_CONSTANTS
        for entry in COMMON_WEAK_CONSTANTS:
            assert entry == unicodedata.normalize("NFC", entry)
            assert len(entry) >= 16

    def test_reference_constant_is_not_listed(self):
        assert CAFE_COMPOSED not in COMMON_WEAK_CONSTANTS


class TestNewConstantWeakList:
    @pytest.mark.parametrize("phrase", sorted(COMMON_WEAK_CONSTANTS))
    @pytest.mark.usefixtures("no_network")
    def test_listed_phrase_is_refused_with_safe_fixed_message(self, phrase):
        with pytest.raises(WeakGravitationalConstantError) as caught:
            validate_new_gravitational_constant(phrase)

        assert caught.value.args == (COMMON_PHRASE,)
        assert caught.value.reason == "common_phrase"

    @pytest.mark.parametrize(
        "phrase",
        ["correct horse battery staple", "password12345678", "1234567890123456", "qwertyuiopasdfgh"],
    )
    @pytest.mark.usefixtures("no_network")
    def test_well_known_phrase_is_rejected_without_echoing_it(self, phrase):
        with pytest.raises(WeakGravitationalConstantError) as caught:
            validate_new_gravitational_constant(phrase)

        assert caught.value.reason == "common_phrase"
        assert phrase not in str(caught.value)

    @pytest.mark.usefixtures("no_network")
    def test_decomposed_spelling_of_listed_nfc_phrase_is_rejected(self, monkeypatch):
        monkeypatch.setattr(weak_constants, "COMMON_WEAK_CONSTANTS", frozenset({ACCENTED_LISTED_NFC}))

        with pytest.raises(WeakGravitationalConstantError) as caught:
            validate_new_gravitational_constant(ACCENTED_LISTED_NFD)

        assert caught.value.args == (COMMON_PHRASE,)
        assert caught.value.reason == "common_phrase"

    @pytest.mark.parametrize("phrase", LONGER_CONTAINING_LISTED)
    @pytest.mark.usefixtures("no_network")
    def test_longer_phrase_containing_listed_phrase_is_accepted(self, phrase):
        assert validate_new_gravitational_constant(phrase) == phrase

    @pytest.mark.parametrize("phrase", DISTINCT_VARIANTS)
    @pytest.mark.usefixtures("no_network")
    def test_case_spaces_and_punctuation_remain_significant(self, phrase):
        assert validate_new_gravitational_constant(phrase) == phrase

    def test_unassigned_code_point_stops_before_weak_list_check(self, monkeypatch):
        class _ForbiddenLookup:
            def __contains__(self, item: object) -> bool:
                raise AssertionError("weak list consulted before Unicode check")

        monkeypatch.setattr(weak_constants, "COMMON_WEAK_CONSTANTS", _ForbiddenLookup())

        with pytest.raises(UnsupportedUnicodeError):
            validate_new_gravitational_constant("password12345678\u0378")


@pytest.mark.parametrize("creation", CREATIONS, ids=lambda creation: creation.command)
@pytest.mark.usefixtures("no_network")
class TestNewObservationWeakList:
    @pytest.mark.parametrize(
        "phrase",
        ["correct horse battery staple", "password12345678", "gravitational constant"],
    )
    def test_listed_phrase_is_asked_for_again_before_confirmation_or_calculation(
        self, capsys, epoch_calculations, creation, phrase
    ):
        session = _create(capsys, creation, phrase, CAFE_COMPOSED, CAFE_COMPOSED)

        assert session.status == 0
        assert session.screen == creation.opening + CONSTANT_PROMPT + COMMON_PHRASE + "\n" + PAIR + creation.closing
        assert session.output == ""
        assert epoch_calculations == [(CAFE_BYTES, 2026)]

    def test_decomposed_listed_phrase_is_asked_for_again_without_echoing_it(
        self, capsys, monkeypatch, epoch_calculations, creation
    ):
        monkeypatch.setattr(weak_constants, "COMMON_WEAK_CONSTANTS", COMMON_WEAK_CONSTANTS | {CAFE_COMPOSED})

        session = _create(
            capsys, creation, CAFE_DECOMPOSED, "violet tide over quiet harbors", "violet tide over quiet harbors"
        )

        assert session.status == 0
        assert session.screen == creation.opening + CONSTANT_PROMPT + COMMON_PHRASE + "\n" + PAIR + creation.closing
        assert CAFE_DECOMPOSED not in session.screen
        assert CAFE_COMPOSED not in session.screen
        assert session.output == ""
        assert epoch_calculations == [(b"violet tide over quiet harbors", 2026)]

    @pytest.mark.parametrize(
        "phrase",
        ["correct horse battery staple in autumn", "my password12345678 under dark skies"],
    )
    def test_longer_phrase_containing_listed_phrase_is_accepted(self, capsys, epoch_calculations, creation, phrase):
        session = _create(capsys, creation, phrase, phrase)

        assert session.status == 0
        assert session.screen == creation.opening + PAIR + creation.closing
        assert session.output == ""
        assert epoch_calculations == [(phrase.encode("utf-8"), 2026)]


class TestReadingIgnoresWeakList:
    def test_normalization_never_consults_weak_list(self, monkeypatch):
        class _ForbiddenLookup:
            def __contains__(self, item: object) -> bool:
                raise AssertionError("weak list consulted during normalization")

        monkeypatch.setattr(weak_constants, "COMMON_WEAK_CONSTANTS", _ForbiddenLookup())

        assert normalize_gravitational_constant("correct horse battery staple") == b"correct horse battery staple"

    def test_existing_chart_gives_same_real_reading_before_and_after_list_update(self, monkeypatch):
        assert validate_new_gravitational_constant(CAFE_COMPOSED) == CAFE_COMPOSED
        before = read_constellation_chart([24, 9, 9], 2026, CAFE_COMPOSED)

        monkeypatch.setattr(weak_constants, "COMMON_WEAK_CONSTANTS", COMMON_WEAK_CONSTANTS | {CAFE_COMPOSED})
        with pytest.raises(WeakGravitationalConstantError) as caught:
            validate_new_gravitational_constant(CAFE_COMPOSED)
        after = read_constellation_chart([24, 9, 9], 2026, CAFE_COMPOSED)

        assert caught.value.reason == "common_phrase"
        assert before == "cat"
        assert after == before

    @pytest.mark.parametrize("constant", [CAFE_COMPOSED, CAFE_DECOMPOSED], ids=["composed", "decomposed"])
    def test_interpret_phase_and_sessions_give_same_reading_after_list_update(
        self, capsys, monkeypatch, epoch_calculations, constant
    ):
        before_body = interpret_phase(9, 2026, 3, constant)
        before_read = _session(capsys, "read", keystrokes("02", "2026", constant, "24,9,9", "") + DISMISS)
        before_interpret = _session(capsys, "interpret", keystrokes("02", "2026", "3", constant, "9") + DISMISS)

        monkeypatch.setattr(weak_constants, "COMMON_WEAK_CONSTANTS", COMMON_WEAK_CONSTANTS | {CAFE_COMPOSED})
        after_body = interpret_phase(9, 2026, 3, constant)
        after_read_backend = FakeTerminalBackend(keys=keystrokes("02", "2026", constant, "24,9,9", "") + DISMISS)
        after_interpret_backend = FakeTerminalBackend(keys=keystrokes("02", "2026", "3", constant, "9") + DISMISS)
        with ProtectedTerminal(after_read_backend) as terminal:
            run_read(terminal)
        with ProtectedTerminal(after_interpret_backend) as terminal:
            run_interpret(terminal)

        expected_read_screen = (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\nPhases for epoch 2027: \n" + _results('Epoch 2026    "cat"')
        )
        expected_interpret_screen = (
            "Orbital model: 02\nEpoch: 2026\nCycle: 3\nGravitational constant: \nPhase: 9\n"
            + _results('Epoch 2026    Cycle 3    Phase 9    "t"')
        )
        assert before_body == after_body == "t"
        assert before_read.status == 0
        assert before_read.screen == expected_read_screen
        assert after_read_backend.screen == expected_read_screen
        assert before_interpret.status == 0
        assert before_interpret.screen == expected_interpret_screen
        assert after_interpret_backend.screen == expected_interpret_screen
        assert epoch_calculations == [(CAFE_BYTES, 2026)] * 6
