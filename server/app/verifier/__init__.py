"""Independent timetable verifier package (VerifierPort implementation)."""
from __future__ import annotations

from typing import Any

__all__ = ["ScheduleVerifier", "verify_schedule"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from . import checker

        return getattr(checker, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
