import unicodedata

import pytest

from parade.constant import (
    UnsupportedUnicodeError,
    constants_match,
    normalize_gravitational_constant,
    normalize_gravitational_constant_text,
)

CAFE_COMPOSED = "caf\u00e9 under stars"
CAFE_DECOMPOSED = "cafe\u0301 under stars"
CAFE_BYTES = bytes.fromhex("63 61 66 C3 A9 20 75 6E 64 65 72 20 73 74 61 72 73")
UNASSIGNED = "\u0378"
LONE_SURROGATE = "\udc80"
UNSUPPORTED_MESSAGE = (
    "Unsupported character in gravitational constant. "
    "Update the observatory software and keep the orbital model printed on the chart."
)


class TestReferenceEntries:
    def test_composed_accent_is_16_characters(self):
        text = normalize_gravitational_constant_text(CAFE_COMPOSED)

        assert len(text) == 16

    def test_composed_accent_is_exact_17_bytes(self):
        data = normalize_gravitational_constant(CAFE_COMPOSED)

        assert data == CAFE_BYTES
        assert len(data) == 17

    def test_decomposed_accent_is_composed_to_16_characters(self):
        text = normalize_gravitational_constant_text(CAFE_DECOMPOSED)

        assert text == "caf\u00e9 under stars"
        assert len(text) == 16

    def test_decomposed_accent_gives_identical_bytes(self):
        data = normalize_gravitational_constant(CAFE_DECOMPOSED)

        assert data == CAFE_BYTES

    @pytest.mark.parametrize(
        ("first", "second"),
        [(CAFE_COMPOSED, CAFE_DECOMPOSED), (CAFE_DECOMPOSED, CAFE_COMPOSED)],
    )
    def test_either_accent_spelling_confirms_the_other(self, first, second):
        assert constants_match(first, second)

    def test_plain_e_replaces_accented_bytes(self):
        data = normalize_gravitational_constant("cafe under stars")

        assert data == bytes.fromhex("63 61 66 65 20 75 6E 64 65 72 20 73 74 61 72 73")

    def test_plain_e_does_not_match_accent(self):
        assert not constants_match("cafe under stars", CAFE_COMPOSED)

    def test_padding_adds_one_space_byte_at_each_end(self):
        data = normalize_gravitational_constant(" caf\u00e9 under stars ")

        assert data == bytes.fromhex("20 63 61 66 C3 A9 20 75 6E 64 65 72 20 73 74 61 72 73 20")

    def test_padding_does_not_match_unpadded(self):
        assert not constants_match(" caf\u00e9 under stars ", CAFE_COMPOSED)


class TestTextIsPreserved:
    def test_case_difference_does_not_match(self):
        assert not constants_match("Caf\u00e9 under stars", CAFE_COMPOSED)

    def test_punctuation_difference_does_not_match(self):
        assert not constants_match("caf\u00e9 under stars!", CAFE_COMPOSED)

    def test_internal_spaces_are_kept(self):
        data = normalize_gravitational_constant("a  b\tc")

        assert data == b"a  b\tc"

    def test_any_language_is_encoded_as_utf8(self):
        data = normalize_gravitational_constant("\u661f\u7a7a \u03b1\u0301 \u0434\u043e\u043c")

        assert data == bytes.fromhex("E6 98 9F E7 A9 BA 20 CE AC 20 D0 B4 D0 BE D0 BC")

    def test_compatibility_characters_are_not_folded(self):
        text = normalize_gravitational_constant_text("\ufb01ne \uff21")

        assert text == "\ufb01ne \uff21"

    def test_sixty_four_hexadecimal_characters_stay_text(self):
        data = normalize_gravitational_constant("0123456789abcdef" * 4)

        assert data == b"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        assert len(data) == 64

    def test_identical_entries_match(self):
        assert constants_match(" caf\u00e9 under stars ", " caf\u00e9 under stars ")


class TestUnsupportedUnicode:
    def test_unassigned_fixture_is_unassigned(self):
        assert unicodedata.category(UNASSIGNED) == "Cn"

    @pytest.mark.parametrize(
        "phrase",
        [CAFE_COMPOSED + UNASSIGNED, UNASSIGNED + CAFE_COMPOSED, "cafe" + UNASSIGNED + "\u0301 under stars"],
    )
    def test_unassigned_code_point_is_rejected_without_revealing_it(self, phrase):
        with pytest.raises(UnsupportedUnicodeError) as caught:
            normalize_gravitational_constant(phrase)

        assert caught.value.args == (UNSUPPORTED_MESSAGE,)

    def test_unsupported_unicode_is_a_value_error(self):
        with pytest.raises(ValueError, match="Update the observatory software"):
            normalize_gravitational_constant_text(CAFE_COMPOSED + UNASSIGNED)

    def test_unassigned_code_point_in_confirmation_is_rejected(self):
        with pytest.raises(UnsupportedUnicodeError) as caught:
            constants_match(CAFE_COMPOSED, CAFE_COMPOSED + UNASSIGNED)

        assert caught.value.args == (UNSUPPORTED_MESSAGE,)

    def test_unassigned_code_point_in_first_entry_is_rejected(self):
        with pytest.raises(UnsupportedUnicodeError):
            constants_match(CAFE_COMPOSED + UNASSIGNED, CAFE_COMPOSED)

    def test_lone_surrogate_is_rejected_without_revealing_it(self):
        with pytest.raises(UnsupportedUnicodeError) as caught:
            normalize_gravitational_constant(CAFE_COMPOSED + LONE_SURROGATE)

        assert caught.value.args == (UNSUPPORTED_MESSAGE,)
        assert caught.value.__context__ is None
