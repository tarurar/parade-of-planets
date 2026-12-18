"""Checks for one half of a printed ephemeris page, as an observer would see it after cutting the sheet."""

import re
from collections import Counter
from dataclasses import dataclass

import pytest

from tests.pdf_layout import Page, PaintedPath, PlacedText, Point, is_black

TOP = "top"
BOTTOM = "bottom"
MODEL_LABEL = "Orbital model 02"
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
PAGE_NUMBER = re.compile(r"\[\d+/\d+\]")

# assets/logo.svg and assets/math.md, measured from the start of the arc in units of its width.
# The arc runs from P0 = (50, 120) through control P1 = (300, 40) to P2 = (550, 120), 500 units wide;
# its exact cubic controls are P0 + 2/3 (P1 - P0) and P2 + 2/3 (P1 - P2), 160/3 units above the ends.
ARC_CONTROLS = ((1 / 3, 8 / 75), (2 / 3, 8 / 75), (1.0, 0.0))
ARC_LINE_WIDTH = 1.5 / 500
# (x, height above the ends, radius) for each planet, left to right.
PLANETS = (
    (0.10, 14.4 / 500, 10 / 500),
    (0.25, 30.0 / 500, 8 / 500),
    (0.40, 38.4 / 500, 7 / 500),
    (0.60, 38.4 / 500, 7 / 500),
    (0.75, 30.0 / 500, 8 / 500),
    (0.90, 14.4 / 500, 6 / 500),
)


@dataclass(frozen=True)
class Half:
    texts: list[PlacedText]
    paths: list[PaintedPath]

    def only(self, pattern: str) -> PlacedText:
        matches = [text for text in self.texts if re.fullmatch(pattern, text.text)]
        assert len(matches) == 1, f"expected one {pattern!r}, found {[text.text for text in matches]}"
        return matches[0]

    def month_label(self, name: str) -> PlacedText:
        return self.only(re.escape(name))


def half_of(page: Page, half: str) -> Half:
    """Everything printed in one half of the page apart from the page number."""
    middle = page.height / 2

    def inside(y: float) -> bool:
        return y > middle if half == TOP else y < middle

    texts = [text for text in page.texts if inside(text.y) and not PAGE_NUMBER.fullmatch(text.text)]
    paths = [path for path in page.paths if any(inside(y) for _, y in path.points)]
    return Half(texts, paths)


def assert_heading(page: Page, half: str, epoch: str) -> None:
    """The half shows the arc flush left, its epoch centered and the model label flush right, all in black."""
    block = half_of(page, half)
    year = block.only(r"\d{4}")
    label = block.only(re.escape(MODEL_LABEL))
    arc, planets = _planetary_arc(block)
    arc_points = [point for path in (arc, *planets) for point in path.points]
    months_top = max(block.month_label(name).y for name in MONTHS)

    assert year.text == epoch
    assert abs(year.center - page.width / 2) < 0.5
    assert max(x for x, _ in arc_points) < min(block.month_label("Feb").x, year.x)
    assert label.x > max(year.right, block.month_label("Apr").x)
    assert page.width - label.right == pytest.approx(min(x for x, _ in arc_points), abs=0.5)
    assert abs(label.y - year.y) < 0.5
    assert min(year.y, label.y, *(y for _, y in arc_points)) > months_top
    assert is_black(label.fill)
    assert is_black(year.fill)
    assert is_black(arc.stroke)
    assert all(is_black(planet.fill) for planet in planets)


def assert_planetary_arc(page: Page, half: str) -> None:
    """The arc and its six planets keep the proportions of the project's logo."""
    arc, planets = _planetary_arc(half_of(page, half))
    (x0, y0), ((kind, controls),) = arc.start, arc.segments
    width = controls[-1][0] - x0

    assert kind == "c"
    assert width > 0
    assert [_relative(point, x0, y0, width) for point in controls] == _approx(ARC_CONTROLS)
    assert arc.line_width / width == pytest.approx(ARC_LINE_WIDTH, abs=1e-4)
    assert [_relative_circle(planet, x0, y0, width) for planet in planets] == _approx(PLANETS)


def assert_blank_days(half: Half, days_in_year: int) -> None:
    """The half carries only the heading and the calendar dates; the observer adds every mark."""
    kinds = Counter(_kind(text.text) for text in half.texts)

    assert kinds == {"year": 1, "model": 1, "month": 12, "weekday": 84, "day": days_in_year}
    assert len(half.paths) == 7


def assert_month_grid(half: Half) -> None:
    """Months run four across and three down in calendar order."""
    labels = [half.month_label(name) for name in MONTHS]
    rows: dict[float, list[PlacedText]] = {}
    for label in labels:
        rows.setdefault(round(label.y, 1), []).append(label)

    grid = [[label.text for label in sorted(row, key=lambda text: text.x)] for _, row in sorted(rows.items())[::-1]]

    assert grid == [MONTHS[0:4], MONTHS[4:8], MONTHS[8:12]]


def assert_weekdays(half: Half, month: str, first_weekday: int, days: int) -> None:
    """Each day sits under its weekday in a Monday-first week, one row per week."""
    headers, numbers = _month_box(half, month)
    header_order = [text.text for text in sorted(headers, key=lambda text: text.x)]
    columns = {text.text: text.center for text in headers}
    rows = sorted({round(text.y, 1) for text in numbers}, reverse=True)
    placed = {int(text.text): text for text in numbers}

    assert header_order == WEEKDAYS
    assert sorted(placed) == list(range(1, days + 1))
    for day, text in placed.items():
        position = first_weekday + day - 1
        assert abs(text.center - columns[WEEKDAYS[position % 7]]) < 0.5, f"{month} {day}"
        assert rows.index(round(text.y, 1)) == position // 7, f"{month} {day}"


def _planetary_arc(half: Half) -> tuple[PaintedPath, list[PaintedPath]]:
    arcs = [path for path in half.paths if path.stroked and not path.closed]
    planets = [path for path in half.paths if path.filled and not path.stroked]
    assert len(arcs) == 1, f"expected one arc, found {len(arcs)}"
    assert len(planets) == 6, f"expected six planets, found {len(planets)}"
    return arcs[0], sorted(planets, key=lambda path: path.start[0])


def _relative(point: Point, x0: float, y0: float, width: float) -> tuple[float, float]:
    return ((point[0] - x0) / width, (point[1] - y0) / width)


def _relative_circle(planet: PaintedPath, x0: float, y0: float, width: float) -> tuple[float, float, float]:
    xs = [x for x, _ in planet.on_curve_points]
    ys = [y for _, y in planet.on_curve_points]
    radius = (max(xs) - min(xs)) / 2
    assert (max(ys) - min(ys)) / 2 == pytest.approx(radius, abs=1e-3)
    center = ((max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2)
    return (*_relative(center, x0, y0, width), radius / width)


def _approx(rows: tuple[tuple[float, ...], ...]) -> list[object]:
    return [pytest.approx(row, abs=1e-4) for row in rows]


def _month_box(half: Half, month: str) -> tuple[list[PlacedText], list[PlacedText]]:
    label = half.month_label(month)
    labels = [half.month_label(name) for name in MONTHS]
    right = min((other.x for other in labels if abs(other.y - label.y) < 0.5 and other.x > label.x), default=1e9)
    bottom = max((other.y for other in labels if other.y < label.y - 0.5), default=-1e9)
    inside = [text for text in half.texts if label.x - 0.5 < text.x < right - 0.5 and bottom < text.y < label.y]
    headers = [text for text in inside if text.text in WEEKDAYS]
    numbers = [text for text in inside if re.fullmatch(r"\d{1,2}", text.text)]
    return headers, numbers


def _kind(text: str) -> str:
    if text == MODEL_LABEL:
        return "model"
    if re.fullmatch(r"\d{4}", text):
        return "year"
    if text in MONTHS:
        return "month"
    if text in WEEKDAYS:
        return "weekday"
    if re.fullmatch(r"\d{1,2}", text):
        return "day"
    return text
