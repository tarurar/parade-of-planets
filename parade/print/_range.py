"""Epoch range validation shared by the print CLI and PDF renderer (no reportlab or argon2 dependency)."""

from __future__ import annotations

from parade.errors import MAX_EPOCH, MIN_EPOCH


def validate_epoch_range(start_year: int, num_years: int) -> None:
    """Reject a request unless its first and last epochs fall within 0001 through 9999."""
    if num_years < 1:
        raise ValueError("Epoch count must be at least 1.")
    last_year = start_year + num_years - 1
    if not MIN_EPOCH <= start_year <= last_year <= MAX_EPOCH:
        raise ValueError(f"First and last epochs must be between {MIN_EPOCH:04d} and {MAX_EPOCH:04d}.")
