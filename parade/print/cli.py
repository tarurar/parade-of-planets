"""Parade of Planets — printable ephemeris chart generator."""

from __future__ import annotations

import argparse
import sys
from typing import Any, NoReturn

from parade.cli import discard_unwritten_output
from parade.print._range import validate_epoch_range

_INVALID_ARGUMENTS = "Invalid printing arguments. Run 'parade-print --help' to see the options."
_RENDER_FAILED = "Unable to write the ephemeris PDF."
_OUTPUT_FAILED = "Unable to write to standard output."
_PRINT_DEPENDENCY_MISSING = (
    "Printing requires the optional print dependency. Install with: pip install 'parade-of-planets[print]'."
)


class _SafePrintParser(argparse.ArgumentParser):
    """Argument parser that never echoes rejected options or values in diagnostics."""

    def error(self, message: str) -> NoReturn:
        print(_INVALID_ARGUMENTS, file=sys.stderr)
        sys.exit(2)

    def print_help(self, file: Any = None) -> None:
        if file is None:
            _show(self.format_help())
        else:
            super().print_help(file)


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    args.handler(args)


def _build_parser() -> argparse.ArgumentParser:
    parser = _SafePrintParser(
        prog="parade-print",
        description="Generate printable ephemeris charts for sequential epochs.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--start",
        "-s",
        type=int,
        required=True,
        help="First epoch to chart",
    )
    parser.add_argument(
        "--years",
        "-n",
        type=int,
        required=True,
        help="Number of epochs",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=str,
        default=None,
        help="Output file path (default: parade_{start}_{years}y.pdf)",
    )
    parser.set_defaults(handler=_handle_print)
    return parser


def _handle_print(args: argparse.Namespace) -> None:
    try:
        validate_epoch_range(args.start, args.years)
    except ValueError as error:
        print(error, file=sys.stderr)
        sys.exit(1)

    try:
        from parade.print.renderer import render_ephemeris_pdf
    except ModuleNotFoundError:
        print(_PRINT_DEPENDENCY_MISSING, file=sys.stderr)
        sys.exit(1)
    except Exception:
        print(_RENDER_FAILED, file=sys.stderr)
        sys.exit(1)

    output = args.output or _default_filename(args.start, args.years)
    try:
        render_ephemeris_pdf(args.start, args.years, output)
    except Exception:
        print(_RENDER_FAILED, file=sys.stderr)
        sys.exit(1)

    if args.output is None:
        _show(f"{output}\n")


def _show(text: str) -> None:
    if sys.stdout is None:
        print(_OUTPUT_FAILED, file=sys.stderr)
        sys.exit(1)
    try:
        print(text, end="", flush=True)
    except (OSError, ValueError):
        discard_unwritten_output()
        print(_OUTPUT_FAILED, file=sys.stderr)
        sys.exit(1)


def _default_filename(start: int, years: int) -> str:
    return f"parade_{start}_{years}y.pdf"


if __name__ == "__main__":
    main()
