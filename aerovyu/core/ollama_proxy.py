"""ollama_proxy.py – Transparent audit proxy wrapping OllamaWorker.

Phase 13 – OllamaProxy intercepts every LLM call, writes a structured JSON-lines
audit record to ``logs/ollama_audit.jsonl``, and forwards the call to the
underlying OllamaWorker instance.

Design goals:
  - Zero changes to agent call-sites: OllamaProxy.enqueue matches the OllamaWorker
    signature so agents can swap transparently.
  - Attribute forwarding via __getattr__ ensures legacy attribute access
    (e.g. ``._offline``, ``._model_name``) still reaches the real worker.
  - Audit log is written with ``os.makedirs(..., exist_ok=True)`` so the log
    directory is created automatically.
"""

import json
import logging
import os
import time
import uuid
from typing import Any, Dict, Optional

logger = logging.getLogger("aerovyu.core.ollama_proxy")

_AUDIT_TRUNCATE_CHARS = 100  # How many prompt chars to store in the audit log


class OllamaProxy:
    """Lightweight audit proxy wrapping an OllamaWorker instance.

    Usage::

        proxy = OllamaProxy(worker)
        result = await proxy.enqueue(system_prompt, user_prompt, agent_id="my-agent", capability="data.scrape")

    The proxy is fully transparent: any attribute not defined here is delegated to
    the underlying worker via ``__getattr__``, so code like ``not proxy._offline``
    continues to work without modification.
    """

    def __init__(
        self,
        ollama_worker: Any,
        audit_log_path: str = "logs/ollama_audit.jsonl",
    ) -> None:
        """Initializes the OllamaProxy.

        Args:
            ollama_worker: The real OllamaWorker instance to wrap.
            audit_log_path: Path to the JSON-lines audit log file.
                            Parent directories are created automatically.
        """
        # Store under mangled names to avoid __getattr__ infinite recursion
        object.__setattr__(self, "_proxy_worker", ollama_worker)
        object.__setattr__(self, "_proxy_audit_log_path", audit_log_path)
        os.makedirs(os.path.dirname(audit_log_path) if os.path.dirname(audit_log_path) else ".", exist_ok=True)

    # ------------------------------------------------------------------
    # Transparent attribute delegation
    # ------------------------------------------------------------------

    def __getattr__(self, name: str) -> Any:
        """Delegates unknown attribute access to the underlying worker."""
        worker = object.__getattribute__(self, "_proxy_worker")
        return getattr(worker, name)

    # ------------------------------------------------------------------
    # Core proxied method
    # ------------------------------------------------------------------

    async def enqueue(
        self,
        system_prompt: str,
        user_prompt: str,
        timeout: float = 30.0,
        model_override: Optional[str] = None,
        agent_id: str = "unknown",
        capability: str = "unknown",
    ) -> Dict[str, Any]:
        """Wraps OllamaWorker.enqueue with pre/post audit logging.

        The ``agent_id`` and ``capability`` kwargs are used only for audit
        records and are NOT forwarded to the underlying worker.

        Args:
            system_prompt: System context for the LLM.
            user_prompt: User content for the LLM.
            timeout: Maximum seconds to wait for the inference result.
            model_override: Optional model name override forwarded to the worker.
            agent_id: Originating agent identifier (for audit trail only).
            capability: Agent capability string (for audit trail only).

        Returns:
            The dict returned by the underlying OllamaWorker.
        """
        worker = object.__getattribute__(self, "_proxy_worker")
        audit_log_path = object.__getattribute__(self, "_proxy_audit_log_path")
        call_id = str(uuid.uuid4())
        req_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        # --- Pre-call audit record ---
        req_record: Dict[str, Any] = {
            "call_id": call_id,
            "event": "llm_request",
            "timestamp": req_ts,
            "agent_id": agent_id,
            "capability": capability,
            "system_prompt_preview": system_prompt[:_AUDIT_TRUNCATE_CHARS],
            "user_prompt_preview": user_prompt[:_AUDIT_TRUNCATE_CHARS],
            "timeout": timeout,
            "model_override": model_override,
        }
        self._append_audit(audit_log_path, req_record)

        # --- Delegate to real worker ---
        success = True
        result: Dict[str, Any] = {}
        try:
            result = await worker.enqueue(
                system_prompt,
                user_prompt,
                timeout=timeout,
                model_override=model_override,
            )
        except Exception as exc:
            success = False
            result = {"error": str(exc), "content": ""}
            raise
        finally:
            resp_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            resp_record: Dict[str, Any] = {
                "call_id": call_id,
                "event": "llm_response",
                "timestamp": resp_ts,
                "agent_id": agent_id,
                "capability": capability,
                "success": success,
                "response_length": len(str(result)),
                "is_mock": result.get("mock", False) if isinstance(result, dict) else False,
            }
            self._append_audit(audit_log_path, resp_record)

        return result

    # ------------------------------------------------------------------
    # Passthrough for run() so OllamaProxy can be used as a drop-in for
    # OllamaWorker in the asyncio task loop
    # ------------------------------------------------------------------

    async def run(self) -> None:  # pragma: no cover
        """Delegates run() to the underlying worker."""
        worker = object.__getattribute__(self, "_proxy_worker")
        await worker.run()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _append_audit(path: str, record: Dict[str, Any]) -> None:
        """Appends a JSON-lines record to the audit log file."""
        try:
            os.makedirs(os.path.dirname(path) if os.path.dirname(path) else ".", exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except Exception as exc:
            logger.warning(f"OllamaProxy: Failed to write audit record: {exc}")
