"""Parade of Planets — orbital phase calculation library."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from parade.observatory import (
        chart_constellation as chart_constellation,
    )
    from parade.observatory import (
        interpret_phase as interpret_phase,
    )
    from parade.observatory import (
        observe_phase as observe_phase,
    )
    from parade.observatory import (
        read_constellation_chart as read_constellation_chart,
    )

__all__ = [
    "chart_constellation",
    "interpret_phase",
    "observe_phase",
    "read_constellation_chart",
]

_EXPORTS = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        from parade import observatory

        return getattr(observatory, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
