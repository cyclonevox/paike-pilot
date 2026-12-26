"""CP-SAT solver package (SolverPort implementation + timetable diff)."""
from .cpsat import CPSATSolver, SolverContext, diagnose_conflicts, solve
from .diff import compute_diff

__all__ = [
    "CPSATSolver",
    "SolverContext",
    "compute_diff",
    "diagnose_conflicts",
    "solve",
]
