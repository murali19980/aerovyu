"""TaxComplianceAgent – multi-region tax calculator with pluggable bracket tables.

Design decisions
-----------------
* All arithmetic uses ``decimal`` (precision 28); float only at serialisation.
* Bracket tables are loaded from ``config/tax_brackets.yaml``.  If the file is
  absent the hardcoded 2024 US federal defaults are used, so the agent is
  always functional.
* Phase 6 scope: US federal only.  State tax requests receive an explicit
  rejection with a clear message.
* EU VAT rate can be overridden per-request via the ``vat_rate`` payload key.
* YAML is parsed using the stdlib ``re`` + line-by-line parser to avoid
  introducing a ``pyyaml`` dependency.  A minimal YAML subset is sufficient
  since the bracket file has a known, controlled schema.
"""
import asyncio
import logging
import re
from decimal import Decimal, getcontext, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

getcontext().prec = 28

logger = logging.getLogger("aerovyu")

# ---------------------------------------------------------------------------
# Hardcoded US federal 2024 fallback (used when YAML is missing)
# Each tuple: (upper_bound_or_None, rate)
# ---------------------------------------------------------------------------
_US_FEDERAL_2024: List[Tuple[Optional[float], float]] = [
    (11600, 0.10),
    (47150, 0.12),
    (100525, 0.22),
    (191950, 0.24),
    (243725, 0.32),
    (609350, 0.35),
    (None, 0.37),
]

_UK_BASIC_RATE = Decimal("0.20")
_UK_HIGHER_RATE = Decimal("0.40")
_UK_THRESHOLD = Decimal("50270")


def _d(value: Any) -> Decimal:
    return Decimal(str(value))


def _round2(value: Decimal) -> float:
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# ---------------------------------------------------------------------------
# Minimal YAML parser for the known tax_brackets.yaml schema
# ---------------------------------------------------------------------------

def _parse_yaml_brackets(path: Path) -> Optional[Dict[str, Any]]:
    """Parse config/tax_brackets.yaml using only stdlib.

    Supports the exact schema defined in the Phase 6 spec.  Returns None if
    parsing fails so the caller can fall back to hardcoded defaults.
    """
    try:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        result: Dict[str, Any] = {}
        # We only need to extract:
        #   US.federal.2024 brackets list
        #   IN.gst scalar
        #   EU.vat scalar
        #   UK.basic_rate / higher_rate / threshold scalars

        # IN gst
        m = re.search(r"gst\s*:\s*([0-9.]+)", text)
        if m:
            result["IN"] = {"gst": float(m.group(1))}

        # EU vat
        m = re.search(r"vat\s*:\s*([0-9.]+)", text)
        if m:
            result["EU"] = {"vat": float(m.group(1))}

        # UK rates
        uk: Dict[str, float] = {}
        m = re.search(r"basic_rate\s*:\s*([0-9.]+)", text)
        if m:
            uk["basic_rate"] = float(m.group(1))
        m = re.search(r"higher_rate\s*:\s*([0-9.]+)", text)
        if m:
            uk["higher_rate"] = float(m.group(1))
        m = re.search(r"threshold\s*:\s*([0-9]+)", text)
        if m:
            uk["threshold"] = float(m.group(1))
        if uk:
            result["UK"] = uk

        # US federal brackets: lines matching `        - [number_or_null, number]`
        bracket_pattern = re.compile(
            r"^\s*-\s*\[(?P<upper>null|[0-9]+),\s*(?P<rate>[0-9.]+)\]"
        )
        us_brackets: List[Tuple[Optional[float], float]] = []
        in_federal = False
        for line in lines:
            if "federal:" in line:
                in_federal = True
            if in_federal:
                bm = bracket_pattern.match(line)
                if bm:
                    upper_str = bm.group("upper")
                    upper = None if upper_str == "null" else float(upper_str)
                    rate = float(bm.group("rate"))
                    us_brackets.append((upper, rate))

        if us_brackets:
            result["US"] = {"federal": {"2024": us_brackets}}

        return result if result else None
    except Exception as exc:
        logger.warning(f"TaxComplianceAgent: YAML parse error – {exc}. Using defaults.")
        return None


class TaxComplianceAgent(BaseAgent):
    """Computes tax for multiple regions using pluggable bracket tables.

    Capability: ``quant.tax``

    Payload fields
    --------------
    amount   : float  – Gross amount to compute tax on
    region   : str    – "US", "IN", "EU", "UK"
    state    : str    – (optional) US state; rejected with clear error in Phase 6
    vat_rate : float  – (optional) EU VAT rate override (decimal, e.g. 0.20)
    """

    BRACKETS_PATH = Path("config/tax_brackets.yaml")

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        super().__init__(agent_id, ["quant.tax"], bus, token_authority, wiki_index)
        self._config = self._load_config()
        logger.info(
            "TaxComplianceAgent: bracket config loaded.",
            extra={"component": "tax_compliance"},
        )

    # ------------------------------------------------------------------
    # Config loading
    # ------------------------------------------------------------------

    def _validate_config(self, config: Dict[str, Any]) -> bool:
        """Validate parsed config to prevent silent regression from format corruptions."""
        try:
            # 1. Verify US federal 2024 bracket table structure
            us_brackets = config.get("US", {}).get("federal", {}).get("2024")
            if not isinstance(us_brackets, list) or len(us_brackets) < 5:
                logger.error("YAML Validation Error: US federal 2024 brackets must have at least 5 progressive entries.")
                return False
            
            # 2. Check progressive properties (monotonic increase of upper thresholds)
            prev_upper = 0.0
            for idx, (upper, rate) in enumerate(us_brackets):
                if not isinstance(rate, (int, float)) or rate < 0 or rate > 1:
                    logger.error(f"YAML Validation Error: Bracket rate {rate} must be between 0 and 1.")
                    return False
                if idx == len(us_brackets) - 1:
                    if upper is not None:
                        logger.error("YAML Validation Error: The final tax bracket upper threshold must be null.")
                        return False
                else:
                    if upper is None or not isinstance(upper, (int, float)) or upper <= prev_upper:
                        logger.error(f"YAML Validation Error: Bracket threshold {upper} must be positive and strictly increasing.")
                        return False
                    prev_upper = upper
            
            # 3. Check other regions exist
            if "IN" not in config or "gst" not in config["IN"]:
                logger.error("YAML Validation Error: IN gst is missing.")
                return False
            if "EU" not in config or "vat" not in config["EU"]:
                logger.error("YAML Validation Error: EU vat is missing.")
                return False
            if "UK" not in config or "basic_rate" not in config["UK"]:
                logger.error("YAML Validation Error: UK basic_rate is missing.")
                return False
                
            return True
        except Exception as exc:
            logger.error(f"YAML Validation Exception: {exc}")
            return False

    def _load_config(self) -> Dict[str, Any]:
        if self.BRACKETS_PATH.exists():
            parsed = _parse_yaml_brackets(self.BRACKETS_PATH)
            if parsed and self._validate_config(parsed):
                return parsed
        logger.warning(
            "TaxComplianceAgent: tax_brackets.yaml not found, unreadable, or invalid; "
            "using hardcoded US federal 2024 defaults.",
            extra={"component": "tax_compliance"},
        )
        return {
            "US": {"federal": {"2024": _US_FEDERAL_2024}},
            "IN": {"gst": 0.18},
            "EU": {"vat": 0.20},
            "UK": {
                "basic_rate": 0.20,
                "higher_rate": 0.40,
                "threshold": 50270.0,
            },
        }

    # ------------------------------------------------------------------
    # Region calculators (all Decimal-internal)
    # ------------------------------------------------------------------

    def _calc_us(self, amount: Decimal, state: Optional[str]) -> Dict[str, Any]:
        if state:
            return {
                "status": "error",
                "error": (
                    "State tax calculation not yet supported. "
                    "Federal only in Phase 6."
                ),
            }
        brackets = self._config.get("US", {}).get("federal", {}).get("2024", _US_FEDERAL_2024)
        tax = _d(0)
        prev = _d(0)
        for upper, rate in brackets:
            if upper is None:
                # Top bracket – tax everything above prev
                taxable = max(amount - prev, _d(0))
                tax += taxable * _d(rate)
                break
            upper_d = _d(upper)
            if amount <= prev:
                break
            taxable = min(amount, upper_d) - prev
            tax += taxable * _d(rate)
            prev = upper_d
        effective = tax / amount if amount else _d(0)
        return {
            "status": "success",
            "region": "US",
            "tax_amount": _round2(tax),
            "effective_rate": _round2(effective * _d(100)),
            "net_amount": _round2(amount - tax),
        }

    def _calc_in(self, amount: Decimal) -> Dict[str, Any]:
        gst_rate = _d(self._config.get("IN", {}).get("gst", 0.18))
        tax = amount * gst_rate
        effective = gst_rate * _d(100)
        return {
            "status": "success",
            "region": "IN",
            "tax_amount": _round2(tax),
            "effective_rate": _round2(effective),
            "net_amount": _round2(amount + tax),  # GST is added on top
        }

    def _calc_eu(self, amount: Decimal, vat_override: Optional[float]) -> Dict[str, Any]:
        default_vat = self._config.get("EU", {}).get("vat", 0.20)
        vat_rate = _d(vat_override) if vat_override is not None else _d(default_vat)
        tax = amount * vat_rate
        effective = vat_rate * _d(100)
        return {
            "status": "success",
            "region": "EU",
            "tax_amount": _round2(tax),
            "effective_rate": _round2(effective),
            "net_amount": _round2(amount + tax),
        }

    def _calc_uk(self, amount: Decimal) -> Dict[str, Any]:
        uk_cfg = self._config.get("UK", {})
        threshold = _d(uk_cfg.get("threshold", 50270.0))
        basic = _d(uk_cfg.get("basic_rate", 0.20))
        higher = _d(uk_cfg.get("higher_rate", 0.40))

        if amount <= threshold:
            tax = amount * basic
        else:
            tax = threshold * basic + (amount - threshold) * higher
        effective = (tax / amount) if amount else _d(0)
        return {
            "status": "success",
            "region": "UK",
            "tax_amount": _round2(tax),
            "effective_rate": _round2(effective * _d(100)),
            "net_amount": _round2(amount - tax),
        }

    def _compute_sync(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            amount = _d(payload["amount"])
            region = str(payload.get("region", "US")).strip().upper()
        except (KeyError, TypeError, ValueError) as exc:
            return {"status": "error", "error": f"Invalid input: {exc}"}

        if amount <= _d(0):
            return {"status": "error", "error": "amount must be positive."}

        state = payload.get("state")
        vat_override = payload.get("vat_rate")

        # Determine currency default and parse user override
        region_currencies = {
            "US": "USD",
            "IN": "INR",
            "EU": "EUR",
            "UK": "GBP"
        }
        default_currency = region_currencies.get(region, "USD")
        currency = str(payload.get("currency", default_currency)).strip().upper()

        res: Dict[str, Any]
        if region == "US":
            res = self._calc_us(amount, state)
        elif region == "IN":
            res = self._calc_in(amount)
        elif region == "EU":
            res = self._calc_eu(amount, vat_override)
        elif region == "UK":
            res = self._calc_uk(amount)
        else:
            return {
                "status": "error",
                "error": f"Unsupported region '{region}'. Supported: US, IN, EU, UK.",
            }

        if res.get("status") == "success":
            res["currency"] = currency
        return res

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
            "TaxComplianceAgent: region=%s amount=%s",
            payload.get("region"),
            payload.get("amount"),
            extra={"component": "tax_compliance"},
        )

        result = await asyncio.to_thread(self._compute_sync, payload)
        await self.send_response(message, result)
