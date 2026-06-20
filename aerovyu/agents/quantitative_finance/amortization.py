"""AmortizationAgent – Decimal-precision loan schedule generator.

Uses Python's ``decimal`` module exclusively for all arithmetic (precision 28).
Float is used **only** at the final JSON serialisation boundary.

Critical mitigations implemented
---------------------------------
* Zero-interest guard (r == 0 → emi = P / n) avoids ZeroDivisionError on
  interest-free and promotional loans.
* Unsupported loan types (``balloon``, ``prepayment``) return an explicit
  error rather than silently producing incorrect results.
* Schedule is capped to 24 entries (first 12 + last 12) to keep payloads
  manageable on long-term mortgages.
"""
import asyncio
import json
import logging
from decimal import Decimal, getcontext, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

# Establish financial precision for the entire module
getcontext().prec = 28

logger = logging.getLogger("aerovyu")

# Supported loan types
SUPPORTED_LOAN_TYPES = ("standard",)

# Sentinel used for "no step-up"
_ZERO = Decimal("0")
_ONE = Decimal("1")
_TWELVE = Decimal("12")
_HUNDRED = Decimal("100")


def _d(value: Any) -> Decimal:
    """Convert a value to Decimal via its string representation (avoids float binary errors)."""
    return Decimal(str(value))


def _round2(value: Decimal) -> float:
    """Round to 2 decimal places and serialise as float for JSON output."""
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


class AmortizationAgent(BaseAgent):
    """Generates precise EMI schedules and amortization tables for standard fixed-rate loans.

    Capability: ``quant.amortization``

    Payload fields
    --------------
    principal        : float  – Loan amount (e.g. 1000000)
    annual_rate      : float  – Annual interest rate as decimal (0.07 = 7 %)
    tenure_months    : int    – Total repayment period in months
    start_month      : int    – (optional) Month from which EMI begins (default 1)
    step_up_rate     : float  – (optional) Annual rate for phase-2 (after start_month)
    loan_type        : str    – (optional) "standard" (default); others are rejected
    """

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        super().__init__(
            agent_id, ["quant.amortization"], bus, token_authority, wiki_index
        )

    # ------------------------------------------------------------------
    # Core computation (synchronous – run in thread pool)
    # ------------------------------------------------------------------

    def _compute_emi(self, principal: Decimal, monthly_rate: Decimal, n: int) -> Decimal:
        """Standard EMI formula with zero-rate guard.

        Formula: P * r * (1+r)^n / ((1+r)^n - 1)
        Guard:   if r == 0 → EMI = P / n
        """
        if monthly_rate == _ZERO:
            return principal / _d(n)
        factor = (_ONE + monthly_rate) ** n
        return (principal * monthly_rate * factor) / (factor - _ONE)

    def _build_schedule(
        self,
        principal: Decimal,
        monthly_rate: Decimal,
        emi: Decimal,
        months: int,
        month_offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Generate a full amortisation schedule, returning all entries."""
        schedule: List[Dict[str, Any]] = []
        balance = principal
        for i in range(1, months + 1):
            interest = balance * monthly_rate
            repayment = min(emi - interest, balance)  # avoid negative on final payment
            balance -= repayment
            if balance < _ZERO:
                balance = _ZERO
            schedule.append(
                {
                    "month": month_offset + i,
                    "emi": _round2(emi),
                    "interest": _round2(interest),
                    "principal": _round2(repayment),
                    "balance": _round2(balance),
                }
            )
        return schedule

    def _compute_sync(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        loan_type = payload.get("loan_type", "standard").strip().lower()
        if loan_type not in SUPPORTED_LOAN_TYPES:
            return {
                "status": "error",
                "error": (
                    f"Loan type '{loan_type}' not yet supported. "
                    f"Currently supporting: {', '.join(SUPPORTED_LOAN_TYPES)}."
                ),
            }

        # -- Parse inputs -------------------------------------------------
        try:
            principal = _d(payload["principal"])
            annual_rate = _d(payload["annual_rate"])
            tenure_months = int(payload["tenure_months"])
        except (KeyError, TypeError, ValueError) as exc:
            return {"status": "error", "error": f"Invalid input: {exc}"}

        if principal <= _ZERO or tenure_months <= 0:
            return {"status": "error", "error": "principal and tenure_months must be positive."}

        if annual_rate < _ZERO:
            return {"status": "error", "error": "annual_rate must be non-negative."}

        start_month = int(payload.get("start_month", 1))
        if start_month < 1:
            return {"status": "error", "error": "start_month must be >= 1."}
        if start_month > tenure_months:
            return {"status": "error", "error": "start_month cannot exceed tenure_months."}

        step_up_rate = payload.get("step_up_rate")
        if step_up_rate is not None:
            try:
                sur = _d(step_up_rate)
                if sur < _ZERO:
                    return {"status": "error", "error": "step_up_rate must be non-negative."}
            except (TypeError, ValueError) as exc:
                return {"status": "error", "error": f"Invalid step_up_rate: {exc}"}

        # -- Phase-1 EMI (months 1 .. start_month-1) ----------------------
        r1 = annual_rate / _TWELVE
        has_step_up = (
            step_up_rate is not None
            and _d(step_up_rate) != annual_rate
            and start_month > 1
        )

        if has_step_up:
            phase1_months = start_month - 1
            phase2_months = tenure_months - phase1_months
            if phase2_months <= 0:
                return {
                    "status": "error",
                    "error": "start_month must be less than tenure_months for step-up loans.",
                }
            emi1 = self._compute_emi(principal, r1, tenure_months)

            r2 = _d(step_up_rate) / _TWELVE
            # After phase-1, recalculate EMI on remaining balance
            sched1 = self._build_schedule(principal, r1, emi1, phase1_months)
            remaining_balance = _d(sched1[-1]["balance"])
            emi2 = self._compute_emi(remaining_balance, r2, phase2_months)

            sched2 = self._build_schedule(
                remaining_balance, r2, emi2, phase2_months, month_offset=phase1_months
            )
            full_schedule = sched1 + sched2
            total_payment = _round2(emi1 * _d(phase1_months) + emi2 * _d(phase2_months))
            total_interest = _round2(_d(total_payment) - principal)
            emi_phase1_out = _round2(emi1)
            emi_phase2_out = _round2(emi2)
        else:
            emi1 = self._compute_emi(principal, r1, tenure_months)
            full_schedule = self._build_schedule(principal, r1, emi1, tenure_months)
            total_payment = _round2(emi1 * _d(tenure_months))
            total_interest = _round2(_d(total_payment) - principal)
            emi_phase1_out = _round2(emi1)
            emi_phase2_out = 0.0

        # -- Cap schedule to 24 entries (first 12 + last 12) --------------
        if len(full_schedule) > 24:
            amortization_schedule = full_schedule[:12] + full_schedule[-12:]
        else:
            amortization_schedule = full_schedule

        return {
            "status": "success",
            "emi_phase1": emi_phase1_out,
            "emi_phase2": emi_phase2_out,
            "total_interest": total_interest,
            "total_payment": total_payment,
            "tenure_months": tenure_months,
            "amortization_schedule": amortization_schedule,
        }

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = (
            message.get("payload") if isinstance(message, dict) else message.payload
        )
        if not payload:
            await self.send_response(
                message, {"status": "error", "error": "Empty payload."}
            )
            return

        logger.info(
            "AmortizationAgent: computing schedule for principal=%s rate=%s months=%s",
            payload.get("principal"),
            payload.get("annual_rate"),
            payload.get("tenure_months"),
            extra={"component": "amortization"},
        )

        result = await asyncio.to_thread(self._compute_sync, payload)
        await self.send_response(message, result)
