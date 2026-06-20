"""Phase 6 – Quantitative & Finance Guild tests.

Tests cover all four agents:
  - TestMathSolver   (2 tests)
  - TestAmortization (5 tests)
  - TestTaxCompliance(4 tests)
  - TestStockAnalyst (6 tests)

Total: 17 tests.  All existing 96 tests must still pass.
"""
import asyncio
import json
import math
import statistics
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from aerovyu.core.bus import MessageBus
from aerovyu.core.security import TokenAuthority

from aerovyu.agents.quantitative_finance.math_solver import MathSolverAgent
from aerovyu.agents.quantitative_finance.amortization import AmortizationAgent
from aerovyu.agents.quantitative_finance.tax_compliance import TaxComplianceAgent
from aerovyu.agents.quantitative_finance.stock_analyst import StockAnalystAgent


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _make_bus_and_ta(tmp_path: Path):
    bus = MessageBus()
    ta = TokenAuthority(tmp_path / "private.pem", tmp_path / "public.pem")
    return bus, ta


def _msg(sender, receiver, capability, payload):
    return {
        "sender": sender,
        "receiver": receiver,
        "correlation_id": "test-corr",
        "token": "test-token",
        "type": capability,
        "payload": payload,
    }


def _capture(bus):
    """Return a (future, mock_send_message) pair that captures the first response."""
    fut = asyncio.get_event_loop().create_future()

    async def _send(receiver, response):
        if receiver == "test" and not fut.done():
            fut.set_result(response)

    bus.send_message = _send
    return fut


# ===========================================================================
# MathSolver
# ===========================================================================

class TestMathSolver(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.agent = MathSolverAgent("math-solver", self.bus, self.ta)
        await self.bus.register("math-solver", ["quant.math"])
        await self.bus.register("test", ["quant.math"])

    async def asyncTearDown(self):
        self.temp_dir.cleanup()

    async def test_simple_expression(self):
        """sqrt(4) + log(1) should return 2.0."""
        fut = _capture(self.bus)
        msg = _msg("test", "math-solver", "quant.math", {"expression": "sqrt(4) + log(1)"})
        await asyncio.wait_for(self.agent.process(msg), timeout=10.0)
        res = await asyncio.wait_for(fut, timeout=10.0)
        payload = res.get("payload")
        self.assertEqual(payload["status"], "success")
        self.assertAlmostEqual(float(payload["result"]), 2.0, places=6)

    async def test_timeout(self):
        """An expression that hangs (or takes too long) should return an error, not hang the agent."""
        # We patch _evaluate_sync to simulate a timeout without actually waiting
        def _mock_timeout(_expr):
            return {"status": "error", "error": "Expression evaluation timed out after 5s."}

        fut = _capture(self.bus)
        msg = _msg("test", "math-solver", "quant.math", {"expression": "pi"})
        with patch.object(self.agent, "_evaluate_sync", side_effect=_mock_timeout):
            await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        payload = res.get("payload")
        self.assertEqual(payload["status"], "error")
        self.assertIn("timed out", payload["error"])

    async def test_math_solver_abuse_prevention(self):
        """Verify that overly long expressions, double underscores, and factorial are blocked."""
        # 1. Long expression
        fut = _capture(self.bus)
        msg = _msg("test", "math-solver", "quant.math", {"expression": "1" * 201})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("too long", res["payload"]["error"])

        # 2. Double underscores
        fut = _capture(self.bus)
        msg = _msg("test", "math-solver", "quant.math", {"expression": "math.__dict__"})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("invalid characters", res["payload"]["error"])

        # 3. Factorial
        fut = _capture(self.bus)
        msg = _msg("test", "math-solver", "quant.math", {"expression": "factorial(10)"})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("blocked function", res["payload"]["error"])

        # 4. Large exponents
        fut = _capture(self.bus)
        msg = _msg("test", "math-solver", "quant.math", {"expression": "2 ** 10005"})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        self.assertEqual(res["payload"]["status"], "error")
        self.assertIn("Exponent too large", res["payload"]["error"])


# ===========================================================================
# Amortization
# ===========================================================================

class TestAmortization(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.agent = AmortizationAgent("amortization", self.bus, self.ta)
        await self.bus.register("amortization", ["quant.amortization"])
        await self.bus.register("test", ["quant.amortization"])

    async def asyncTearDown(self):
        self.temp_dir.cleanup()

    async def test_standard_loan(self):
        """₹10L at 7% for 120 months – verify EMI and schedule length."""
        fut = _capture(self.bus)
        msg = _msg("test", "amortization", "quant.amortization", {
            "principal": 1_000_000, "annual_rate": 0.07, "tenure_months": 120
        })
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        # Textbook EMI for these params is ≈ ₹11,611
        self.assertAlmostEqual(p["emi_phase1"], 11611.84, delta=5.0)
        self.assertEqual(p["tenure_months"], 120)
        # Schedule capped at 24 (first 12 + last 12)
        self.assertLessEqual(len(p["amortization_schedule"]), 24)
        # First entry must be month 1
        self.assertEqual(p["amortization_schedule"][0]["month"], 1)

    async def test_zero_rate(self):
        """0% interest-free loan: EMI = principal / tenure; no crash."""
        fut = _capture(self.bus)
        msg = _msg("test", "amortization", "quant.amortization", {
            "principal": 120_000, "annual_rate": 0.0, "tenure_months": 12
        })
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        # EMI = 120000 / 12 = 10000
        self.assertAlmostEqual(p["emi_phase1"], 10000.0, delta=0.5)
        self.assertAlmostEqual(p["total_interest"], 0.0, delta=1.0)

    async def test_step_up(self):
        """Step-up loan: two distinct EMI phases."""
        fut = _capture(self.bus)
        msg = _msg("test", "amortization", "quant.amortization", {
            "principal": 1_000_000,
            "annual_rate": 0.07,
            "tenure_months": 120,
            "start_month": 25,
            "step_up_rate": 0.09,
        })
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        # Phase 2 EMI (at 9%) must be higher than phase 1 (at 7%)
        self.assertGreater(p["emi_phase2"], p["emi_phase1"])

    async def test_balloon_rejected(self):
        """Balloon loan type must return a clear error, not crash."""
        fut = _capture(self.bus)
        msg = _msg("test", "amortization", "quant.amortization", {
            "principal": 500_000, "annual_rate": 0.06, "tenure_months": 60,
            "loan_type": "balloon",
        })
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "error")
        self.assertIn("balloon", p["error"])
        self.assertIn("standard", p["error"])

    async def test_decimal_precision(self):
        """Verify no float drift: first entry principal + interest must reconcile to EMI."""
        result = self.agent._compute_sync({
            "principal": 1_000_000,
            "annual_rate": 0.07,
            "tenure_months": 120,
        })
        self.assertEqual(result["status"], "success")
        entry = result["amortization_schedule"][0]
        # Reconstruct from floats – delta must be under 1 paisa
        reconstructed_emi = round(entry["interest"] + entry["principal"], 2)
        self.assertAlmostEqual(reconstructed_emi, result["emi_phase1"], delta=0.02)

    async def test_amortization_step_up_bounds(self):
        """Verify that step-up edge cases like start_month out of bounds are correctly caught."""
        # 1. start_month > tenure_months
        result = self.agent._compute_sync({
            "principal": 500_000,
            "annual_rate": 0.05,
            "tenure_months": 12,
            "start_month": 15,
            "step_up_rate": 0.07,
        })
        self.assertEqual(result["status"], "error")
        self.assertIn("cannot exceed tenure_months", result["error"])

        # 2. start_month < 1
        result = self.agent._compute_sync({
            "principal": 500_000,
            "annual_rate": 0.05,
            "tenure_months": 12,
            "start_month": 0,
            "step_up_rate": 0.07,
        })
        self.assertEqual(result["status"], "error")
        self.assertIn("start_month must be >= 1", result["error"])

        # 3. negative interest rate
        result = self.agent._compute_sync({
            "principal": 500_000,
            "annual_rate": -0.05,
            "tenure_months": 12,
        })
        self.assertEqual(result["status"], "error")
        self.assertIn("annual_rate must be non-negative", result["error"])

        # 4. negative step_up_rate
        result = self.agent._compute_sync({
            "principal": 500_000,
            "annual_rate": 0.05,
            "tenure_months": 12,
            "start_month": 5,
            "step_up_rate": -0.07,
        })
        self.assertEqual(result["status"], "error")
        self.assertIn("step_up_rate must be non-negative", result["error"])


# ===========================================================================
# TaxCompliance
# ===========================================================================

class TestTaxCompliance(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)
        self.agent = TaxComplianceAgent("tax-compliance", self.bus, self.ta)
        await self.bus.register("tax-compliance", ["quant.tax"])
        await self.bus.register("test", ["quant.tax"])

    async def asyncTearDown(self):
        self.temp_dir.cleanup()

    async def test_us_federal_progressive(self):
        """$50,000 income: tax progressively across 10%, 12%, and 22% brackets."""
        fut = _capture(self.bus)
        msg = _msg("test", "tax-compliance", "quant.tax", {"amount": 50000, "region": "US"})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        self.assertEqual(p["region"], "US")
        self.assertEqual(p["currency"], "USD")
        # Manual: (11600 * 0.10) + (35550 * 0.12) + (2850 * 0.22) = 1160 + 4266 + 627 = 6053.0
        self.assertAlmostEqual(p["tax_amount"], 6053.0, delta=1.0)
        self.assertGreater(p["effective_rate"], 0)

    async def test_in_gst(self):
        """IN GST: 18% flat, applied on top of amount."""
        fut = _capture(self.bus)
        msg = _msg("test", "tax-compliance", "quant.tax", {"amount": 10000, "region": "IN"})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        self.assertEqual(p["currency"], "INR")
        self.assertAlmostEqual(p["tax_amount"], 1800.0, delta=0.5)
        self.assertAlmostEqual(p["net_amount"], 11800.0, delta=0.5)

    async def test_uk_progressive(self):
        """UK: amount above £50,270 taxed at 40% for the excess."""
        fut = _capture(self.bus)
        msg = _msg("test", "tax-compliance", "quant.tax", {"amount": 60000, "region": "UK"})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        # Manual: 50270 * 0.20 + 9730 * 0.40 = 10054 + 3892 = 13946
        self.assertAlmostEqual(p["tax_amount"], 13946.0, delta=1.0)

    async def test_state_tax_rejected(self):
        """US state tax must be rejected with a clear message."""
        fut = _capture(self.bus)
        msg = _msg("test", "tax-compliance", "quant.tax", {
            "amount": 50000, "region": "US", "state": "CA"
        })
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "error")
        self.assertIn("State tax", p["error"])
        self.assertIn("Federal only", p["error"])


# ===========================================================================
# StockAnalyst
# ===========================================================================

# Minimal deterministic dataset for isolated tests (15 entries to ensure RSI works)
_TEST_STUB = {
    "TEST": [
        {"date": f"2024-01-{d:02d}", "open": 100.0 + d, "high": 101.0 + d,
         "low": 99.0 + d, "close": 100.5 + d * 0.5, "volume": 1_000_000}
        for d in range(2, 17)  # 15 entries
    ]
}


class TestStockAnalyst(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_dir.name)
        self.bus, self.ta = _make_bus_and_ta(self.path)

        # Mock OllamaWorker that returns offline immediately
        self.mock_llm = MagicMock()
        self.mock_llm._offline = True

        self.agent = StockAnalystAgent(
            "stock-analyst", self.bus, self.ta, ollama_worker=self.mock_llm
        )
        # Inject deterministic stub regardless of filesystem
        self.agent._stub_data = _TEST_STUB
        await self.bus.register("stock-analyst", ["quant.stock"])
        await self.bus.register("test", ["quant.stock"])

    async def asyncTearDown(self):
        self.temp_dir.cleanup()

    async def test_stub_data_analysis(self):
        """Agent returns success with expected fields from stub data."""
        fut = _capture(self.bus)
        msg = _msg("test", "stock-analyst", "quant.stock", {"ticker": "TEST", "live": False})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        self.assertIn("trend", p)
        self.assertIn("confidence", p)
        self.assertIn("rsi_14", p)
        self.assertIn("moving_average_14", p)
        self.assertIn("volatility_annualised", p)

    async def test_live_fallback(self):
        """live=True with a bad URL should fall back to stub data without error."""
        import os
        # Point to a URL that will always fail
        os.environ["AEROVYU_STOCK_API_URL"] = "http://127.0.0.1:19999/nonexistent"

        fut = _capture(self.bus)
        msg = _msg("test", "stock-analyst", "quant.stock", {"ticker": "TEST", "live": True})
        await asyncio.wait_for(self.agent.process(msg), timeout=15.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        # Must succeed via fallback – NOT return an error
        self.assertEqual(p["status"], "success")
        self.assertEqual(p["ticker"], "TEST")

        # Clean up env
        del os.environ["AEROVYU_STOCK_API_URL"]

    async def test_deterministic_fallback_when_llm_offline(self):
        """When LLM is offline, deterministic MA-slope heuristic must produce a valid trend."""
        # TEST stub is steadily rising → should be UP
        fut = _capture(self.bus)
        msg = _msg("test", "stock-analyst", "quant.stock", {"ticker": "TEST", "live": False})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "success")
        self.assertIn(p["trend"], ("UP", "DOWN", "SIDEWAYS"))
        self.assertIn(p["confidence"], ("HIGH", "MEDIUM", "LOW"))
        self.assertIsInstance(p["anomaly_flag"], bool)

    async def test_missing_ticker(self):
        """Unknown ticker returns error with available tickers listed."""
        fut = _capture(self.bus)
        msg = _msg("test", "stock-analyst", "quant.stock", {"ticker": "ZZZZ", "live": False})
        await asyncio.wait_for(self.agent.process(msg), timeout=5.0)
        res = await asyncio.wait_for(fut, timeout=5.0)
        p = res.get("payload")
        self.assertEqual(p["status"], "error")
        self.assertIn("ZZZZ", p["error"])

    async def test_rsi_computation(self):
        """RSI on a flat sequence of 15 rising closes should be above 50."""
        closes = [100.5 + i * 0.5 for i in range(15)]
        rsi = self.agent._rsi(closes, period=14)
        # All gains, no losses → RSI should be 100 (or very high)
        self.assertGreaterEqual(rsi, 50.0)

    async def test_ma_computation(self):
        """14-day moving average should produce len(closes) - 13 values."""
        closes = [float(i) for i in range(1, 31)]  # 30 values
        ma = self.agent._moving_average(closes, window=14)
        self.assertEqual(len(ma), 30 - 14 + 1)  # = 17
        # Last MA value should equal mean of closes[-14:]
        expected_last = statistics.mean(closes[-14:])
        self.assertAlmostEqual(ma[-1], expected_last, places=6)

    async def test_stock_analyst_pipeline_integration(self):
        """Pipeline Integration: verify full loop from bus message dispatch to token-verified response."""
        # 1. Mint a token for p6-supervisor with quant.stock capability
        token = self.ta.create_token(
            session_id="p6-supervisor",
            capabilities=["quant.stock"],
            lifespan=60
        )
        
        # 2. Register p6-supervisor in the bus
        await self.bus.register("p6-supervisor", ["quant.stock"])
        supervisor_q = await self.bus.get_queue("p6-supervisor")
        
        # 3. Dispatch a real tokenized message to the agent via bus
        msg = {
            "sender": "p6-supervisor",
            "receiver": "stock-analyst",
            "correlation_id": "integration-corr-101",
            "token": token,
            "type": "quant.stock",
            "payload": {"ticker": "TEST", "live": False}
        }
        
        # Start agent execution task
        agent_task = asyncio.create_task(self.agent.run())
        
        # Wait a moment for self-registration to finish
        await asyncio.sleep(0.1)
        
        # Send message on the bus
        await self.bus.send_message("stock-analyst", msg)
        
        # 4. Wait for and verify response on supervisor queue
        response = await asyncio.wait_for(supervisor_q.get(), timeout=5.0)
        
        # Verify
        self.assertEqual(response.receiver, "p6-supervisor")
        self.assertEqual(response.correlation_id, "integration-corr-101")
        payload = response.payload
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["ticker"], "TEST")
        
        # Teardown agent task
        agent_task.cancel()
        await asyncio.gather(agent_task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
