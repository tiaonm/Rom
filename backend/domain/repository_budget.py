"""Integer budget arithmetic for repository-agent-v1 (not an authorization gate)."""

from __future__ import annotations

DIMENSIONS = (
    "model_requests", "rounds", "tool_calls", "source_read_bytes", "context_bytes",
    "model_output_bytes", "tool_output_bytes", "evidence_bytes", "tool_time_ms",
    "test_time_ms", "elapsed_ms", "cost_microunits",
)
MAX_INTEGER = 2**63 - 1

# L2: each explicit renewal has the same finite increment ceilings as a grant.
# Currency ceiling is selected by the user; it is never inferred from a model.
GRANT_CAPS = dict(zip(DIMENSIONS, (20, 20, 40, 2097152, 2097152, 1048576,
    1048576, 16777216, 600000, 180000, 1800000, MAX_INTEGER)))

# Only a separately previewed initial allocation may cover more H monitoring.
# Defaults and each later L2 increment stay unchanged; no automatic increase.
INITIAL_RUNTIME_CAPS = {**GRANT_CAPS, 'source_read_bytes': 8 * 1024 * 1024}


class BudgetError(ValueError):
    """A budget command cannot safely be applied."""


def vector(values: dict, *, complete: bool = False) -> dict[str, int]:
    if not isinstance(values, dict) or set(values) - set(DIMENSIONS):
        raise BudgetError("unknown budget dimension")
    if complete and set(values) != set(DIMENSIONS):
        raise BudgetError("all finite budget limits are required")
    if any(type(v) is not int or not 0 <= v <= MAX_INTEGER for v in values.values()):
        raise BudgetError("budgets require bounded nonnegative integers")
    return {name: values.get(name, 0) for name in DIMENSIONS}


def balances(limits: dict, operations: list[dict], elapsed_ms: int) -> dict:
    settled, held = vector({}), vector({})
    for operation in operations:
        state = operation["state"]
        if state in ("reserved", "dispatched", "unknown"):
            target, amount = held, operation["reserved"]
        elif state in ("settled", "abandoned"):
            target, amount = settled, operation["actual"]
        else:
            continue
        for dimension in DIMENSIONS:
            target[dimension] += amount[dimension]
    # Elapsed time is a wall-clock deadline, never a sum of action durations.
    settled["elapsed_ms"] = max(0, elapsed_ms)
    return {
        name: {"limit": limits[name], "settled": settled[name], "held": held[name],
               "available": max(0, limits[name] - settled[name] - held[name]),
               "overrun": max(0, settled[name] + held[name] - limits[name])}
        for name in DIMENSIONS
    }


def increased_limits(limits, increment):
    limits, increment = vector(limits, complete=True), vector(increment, complete=True)
    if any(increment[d] > GRANT_CAPS[d] for d in DIMENSIONS):
        raise BudgetError('renewal exceeds per-grant increment ceiling')
    if not any(increment.values()):
        raise BudgetError('renewal must add an explicit budget or deadline increment')
    return vector({d: limits[d] + increment[d] for d in DIMENSIONS}, complete=True)
