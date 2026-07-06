"""
db/telemetry.py
Token usage and exception logging, correlated via ECC's GovernanceContext
when available (see core.orchestrator_factory in the sibling ECC-main
checkout, installed editable via `pip install -e`). Falls back to a local
uuid4-based shim so this module never breaks if that checkout is absent
on a given machine.
"""

import sys
import traceback
import uuid
from pathlib import Path
from typing import Optional

# ECC-main ships core/orchestrator_factory.py outside its packaged
# distribution (only src/llm is on the wheel), so it isn't importable via
# the editable install alone. Reach it directly via sys.path as a defensive,
# best-effort integration — never fatal if the checkout has moved or isn't
# present on this machine.
_ECC_MAIN_ROOT = Path(r"D:\Workspace\ECC-main")
if _ECC_MAIN_ROOT.is_dir() and str(_ECC_MAIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_ECC_MAIN_ROOT))

try:
    from core.orchestrator_factory import GovernanceContext
except ImportError:
    class GovernanceContext:
        """Local fallback used when ECC-main isn't available on this machine."""

        def __init__(self, correlation_id: Optional[str] = None, metadata: Optional[dict] = None):
            self.correlation_id = correlation_id or str(uuid.uuid4())
            self.metadata = metadata or {}


def new_correlation_id() -> str:
    return GovernanceContext().correlation_id


# Best-effort public per-million-token pricing (USD), used only to populate
# the "estimated" cost column on the dashboard. Not a source of truth for
# billing — update as pricing changes, or leave a model unlisted to skip
# cost estimation for it.
_MODEL_PRICING_PER_MILLION = {
    "claude-sonnet-4-5": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00},
}


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> Optional[float]:
    rates = _MODEL_PRICING_PER_MILLION.get(model)
    if not rates:
        return None
    return round(
        (input_tokens / 1_000_000) * rates["input"]
        + (output_tokens / 1_000_000) * rates["output"],
        6,
    )


def write_token_usage(conn, *, correlation_id, agent, model, input_tokens,
                       output_tokens, tenant_id=None, estimated_cost_usd=None,
                       commit=True):
    """
    Write one row to token_usage_log. Commits by default.
    Never raises — logs to stderr on failure, matching write_audit's contract.
    """
    if estimated_cost_usd is None:
        estimated_cost_usd = estimate_cost_usd(model, input_tokens, output_tokens)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO token_usage_log
                    (correlation_id, tenant_id, agent, model, input_tokens,
                     output_tokens, estimated_cost_usd)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (correlation_id, tenant_id, agent, model, input_tokens,
                 output_tokens, estimated_cost_usd),
            )
        if commit:
            conn.commit()
    except Exception as exc:
        print(f"[telemetry] WARNING: could not write token_usage_log row: {exc}", file=sys.stderr)


def write_exception(conn, *, correlation_id, agent_module, error, tenant_id=None,
                     commit=True):
    """
    Write one row to exception_log from a live exception. Commits by default.
    Never raises — logs to stderr on failure, matching write_audit's contract.
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO exception_log
                    (correlation_id, tenant_id, agent_module, error_type,
                     error_message, stack_trace)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (correlation_id, tenant_id, agent_module, type(error).__name__,
                 str(error), traceback.format_exc()),
            )
        if commit:
            conn.commit()
    except Exception as exc:
        print(f"[telemetry] WARNING: could not write exception_log row: {exc}", file=sys.stderr)
