"""MathSolverAgent – general-purpose safe expression evaluator.

Runs user-supplied mathematical expressions inside a subprocess-isolated
environment that exposes only the ``math`` standard library module.
Financial agents (Amortization, TaxCompliance) do NOT delegate to this
agent; they use ``decimal`` internally for precision arithmetic.
"""
import asyncio
import json
import logging
import subprocess
import sys
import tempfile
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")

# Sandboxed evaluator script template – written to a temp file and executed
# in a subprocess so that malicious expressions cannot affect the host process.
_EVAL_SCRIPT = """\
import math, sys, json
try:
    ns = {{k: getattr(math, k) for k in dir(math) if not k.startswith('_')}}
    result = eval({expr!r}, {{"__builtins__": {{}}}}, ns)
    print(json.dumps({{"result": result}}))
except Exception as e:
    print(json.dumps({{"error": str(e)}}))
"""


class MathSolverAgent(BaseAgent):
    """Subprocess-isolated expression evaluator for general mathematical queries.

    Capability: ``quant.math``

    Accepts any Python-compatible mathematical expression that uses ``math``
    module functions.  The expression is never evaluated in-process; it runs
    in a short-lived subprocess with an empty ``__builtins__`` namespace,
    preventing code injection.
    """

    EVAL_TIMEOUT: int = 5  # seconds

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> None:
        super().__init__(agent_id, ["quant.math"], bus, token_authority, wiki_index)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _evaluate_sync(self, expression: str) -> Dict[str, Any]:
        """Write the sandboxed script to a temp file and execute it synchronously."""
        script_src = _EVAL_SCRIPT.format(expr=expression)

        # NamedTemporaryFile with delete=False so subprocess can open it on Windows
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", delete=False, encoding="utf-8"
        )
        try:
            tmp.write(script_src)
            tmp.close()

            proc = subprocess.run(
                [sys.executable, tmp.name],
                capture_output=True,
                text=True,
                timeout=self.EVAL_TIMEOUT,
            )
            stdout = proc.stdout.strip()
            stderr = proc.stderr.strip()

            if proc.returncode != 0:
                return {
                    "status": "error",
                    "error": stderr or f"subprocess exited with code {proc.returncode}",
                }

            if not stdout:
                return {"status": "error", "error": "Evaluator produced no output."}

            data = json.loads(stdout)
            if "error" in data:
                return {"status": "error", "error": data["error"]}

            result = data["result"]
            # Return as int when the value is a whole number, otherwise float
            if isinstance(result, float) and result.is_integer():
                result = int(result)
            return {"status": "success", "result": result}

        except subprocess.TimeoutExpired:
            return {
                "status": "error",
                "error": f"Expression evaluation timed out after {self.EVAL_TIMEOUT}s.",
            }
        except json.JSONDecodeError as exc:
            return {"status": "error", "error": f"Evaluator JSON parse error: {exc}"}
        except Exception as exc:
            return {"status": "error", "error": str(exc)}
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = (
            message.get("payload") if isinstance(message, dict) else message.payload
        )
        expression: Optional[str] = payload.get("expression") if payload else None

        if not expression or not isinstance(expression, str):
            await self.send_response(
                message,
                {"status": "error", "error": "Payload must contain a non-empty 'expression' string."},
            )
            return

        # Phase 6.1 Micro-Hardening pre-checks
        if len(expression) > 200:
            await self.send_response(
                message,
                {"status": "error", "error": "Expression is too long (maximum 200 characters)."},
            )
            return

        if "__" in expression:
            await self.send_response(
                message,
                {"status": "error", "error": "Expression contains invalid characters ('__')."},
            )
            return

        if "factorial" in expression.lower():
            await self.send_response(
                message,
                {"status": "error", "error": "Expression contains blocked function: 'factorial'."},
            )
            return

        import re
        # Check **[number] or pow(..., [number]) for large exponents
        power_matches = re.findall(r"\*\*\s*([0-9.]+)", expression)
        for m in power_matches:
            try:
                if float(m) > 10000:
                    await self.send_response(
                        message,
                        {"status": "error", "error": "Exponent too large. Maximum exponent size is 10000."},
                    )
                    return
            except ValueError:
                pass

        pow_matches = re.findall(r"pow\s*\(\s*[^,]+,\s*([0-9.]+)", expression)
        for m in pow_matches:
            try:
                if float(m) > 10000:
                    await self.send_response(
                        message,
                        {"status": "error", "error": "Exponent too large. Maximum exponent size is 10000."},
                    )
                    return
            except ValueError:
                pass

        logger.info(
            f"MathSolverAgent: evaluating expression '{expression[:80]}'",
            extra={"component": "math_solver"},
        )

        result = await asyncio.to_thread(self._evaluate_sync, expression)
        await self.send_response(message, result)
