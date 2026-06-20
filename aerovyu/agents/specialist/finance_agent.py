import asyncio
import logging
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.specialist")


class FinanceAgent(BaseAgent):
    """FinanceAgent handles loan EMI computations and estimated Indian Income Tax calculations."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["specialist.finance"], bus, token_authority, wiki_index)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload."})
            return

        action = payload.get("action") if isinstance(payload, dict) else payload.get("action")
        msg_type = message.get("type") if isinstance(message, dict) else message.type

        router_action = action or msg_type

        if router_action == "finance.emi":
            await self._handle_emi(message, payload)
        elif router_action == "finance.tax":
            await self._handle_tax(message, payload)
        else:
            await self.send_response(message, {"status": "error", "error": f"Unknown action: {router_action}"})

    async def _handle_emi(self, message: Any, payload: Dict[str, Any]) -> None:
        try:
            principal = float(payload["principal"])
            annual_rate = float(payload["rate"])
            tenure_months = int(payload["tenure"])
        except (KeyError, TypeError, ValueError) as e:
            await self.send_response(message, {"status": "error", "error": f"Invalid inputs for EMI calculation: {e}"})
            return

        if principal <= 0 or tenure_months <= 0 or annual_rate < 0:
            await self.send_response(message, {"status": "error", "error": "Principal, rate, and tenure must be positive numbers."})
            return

        if annual_rate == 0:
            emi = principal / tenure_months
            total_payment = principal
            total_interest = 0.0
        else:
            monthly_rate = annual_rate / 12.0 / 100.0
            emi = (principal * monthly_rate * ((1.0 + monthly_rate) ** tenure_months)) / (((1.0 + monthly_rate) ** tenure_months) - 1.0)
            total_payment = emi * tenure_months
            total_interest = total_payment - principal

        # Construct Amortization Schedule
        schedule = []
        remaining_principal = principal
        monthly_rate = annual_rate / 12.0 / 100.0 if annual_rate > 0 else 0.0
        for month in range(1, tenure_months + 1):
            interest_payment = remaining_principal * monthly_rate
            principal_payment = emi - interest_payment
            
            if remaining_principal < principal_payment or month == tenure_months:
                principal_payment = remaining_principal
                interest_payment = emi - principal_payment
                
            remaining_principal -= principal_payment
            if remaining_principal < 0.01:
                remaining_principal = 0.0
                
            schedule.append({
                "month": month,
                "emi": round(emi, 2),
                "principal_paid": round(principal_payment, 2),
                "interest_paid": round(interest_payment, 2),
                "remaining_principal": round(remaining_principal, 2)
            })

        await self.send_response(message, {
            "status": "success",
            "emi": round(emi, 2),
            "total_principal": round(principal, 2),
            "total_interest": round(total_interest, 2),
            "total_payment": round(total_payment, 2),
            "schedule": schedule,
            "feedback": {
                "confidence": 1.0,
                "notes": "EMI and Amortization Schedule calculated successfully.",
                "warnings": []
            }
        })

    async def _handle_tax(self, message: Any, payload: Dict[str, Any]) -> None:
        try:
            income = float(payload["income"])
            regime = str(payload.get("regime", "new")).strip().lower()
        except (KeyError, TypeError, ValueError) as e:
            await self.send_response(message, {"status": "error", "error": f"Invalid inputs for tax calculation: {e}"})
            return

        if income < 0:
            await self.send_response(message, {"status": "error", "error": "Income cannot be negative."})
            return

        disclaimer = "⚠️ This is an estimate. Consult a CA before filing. Tax laws change yearly."

        if regime == "new":
            standard_deduction = 75000.0
            taxable_income = max(0.0, income - standard_deduction)
            
            slabs = [
                (400000.0, 0.00),
                (800000.0, 0.05),
                (1200000.0, 0.10),
                (1600000.0, 0.15),
                (2000000.0, 0.20),
                (2400000.0, 0.25),
                (float('inf'), 0.30)
            ]
            
            computed_tax = 0.0
            prev_limit = 0.0
            remaining = taxable_income
            breakdown = []
            
            for limit, rate in slabs:
                slab_size = limit - prev_limit
                taxable_in_slab = min(remaining, slab_size)
                if taxable_in_slab <= 0:
                    break
                tax_in_slab = taxable_in_slab * rate
                computed_tax += tax_in_slab
                remaining -= taxable_in_slab
                
                breakdown.append({
                    "slab": f"₹{int(prev_limit/100000)}L - ₹{int(limit/100000) if limit != float('inf') else 'Above'}L",
                    "rate_percent": int(rate * 100),
                    "taxable_amount": round(taxable_in_slab, 2),
                    "tax": round(tax_in_slab, 2)
                })
                prev_limit = limit

            # Apply section 87A rebate for income up to ₹12L
            rebate = 0.0
            if taxable_income <= 1200000.0:
                rebate = computed_tax
                final_tax = 0.0
            else:
                final_tax = computed_tax
                
            cess = final_tax * 0.04
            total_tax = final_tax + cess
            
        elif regime == "old":
            standard_deduction = 50000.0
            taxable_income = max(0.0, income - standard_deduction)
            
            slabs = [
                (250000.0, 0.00),
                (500000.0, 0.05),
                (1000000.0, 0.20),
                (float('inf'), 0.30)
            ]
            
            computed_tax = 0.0
            prev_limit = 0.0
            remaining = taxable_income
            breakdown = []
            
            for limit, rate in slabs:
                slab_size = limit - prev_limit
                taxable_in_slab = min(remaining, slab_size)
                if taxable_in_slab <= 0:
                    break
                tax_in_slab = taxable_in_slab * rate
                computed_tax += tax_in_slab
                remaining -= taxable_in_slab
                
                breakdown.append({
                    "slab": f"₹{prev_limit:,.0f} - ₹{limit if limit != float('inf') else 'Above'}",
                    "rate_percent": int(rate * 100),
                    "taxable_amount": round(taxable_in_slab, 2),
                    "tax": round(tax_in_slab, 2)
                })
                prev_limit = limit

            # Apply section 87A rebate for income up to ₹5L
            rebate = 0.0
            if taxable_income <= 500000.0:
                rebate = computed_tax
                final_tax = 0.0
            else:
                final_tax = computed_tax
                
            cess = final_tax * 0.04
            total_tax = final_tax + cess
        else:
            await self.send_response(message, {"status": "error", "error": f"Unsupported regime '{regime}'. Supported: old, new"})
            return

        await self.send_response(message, {
            "status": "success",
            "regime": regime,
            "gross_income": round(income, 2),
            "standard_deduction": standard_deduction,
            "taxable_income": round(taxable_income, 2),
            "computed_tax_before_rebate": round(computed_tax, 2),
            "section_87a_rebate": round(rebate, 2),
            "tax_after_rebate": round(final_tax, 2),
            "education_cess": round(cess, 2),
            "total_tax_liability": round(total_tax, 2),
            "breakdown": breakdown,
            "disclaimer": disclaimer,
            "feedback": {
                "confidence": 0.95,
                "notes": "Estimated tax liability computed successfully.",
                "warnings": [disclaimer]
            }
        })
