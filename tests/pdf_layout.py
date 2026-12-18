"""Read the placed text, painted paths and colours of each page in a finished PDF.

Supports the uncompressed and ASCII85/Flate content streams written by ReportLab.
"""

import base64
import re
import zlib
from dataclasses import dataclass, field

from reportlab.pdfbase.pdfmetrics import stringWidth

_OBJECT = re.compile(rb"(\d+) 0 obj\s*(.*?)\s*endobj", re.S)
_TOKEN = re.compile(
    rb"\((?:\\.|[^\\)])*\)"  # literal string
    rb"|/[^\s/\[\]()<>]+"  # name
    rb"|[-+]?(?:\d+\.?\d*|\.\d+)"  # number
    rb"|[A-Za-z'\"*]+\*?"  # operator
    rb"|[\[\]]"
)
_PAINT_OPERATORS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
_STROKING_PAINT = {"S", "s", "B", "B*", "b", "b*"}
_FILLING_PAINT = {"f", "F", "f*", "B", "B*", "b", "b*"}
_COLOR_OPERATORS = {"rg", "RG", "g", "G", "k", "K", "cs", "CS", "sc", "SC", "scn", "SCN"}
_BLACK = {"rg": (0.0, 0.0, 0.0), "RG": (0.0, 0.0, 0.0), "g": (0.0,), "G": (0.0,), "k": (0.0, 0.0, 0.0, 1.0)}
_BLACK["K"] = _BLACK["k"]

Point = tuple[float, float]
Color = tuple[str, tuple[float, ...]]


def is_black(color: Color | None) -> bool:
    """Tell whether an explicit colour setting is pure black."""
    return color is not None and _BLACK.get(color[0]) == color[1]


@dataclass(frozen=True)
class PlacedText:
    text: str
    x: float
    y: float
    font: str
    size: float
    fill: Color | None

    @property
    def width(self) -> float:
        return float(stringWidth(self.text, self.font, self.size))

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def center(self) -> float:
        return self.x + self.width / 2


@dataclass(frozen=True)
class PaintedPath:
    """One painted subpath: its start point, segments and the colours used to paint it."""

    operator: str
    start: Point
    segments: tuple[tuple[str, tuple[Point, ...]], ...]
    closed: bool
    stroke: Color | None
    fill: Color | None
    line_width: float

    @property
    def stroked(self) -> bool:
        return self.operator in _STROKING_PAINT

    @property
    def filled(self) -> bool:
        return self.operator in _FILLING_PAINT

    @property
    def points(self) -> tuple[Point, ...]:
        return (self.start, *(point for _, points in self.segments for point in points))

    @property
    def on_curve_points(self) -> tuple[Point, ...]:
        return (self.start, *(points[-1] for _, points in self.segments))


@dataclass
class Page:
    width: float
    height: float
    texts: list[PlacedText] = field(default_factory=list)
    paths: list[PaintedPath] = field(default_factory=list)
    colors: list[Color] = field(default_factory=list)


def read_pages(path: str) -> list[Page]:
    with open(path, "rb") as pdf:
        data = pdf.read()
    objects = {int(number): body for number, body in _OBJECT.findall(data)}
    fonts = _font_names(objects)
    catalog = next(body for body in objects.values() if b"/Type /Catalog" in body)
    pages_root = objects[_reference(catalog, b"Pages")]
    kids = re.search(rb"/Kids\s*\[([^\]]*)\]", pages_root)
    assert kids is not None
    return [_read_page(objects, int(number), fonts) for number in re.findall(rb"(\d+) 0 R", kids.group(1))]


def _font_names(objects: dict[int, bytes]) -> dict[str, str]:
    names = {}
    for body in objects.values():
        base = re.search(rb"/BaseFont /(\S+)", body)
        name = re.search(rb"/Name /(\S+)", body)
        if base and name:
            names[name.group(1).decode()] = base.group(1).decode()
    return names


def _reference(body: bytes, key: bytes) -> int:
    match = re.search(rb"/" + key + rb" (\d+) 0 R", body)
    assert match is not None
    return int(match.group(1))


def _read_page(objects: dict[int, bytes], number: int, fonts: dict[str, str]) -> Page:
    body = objects[number]
    box = re.search(rb"/MediaBox \[\s*([^\]]*)\]", body)
    assert box is not None
    x0, y0, x1, y1 = (float(value) for value in box.group(1).split())
    page = Page(width=x1 - x0, height=y1 - y0)
    _ContentReader(page, fonts).run(_decode_stream(objects[_reference(body, b"Contents")]))
    return page


def _decode_stream(body: bytes) -> bytes:
    header, _, rest = body.partition(b"stream")
    data = rest.lstrip(b"\r\n").rsplit(b"endstream", 1)[0]
    if b"/ASCII85Decode" in header:
        data = base64.a85decode(data.split(b"~>")[0].strip())
    if b"/FlateDecode" in header:
        data = zlib.decompress(data)
    return data


def _decode_string(token: bytes) -> str:
    raw = token[1:-1]
    raw = re.sub(rb"\\([0-7]{1,3})", lambda match: bytes([int(match.group(1), 8)]), raw)
    raw = re.sub(rb"\\(.)", rb"\1", raw)
    return raw.decode("latin-1")


@dataclass
class _GraphicsState:
    ctm: tuple[float, ...] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    fill: Color | None = None
    stroke: Color | None = None
    line_width: float = 1.0
    font: str = ""
    size: float = 0.0
    leading: float = 0.0


def _multiply(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
    return (
        a[0] * b[0] + a[1] * b[2],
        a[0] * b[1] + a[1] * b[3],
        a[2] * b[0] + a[3] * b[2],
        a[2] * b[1] + a[3] * b[3],
        a[4] * b[0] + a[5] * b[2] + b[4],
        a[4] * b[1] + a[5] * b[3] + b[5],
    )


class _ContentReader:
    """Interpret the content-stream operators that ReportLab writes for text, paths and colours."""

    def __init__(self, page: Page, fonts: dict[str, str]) -> None:
        self._page = page
        self._fonts = fonts
        self._state = _GraphicsState()
        self._saved: list[_GraphicsState] = []
        self._text_matrix = self._line_matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        self._subpaths: list[tuple[Point, list[tuple[str, tuple[Point, ...]]], bool]] = []

    def run(self, content: bytes) -> None:
        operands: list[bytes] = []
        for token in _TOKEN.findall(content):
            if token[:1].isalpha() or token in (b"'", b'"'):
                self._apply(token.decode(), operands)
                operands = []
            else:
                operands.append(token)

    def _apply(self, operator: str, operands: list[bytes]) -> None:
        numbers = [float(value) for value in operands if re.fullmatch(rb"[-+.\d]+", value)]
        if operator in _COLOR_OPERATORS:
            self._set_color(operator, tuple(numbers))
        elif operator in {"m", "l", "c", "v", "y", "h", "re", "n"} | _PAINT_OPERATORS:
            self._build_path(operator, numbers)
        else:
            self._apply_state(operator, operands, numbers)

    def _apply_state(self, operator: str, operands: list[bytes], numbers: list[float]) -> None:
        state = self._state
        if operator == "q":
            self._saved.append(_GraphicsState(**vars(state)))
        elif operator == "Q":
            self._state = self._saved.pop()
        elif operator == "cm":
            state.ctm = _multiply(tuple(numbers), state.ctm)
        elif operator == "w":
            state.line_width = numbers[0]
        elif operator == "Tf":
            state.font, state.size = self._fonts[operands[0][1:].decode()], numbers[0]
        elif operator == "TL":
            state.leading = numbers[0]
        else:
            self._apply_text(operator, operands, numbers)

    def _apply_text(self, operator: str, operands: list[bytes], numbers: list[float]) -> None:
        if operator == "BT":
            self._text_matrix = self._line_matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        elif operator == "Tm":
            self._text_matrix = self._line_matrix = tuple(numbers)
        elif operator in {"Td", "TD", "T*"}:
            dx, dy = numbers if operator != "T*" else (0.0, -self._state.leading)
            self._text_matrix = self._line_matrix = _multiply((1, 0, 0, 1, dx, dy), self._line_matrix)
        elif operator == "Tj":
            self._show(_decode_string(operands[0]))

    def _show(self, text: str) -> None:
        state = self._state
        x, y = _multiply(self._text_matrix, state.ctm)[4:]
        self._page.texts.append(PlacedText(text, x, y, state.font, state.size, state.fill))

    def _set_color(self, operator: str, values: tuple[float, ...]) -> None:
        self._page.colors.append((operator, values))
        if operator.islower():
            self._state.fill = (operator, values)
        else:
            self._state.stroke = (operator, values)

    def _build_path(self, operator: str, numbers: list[float]) -> None:
        points = [self._transform(numbers[i], numbers[i + 1]) for i in range(0, len(numbers) - 1, 2)]
        if operator == "m":
            self._subpaths.append((points[0], [], False))
        elif operator in {"l", "c", "v", "y"}:
            self._subpaths[-1][1].append((operator, tuple(points)))
        elif operator == "h":
            start, segments, _ = self._subpaths[-1]
            self._subpaths[-1] = (start, segments, True)
        elif operator == "re":
            self._add_rectangle(*numbers)
        else:
            self._paint(operator)

    def _add_rectangle(self, x: float, y: float, width: float, height: float) -> None:
        corners = [(x + width, y), (x + width, y + height), (x, y + height)]
        segments = [("l", (self._transform(*corner),)) for corner in corners]
        self._subpaths.append((self._transform(x, y), segments, True))

    def _paint(self, operator: str) -> None:
        state = self._state
        if operator != "n":
            for start, segments, closed in self._subpaths:
                closed = closed or operator in {"s", "b", "b*"}
                self._page.paths.append(
                    PaintedPath(operator, start, tuple(segments), closed, state.stroke, state.fill, state.line_width)
                )
        self._subpaths = []

    def _transform(self, x: float, y: float) -> Point:
        a, b, c, d, e, f = self._state.ctm
        return (a * x + c * y + e, b * x + d * y + f)
