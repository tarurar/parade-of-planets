import os
import re
import tempfile

import pytest

from parade.print.renderer import render_ephemeris_pdf
from tests.ephemeris_halves import (
    BOTTOM,
    PAGE_NUMBER,
    TOP,
    assert_blank_days,
    assert_heading,
    assert_month_grid,
    assert_planetary_arc,
    assert_weekdays,
    half_of,
)
from tests.pdf_layout import Page, is_black, read_pages

_COUNT_ERROR = "Epoch count must be at least 1."
_RANGE_ERROR = "First and last epochs must be between 0001 and 9999."

_REJECTED_RANGES = [
    pytest.param(2026, 0, _COUNT_ERROR, id="zero-count"),
    pytest.param(2026, -1, _COUNT_ERROR, id="negative-count"),
    pytest.param(0, 1, _RANGE_ERROR, id="start-before-0001"),
    pytest.param(10000, 1, _RANGE_ERROR, id="start-after-9999"),
    pytest.param(9999, 2, _RANGE_ERROR, id="last-after-9999"),
]

_ACCEPTED_RANGES = [
    pytest.param(1, 1, id="single-0001"),
    pytest.param(9999, 1, id="single-9999"),
    pytest.param(9998, 2, id="9998-through-9999"),
]


class TestRenderEpochRange:
    @pytest.mark.parametrize(("start", "years", "message"), _REJECTED_RANGES)
    def test_rejects_range_without_creating_file(self, tmp_path, start, years, message):
        path = tmp_path / "ephemeris.pdf"

        with pytest.raises(ValueError, match=re.escape(message)):
            render_ephemeris_pdf(start, years, str(path))

        assert not path.exists()

    def test_rejected_range_leaves_existing_file_unchanged(self, tmp_path):
        path = tmp_path / "ephemeris.pdf"
        path.write_bytes(b"earlier ephemeris")

        with pytest.raises(ValueError, match=re.escape(_RANGE_ERROR)):
            render_ephemeris_pdf(9999, 2, str(path))

        assert path.read_bytes() == b"earlier ephemeris"

    @pytest.mark.parametrize(("start", "years"), _ACCEPTED_RANGES)
    def test_accepts_range_within_0001_through_9999(self, tmp_path, start, years):
        path = tmp_path / "ephemeris.pdf"

        render_ephemeris_pdf(start, years, str(path))

        assert _count_pdf_pages(str(path)) == 1


class TestRenderEphemerisPdf:
    def test_creates_pdf_file(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 2, path)
            assert os.path.exists(path)
            assert os.path.getsize(path) > 0
        finally:
            os.unlink(path)

    def test_single_year_creates_one_page(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 1, path)
            page_count = _count_pdf_pages(path)
            assert page_count == 1
        finally:
            os.unlink(path)

    def test_two_years_creates_one_page(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 2, path)
            page_count = _count_pdf_pages(path)
            assert page_count == 1
        finally:
            os.unlink(path)

    def test_three_years_creates_two_pages(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 3, path)
            page_count = _count_pdf_pages(path)
            assert page_count == 2
        finally:
            os.unlink(path)

    def test_six_years_creates_three_pages(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 6, path)
            page_count = _count_pdf_pages(path)
            assert page_count == 3
        finally:
            os.unlink(path)

    def test_pdf_contains_year_numbers(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 2, path)
            content = _read_pdf_text(path)
            assert "2026" in content
            assert "2027" in content
        finally:
            os.unlink(path)

    def test_pdf_contains_month_names(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 1, path)
            content = _read_pdf_text(path)
            assert "Jan" in content
            assert "Dec" in content
        finally:
            os.unlink(path)

    def test_pdf_contains_page_numbers(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            path = f.name
        try:
            render_ephemeris_pdf(2026, 4, path)
            content = _read_pdf_text(path)
            assert "[1/2]" in content
            assert "[2/2]" in content
        finally:
            os.unlink(path)


# A4 portrait in points.
_A4_WIDTH = 595.2756
_A4_HEIGHT = 841.8898

# Requested range -> the epoch printed in the top and bottom half of each page; None leaves the half unused.
_LAYOUTS = [
    pytest.param(2026, 1, [("2026", None)], id="1-year"),
    pytest.param(2027, 2, [("2027", "2028")], id="2-years-leap"),
    pytest.param(1, 3, [("0001", "0002"), ("0003", None)], id="3-years-from-0001"),
    pytest.param(2026, 6, [("2026", "2027"), ("2028", "2029"), ("2030", "2031")], id="6-years"),
]

# (start, years, page, half, epoch, days in that epoch)
_OCCUPIED_HALVES = [
    pytest.param(2026, 1, 1, TOP, "2026", 365, id="2026-of-1"),
    pytest.param(2027, 2, 1, TOP, "2027", 365, id="2027-of-2"),
    pytest.param(2027, 2, 1, BOTTOM, "2028", 366, id="2028-of-2"),
    pytest.param(1, 3, 1, TOP, "0001", 365, id="0001-of-3"),
    pytest.param(1, 3, 1, BOTTOM, "0002", 365, id="0002-of-3"),
    pytest.param(1, 3, 2, TOP, "0003", 365, id="0003-of-3"),
    pytest.param(2026, 6, 1, TOP, "2026", 365, id="2026-of-6"),
    pytest.param(2026, 6, 1, BOTTOM, "2027", 365, id="2027-of-6"),
    pytest.param(2026, 6, 2, TOP, "2028", 366, id="2028-of-6"),
    pytest.param(2026, 6, 2, BOTTOM, "2029", 365, id="2029-of-6"),
    pytest.param(2026, 6, 3, TOP, "2030", 365, id="2030-of-6"),
    pytest.param(2026, 6, 3, BOTTOM, "2031", 365, id="2031-of-6"),
]

# (start, years, page, half, month, weekday of its 1st with Monday = 0, days in month)
_MONTHS_TO_ALIGN = [
    pytest.param(2026, 1, 1, TOP, "Jan", 3, 31, id="2026-01-thursday"),
    pytest.param(2027, 2, 1, TOP, "Feb", 0, 28, id="2027-02-monday"),
    pytest.param(2027, 2, 1, BOTTOM, "Feb", 1, 29, id="2028-02-leap-tuesday"),
    pytest.param(1, 3, 1, TOP, "Jan", 0, 31, id="0001-01-monday"),
    pytest.param(1, 3, 2, TOP, "Jan", 2, 31, id="0003-01-wednesday"),
    pytest.param(2026, 6, 2, BOTTOM, "Feb", 3, 28, id="2029-02-thursday"),
    pytest.param(2026, 6, 3, BOTTOM, "Dec", 0, 31, id="2031-12-monday"),
]

_UNUSED_LOWER_HALVES = [
    pytest.param(2026, 1, 1, id="1-year"),
    pytest.param(1, 3, 2, id="3-years"),
]


class TestEphemerisPages:
    @pytest.mark.parametrize(("start", "years", "halves"), _LAYOUTS)
    def test_numbers_portrait_a4_pages(self, tmp_path, start, years, halves):
        pages = _render(tmp_path, start, years)

        total = len(halves)
        assert len(pages) == total
        for number, page in enumerate(pages, start=1):
            assert page.width == pytest.approx(_A4_WIDTH, abs=0.01)
            assert page.height == pytest.approx(_A4_HEIGHT, abs=0.01)
            footers = [text for text in page.texts if PAGE_NUMBER.fullmatch(text.text)]
            assert [text.text for text in footers] == [f"[{number}/{total}]"]
            assert footers[0].y < min(text.y for text in page.texts if text not in footers)

    @pytest.mark.parametrize(("start", "years", "halves"), _LAYOUTS)
    def test_prints_two_consecutive_epochs_per_page(self, tmp_path, start, years, halves):
        pages = _render(tmp_path, start, years)

        printed = [tuple(_epoch_in(page, half) for half in (TOP, BOTTOM)) for page in pages]
        assert printed == halves

    @pytest.mark.parametrize(("start", "years", "halves"), _LAYOUTS)
    def test_uses_only_black(self, tmp_path, start, years, halves):
        pages = _render(tmp_path, start, years)

        colors = [color for page in pages for color in page.colors]
        assert colors
        assert all(is_black(color) for color in colors), colors


class TestEphemerisHalves:
    @pytest.mark.parametrize(("start", "years", "page", "half", "epoch", "days"), _OCCUPIED_HALVES)
    def test_heading_identifies_epoch_and_model(self, tmp_path, start, years, page, half, epoch, days):
        pages = _render(tmp_path, start, years)

        assert_heading(pages[page - 1], half, epoch)

    @pytest.mark.parametrize(("start", "years", "page", "half", "epoch", "days"), _OCCUPIED_HALVES)
    def test_heading_draws_planetary_arc_from_logo(self, tmp_path, start, years, page, half, epoch, days):
        pages = _render(tmp_path, start, years)

        assert_planetary_arc(pages[page - 1], half)

    @pytest.mark.parametrize(("start", "years", "page", "half", "epoch", "days"), _OCCUPIED_HALVES)
    def test_arranges_months_four_across_three_down(self, tmp_path, start, years, page, half, epoch, days):
        pages = _render(tmp_path, start, years)

        assert_month_grid(half_of(pages[page - 1], half))

    @pytest.mark.parametrize(("start", "years", "page", "half", "epoch", "days"), _OCCUPIED_HALVES)
    def test_leaves_every_day_unmarked(self, tmp_path, start, years, page, half, epoch, days):
        pages = _render(tmp_path, start, years)

        assert_blank_days(half_of(pages[page - 1], half), days)

    @pytest.mark.parametrize(("start", "years", "page", "half", "month", "first_weekday", "days"), _MONTHS_TO_ALIGN)
    def test_aligns_days_with_monday_first_weekdays(
        self, tmp_path, start, years, page, half, month, first_weekday, days
    ):
        pages = _render(tmp_path, start, years)

        assert_weekdays(half_of(pages[page - 1], half), month, first_weekday, days)

    @pytest.mark.parametrize(("start", "years", "page"), _UNUSED_LOWER_HALVES)
    def test_leaves_unused_lower_half_blank(self, tmp_path, start, years, page):
        pages = _render(tmp_path, start, years)

        lower = half_of(pages[page - 1], BOTTOM)
        assert lower.texts == []
        assert lower.paths == []


def _render(tmp_path, start: int, years: int) -> list[Page]:
    path = tmp_path / "ephemeris.pdf"
    render_ephemeris_pdf(start, years, str(path))
    return read_pages(str(path))


def _epoch_in(page: Page, half: str) -> str | None:
    epochs = [text.text for text in half_of(page, half).texts if re.fullmatch(r"\d{4}", text.text)]
    assert len(epochs) <= 1, epochs
    return epochs[0] if epochs else None


def _count_pdf_pages(path: str) -> int:
    with open(path, "rb") as f:
        data = f.read()
    return data.count(b"/Type /Page") - data.count(b"/Type /Pages")


def _read_pdf_text(path: str) -> str:
    import base64
    import re
    import zlib

    with open(path, "rb") as f:
        data = f.read()

    texts = []

    # Extract from content streams (ASCII85Decode + FlateDecode)
    # Find stream objects: they have a pattern like ">>\nstream\ndata~>\nendstream\n"
    idx = 0
    while True:
        # Find ">>\nstream\n" which marks the start of actual stream content
        stream_idx = data.find(b">>\nstream\n", idx)
        if stream_idx == -1:
            break

        # Actual stream data starts after ">>\nstream\n"
        stream_start = stream_idx + 10  # len(">>\nstream\n")

        # Find the end of the stream
        end_idx = data.find(b"~>", stream_start)
        if end_idx == -1:
            idx = stream_idx + 1
            continue

        # Extract the ASCII85-encoded stream
        ascii85_data = data[stream_start:end_idx]

        # Decode ASCII85
        try:
            decoded = base64.a85decode(ascii85_data)
        except Exception:
            idx = end_idx + 1
            continue

        # Decompress with zlib
        try:
            decompressed = zlib.decompress(decoded)
        except Exception:
            idx = end_idx + 1
            continue

        # Extract text from parentheses in PDF text operations
        # Pattern: (text) Tj or similar
        text_matches = re.findall(rb"\(([^)]*)\)", decompressed)
        for t in text_matches:
            try:
                decoded_text = t.decode("latin-1", errors="ignore")
                if decoded_text.strip() and decoded_text not in texts:
                    texts.append(decoded_text)
            except Exception:
                pass

        idx = end_idx + 1

    return " ".join(texts)
