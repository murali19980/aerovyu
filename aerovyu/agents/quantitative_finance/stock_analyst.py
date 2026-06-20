"""StockAnalystAgent – trend analysis from historical OHLCV data.

Design decisions
-----------------
* Default data source: deterministic stub loaded from
  ``benchmarks/stock_data.json`` at startup.
* ``live=True`` attempts a urllib fetch with a 10-second timeout.  On any
  error (URLError, timeout, bad JSON) it falls back to stub data and logs a
  warning.  The live URL is read from the env var
  ``AEROVYU_STOCK_API_URL``; if absent the agent operates in stub-only mode.
* Computed statistics: 14-day moving average, volatility (annualised stdev of
  log daily returns), 14-period RSI.
* LLM trend analysis via OllamaWorker.  Deterministic fallback when the
  worker is offline: MA-slope + volatility heuristic.
* No external packages.  Only stdlib: ``statistics``, ``math``, ``urllib``.
"""
import asyncio
import json
import logging
import math
import os
import statistics
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")

# ---------------------------------------------------------------------------
# Hardcoded minimal fallback dataset (used when benchmarks/stock_data.json
# is absent AND no live fetch is attempted).
# ---------------------------------------------------------------------------
_MINIMAL_STUB: Dict[str, List[Dict[str, Any]]] = {
    "AAPL": [
        {"date": f"2024-01-{d:02d}", "open": 185.0 + d * 0.1,
         "high": 186.0 + d * 0.1, "low": 184.0 + d * 0.1,
         "close": 185.5 + d * 0.15, "volume": 50_000_000}
        for d in range(2, 32)
    ],
    "TCS.NS": [
        {"date": f"2024-01-{d:02d}", "open": 3900.0 + d * 2,
         "high": 3920.0 + d * 2, "low": 3880.0 + d * 2,
         "close": 3910.0 + d * 2.5, "volume": 1_000_000}
        for d in range(2, 32)
    ],
}

LIVE_FETCH_TIMEOUT = 10  # seconds


class StockAnalystAgent(BaseAgent):
    """Analyses historical OHLCV data to produce trend, confidence, and RSI signals.

    Capability: ``quant.stock``

    Payload fields
    --------------
    ticker : str  – e.g. "AAPL", "TCS.NS"
    live   : bool – (optional, default False) attempt live fetch before stub fallback
    """

    STUB_PATH = "benchmarks/stock_data.json"

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        super().__init__(agent_id, ["quant.stock"], bus, token_authority, wiki_index)
        self.llm = ollama_worker
        self._stub_data: Dict[str, List[Dict[str, Any]]] = self._load_stub()
        logger.info(
            "StockAnalystAgent: stub data loaded for tickers: %s",
            list(self._stub_data.keys()),
            extra={"component": "stock_analyst"},
        )

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _load_stub(self) -> Dict[str, List[Dict[str, Any]]]:
        try:
            from pathlib import Path
            p = Path(self.STUB_PATH)
            if p.exists():
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict) and data:
                        return data
        except Exception as exc:
            logger.warning(
                f"StockAnalystAgent: could not load stub – {exc}. Using minimal fallback.",
                extra={"component": "stock_analyst"},
            )
        return _MINIMAL_STUB

    def _fetch_live_sync(self, url: str, ticker: str) -> Optional[List[Dict[str, Any]]]:
        """Synchronous live fetch; called via asyncio.to_thread."""
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "AeroVyu/1.0"},
            )
            with urllib.request.urlopen(req, timeout=LIVE_FETCH_TIMEOUT) as resp:
                body = resp.read().decode("utf-8")
            data = json.loads(body)
            # Accept either a top-level list or {ticker: [...]} dict
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and ticker in data:
                return data[ticker]
            return None
        except (urllib.error.URLError, OSError, json.JSONDecodeError, KeyError) as exc:
            logger.warning(
                f"StockAnalystAgent: live fetch failed ({exc}); falling back to stub.",
                extra={"component": "stock_analyst"},
            )
            return None

    # ------------------------------------------------------------------
    # Statistical computations
    # ------------------------------------------------------------------

    @staticmethod
    def _closes(records: List[Dict[str, Any]]) -> List[float]:
        return [float(r["close"]) for r in records]

    def _moving_average(self, closes: List[float], window: int = 14) -> List[float]:
        if len(closes) < window:
            return []
        return [
            statistics.mean(closes[i : i + window])
            for i in range(len(closes) - window + 1)
        ]

    def _volatility(self, closes: List[float]) -> float:
        """Annualised volatility from log daily returns (stdev × √252)."""
        if len(closes) < 2:
            return 0.0
        log_returns = [
            math.log(closes[i] / closes[i - 1])
            for i in range(1, len(closes))
            if closes[i - 1] > 0 and closes[i] > 0
        ]
        if not log_returns:
            return 0.0
        try:
            stdev = statistics.stdev(log_returns)
        except statistics.StatisticsError:
            return 0.0
        return round(stdev * math.sqrt(252), 6)

    def _rsi(self, closes: List[float], period: int = 14) -> float:
        """Wilder's RSI (14-period)."""
        if len(closes) < period + 1:
            return 50.0
        deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        gains = [max(d, 0.0) for d in deltas]
        losses = [max(-d, 0.0) for d in deltas]

        avg_gain = sum(gains[:period]) / period
        avg_loss = sum(losses[:period]) / period

        for i in range(period, len(deltas)):
            avg_gain = (avg_gain * (period - 1) + gains[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i]) / period

        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return round(100.0 - 100.0 / (1.0 + rs), 2)

    # ------------------------------------------------------------------
    # Deterministic trend fallback
    # ------------------------------------------------------------------

    @staticmethod
    def _deterministic_trend(
        ma_values: List[float], volatility: float
    ) -> Dict[str, Any]:
        """Simple heuristic: MA slope + volatility → trend/confidence."""
        if len(ma_values) < 2:
            return {"trend": "SIDEWAYS", "confidence": "LOW", "anomaly_flag": False}
        slope = ma_values[-1] - ma_values[0]
        if slope > 0:
            trend = "UP"
            confidence = "MEDIUM" if volatility < 0.05 else "LOW"
        elif slope < 0:
            trend = "DOWN"
            confidence = "MEDIUM" if volatility < 0.05 else "LOW"
        else:
            trend = "SIDEWAYS"
            confidence = "LOW"
        anomaly = volatility > 0.30
        return {"trend": trend, "confidence": confidence, "anomaly_flag": anomaly}

    # ------------------------------------------------------------------
    # Core async process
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

        ticker: str = str(payload.get("ticker", "")).strip().upper()
        if not ticker:
            await self.send_response(
                message, {"status": "error", "error": "Missing 'ticker' in payload."}
            )
            return

        use_live: bool = bool(payload.get("live", False))
        records: Optional[List[Dict[str, Any]]] = None

        # -- Data acquisition --------------------------------------------
        if use_live:
            live_url = os.environ.get(
                "AEROVYU_STOCK_API_URL",
                f"http://stub.aerovyu.local/stocks/{ticker}",
            )
            records = await asyncio.to_thread(self._fetch_live_sync, live_url, ticker)

        if records is None:
            records = self._stub_data.get(ticker)

        if not records:
            logger.warning(
                f"StockAnalystAgent: Ticker '{ticker}' requested but not found in stub/live data. "
                f"Available: {sorted(list(self._stub_data.keys()))}",
                extra={"component": "stock_analyst"}
            )
            await self.send_response(
                message,
                {
                    "status": "error",
                    "error": (
                        f"Ticker '{ticker}' not found in data. "
                        f"Available stub tickers: {', '.join(sorted(list(self._stub_data.keys())))}."
                    ),
                },
            )
            return

        # -- Compute statistics ------------------------------------------
        closes = self._closes(records)
        ma_values = self._moving_average(closes)
        ma_current = round(ma_values[-1], 2) if ma_values else None
        volatility = self._volatility(closes)
        rsi = self._rsi(closes)

        stats = {
            "ticker": ticker,
            "data_points": len(records),
            "close_latest": closes[-1] if closes else None,
            "moving_average_14": ma_current,
            "volatility_annualised": volatility,
            "rsi_14": rsi,
        }

        # -- LLM trend analysis -----------------------------------------
        trend_result: Dict[str, Any]
        if self.llm and not getattr(self.llm, "_offline", False):
            try:
                system_prompt = (
                    "You are a financial analyst. Based on the following metrics, "
                    "identify the trend (UP/DOWN/SIDEWAYS), confidence (HIGH/MEDIUM/LOW), "
                    "and any anomaly flag. Return ONLY JSON with keys: "
                    "trend, confidence, anomaly_flag, summary."
                )
                user_prompt = json.dumps(stats)
                res = await self.llm.enqueue(system_prompt, user_prompt, timeout=15.0)

                if res and not res.get("mock"):
                    # Parse nested JSON if needed
                    if isinstance(res, str):
                        res = json.loads(res)
                    trend_result = {
                        "trend": res.get("trend", "SIDEWAYS"),
                        "confidence": res.get("confidence", "LOW"),
                        "anomaly_flag": bool(res.get("anomaly_flag", False)),
                        "summary": res.get("summary", ""),
                    }
                else:
                    raise ValueError("LLM returned mock/empty response.")
            except Exception as exc:
                logger.warning(
                    f"StockAnalystAgent: LLM analysis failed ({exc}); using deterministic fallback.",
                    extra={"component": "stock_analyst"},
                )
                trend_result = self._deterministic_trend(ma_values, volatility)
                trend_result["summary"] = "Deterministic fallback (LLM unavailable)."
        else:
            trend_result = self._deterministic_trend(ma_values, volatility)
            trend_result["summary"] = "Deterministic fallback (LLM unavailable)."

        await self.send_response(
            message,
            {
                "status": "success",
                "ticker": ticker,
                **stats,
                **trend_result,
            },
        )
