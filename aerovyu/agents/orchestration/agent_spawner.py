"""agent_spawner.py – Autonomous Agent Spawning Pipeline.

Phase 13 – AgentSpawner orchestrates a closed-loop pipeline:
  1. Generate agent boilerplate via ArchitectureCoder.
  2. Review the generated code via CodeReviewer.
  3. Benchmark via BenchmarkAgent.
  4. If all pass: move file to final guild directory and publish agent.spawned.
  5. Human-veto gate for restricted capabilities (env AEROVYU_RESTRICTED_CAPABILITIES).
"""

import asyncio
import logging
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.orchestration.agent_spawner")

# Seconds to wait for human approval before auto-rejecting
_HUMAN_APPROVAL_TIMEOUT = 300.0


def _get_restricted_capabilities() -> List[str]:
    """Returns the list of restricted capability prefixes from environment."""
    raw = os.environ.get("AEROVYU_RESTRICTED_CAPABILITIES", "")
    return [c.strip() for c in raw.split(",") if c.strip()]


def _infer_guild_dir(capability: str) -> str:
    """Infers the agent sub-directory from the capability prefix."""
    prefix_map = {
        "orchestrator": "orchestration",
        "data": "data_intake",
        "storage": "data_management",
        "security": "security_compliance",
        "compliance": "security_compliance",
        "finance": "quantitative_finance",
        "engineer": "engineering_code",
        "code": "engineering_code",
        "output": "output_docs",
        "specialist": "specialist",
        "ui": "ui",
    }
    prefix = capability.split(".")[0] if "." in capability else capability
    return prefix_map.get(prefix, "orchestration")


class AgentSpawner(BaseAgent):
    """AgentSpawner orchestrates autonomous agent generation, review, and registration.

    Capability: orchestrator.spawn

    Expected message payload keys:
        brief (str): Natural-language description of what the new agent should do.
        agent_name (str): Class name for the new agent (e.g. "MyNewAgent").
        capability (str): Capability string the new agent will expose (e.g. "data.fetch_rss").
    """

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(agent_id, ["orchestrator.spawn"], bus, token_authority, wiki_index)
        # Directory where generated code is staged before review
        self._staging_dir = Path("staging")
        self._staging_dir.mkdir(exist_ok=True)
        # Map from spawn approval correlation_id -> asyncio.Future
        self._pending_approvals: Dict[str, asyncio.Future] = {}

    # ------------------------------------------------------------------
    # Internal bus-call helper
    # ------------------------------------------------------------------

    async def _call(
        self,
        receiver: str,
        msg_type: str,
        payload: Dict[str, Any],
        capability: str,
        timeout: float = 60.0,
    ) -> Dict[str, Any]:
        """Sends a message to another agent and awaits its response."""
        temp_id = f"spawner-tmp-{uuid.uuid4()}"
        await self.bus.register(temp_id, [])
        temp_queue = await self.bus.get_queue(temp_id)
        token = self.token_authority.create_token(temp_id, [capability], lifespan=120)
        msg = {
            "sender": temp_id,
            "receiver": receiver,
            "correlation_id": str(uuid.uuid4()),
            "token": token,
            "type": msg_type,
            "payload": payload,
        }
        try:
            await self.bus.send_message(receiver, msg)
            resp = await asyncio.wait_for(temp_queue.get(), timeout=timeout)
            temp_queue.task_done()
            return resp.get("payload") if isinstance(resp, dict) else getattr(resp, "payload", {})
        except Exception as exc:
            logger.error(f"AgentSpawner._call({receiver}): {exc}")
            return {"status": "error", "error": str(exc)}
        finally:
            await self.bus.unregister(temp_id)

    # ------------------------------------------------------------------
    # Human veto gate
    # ------------------------------------------------------------------

    async def _request_human_approval(self, agent_name: str, capability: str, corr_id: str) -> bool:
        """Publishes a spawn.approval_required event and waits for approval.

        Returns True if approved within timeout, False otherwise.
        """
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending_approvals[corr_id] = future

        # Publish veto event
        try:
            veto_token = self.token_authority.create_token(
                self.agent_id, ["orchestrator.audit"], lifespan=60
            )
            await self.bus.send_message("agent-kernel-auditor", {
                "sender": self.agent_id,
                "receiver": "agent-kernel-auditor",
                "correlation_id": corr_id,
                "token": veto_token,
                "type": "audit.record",
                "payload": {
                    "event": "spawn.approval_required",
                    "agent_name": agent_name,
                    "capability": capability,
                    "approval_correlation_id": corr_id,
                },
            })
        except Exception as pub_err:
            logger.warning(f"AgentSpawner: could not publish approval_required event: {pub_err}")

        logger.info(
            f"AgentSpawner: Human approval required for capability '{capability}'. "
            f"Waiting up to {_HUMAN_APPROVAL_TIMEOUT}s (corr_id={corr_id})."
        )

        try:
            approved = await asyncio.wait_for(future, timeout=_HUMAN_APPROVAL_TIMEOUT)
            return bool(approved)
        except asyncio.TimeoutError:
            logger.warning(f"AgentSpawner: Human approval timed out for corr_id={corr_id}.")
            return False
        finally:
            self._pending_approvals.pop(corr_id, None)

    def approve_spawn(self, corr_id: str, approved: bool = True) -> None:
        """External hook: call this to resolve a pending human-approval future.

        Args:
            corr_id: The approval correlation ID published in spawn.approval_required.
            approved: True to approve the spawn, False to reject.
        """
        future = self._pending_approvals.get(corr_id)
        if future and not future.done():
            future.set_result(approved)

    # ------------------------------------------------------------------
    # Main process()
    # ------------------------------------------------------------------

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Runs the autonomous spawning pipeline."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        brief = payload.get("brief", "")
        agent_name = payload.get("agent_name", "")
        capability = payload.get("capability", "")

        if not brief or not agent_name or not capability:
            await self.send_response(
                message,
                {"status": "error", "error": "Missing required fields: brief, agent_name, capability."},
            )
            return

        corr_id = (
            message.get("correlation_id") if isinstance(message, dict) else message.correlation_id
        ) or str(uuid.uuid4())

        logger.info(f"AgentSpawner: Starting pipeline for '{agent_name}' capability='{capability}'")

        # ---------------------------------------------------------
        # Step 1: Generate agent file via ArchitectureCoder
        # ---------------------------------------------------------
        logger.info("AgentSpawner Step 1: Generating boilerplate via ArchitectureCoder...")
        gen_resp = await self._call(
            "agent-architect",
            "code.architect",
            {"agent_name": agent_name, "capability": capability, "description": brief},
            "code.architect",
            timeout=90.0,
        )
        if gen_resp.get("status") != "success":
            await self.send_response(
                message,
                {"status": "error", "stage": "generation",
                 "error": gen_resp.get("error", "ArchitectureCoder failed.")},
            )
            return

        staged_file = gen_resp.get("staged_file") or gen_resp.get("file_path", "")
        if not staged_file or not Path(staged_file).exists():
            await self.send_response(
                message,
                {"status": "error", "stage": "generation",
                 "error": f"Generated file not found: '{staged_file}'."},
            )
            return

        # ---------------------------------------------------------
        # Step 2: Review via CodeReviewer
        # ---------------------------------------------------------
        logger.info(f"AgentSpawner Step 2: Reviewing '{staged_file}' via CodeReviewer...")
        with open(staged_file, "r", encoding="utf-8") as fh:
            source_code = fh.read()

        review_resp = await self._call(
            "code-reviewer",
            "security.code_review",
            {"code": source_code, "filename": Path(staged_file).name},
            "security.code_review",
            timeout=120.0,
        )
        if review_resp.get("status") != "approved":
            await self.send_response(
                message,
                {"status": "error", "stage": "review",
                 "error": "CodeReviewer rejected the generated agent.",
                 "review_feedback": review_resp.get("feedback", review_resp.get("error", ""))},
            )
            return

        # ---------------------------------------------------------
        # Step 3: Benchmark via BenchmarkAgent
        # ---------------------------------------------------------
        logger.info("AgentSpawner Step 3: Running benchmark tests via BenchmarkAgent...")
        bench_resp = await self._call(
            "agent-benchmark",
            "orchestrator.benchmark",
            {"target_file": staged_file, "capability": capability},
            "orchestrator.benchmark",
            timeout=120.0,
        )
        if bench_resp.get("status") != "success":
            await self.send_response(
                message,
                {"status": "error", "stage": "benchmark",
                 "error": "BenchmarkAgent tests failed.",
                 "test_results": bench_resp.get("results", bench_resp.get("error", ""))},
            )
            return

        # ---------------------------------------------------------
        # Step 4: Human-veto for restricted capabilities
        # ---------------------------------------------------------
        restricted = _get_restricted_capabilities()
        if restricted and any(capability.startswith(r) for r in restricted):
            logger.info(f"AgentSpawner: '{capability}' is restricted – requesting human approval.")
            approved = await self._request_human_approval(agent_name, capability, corr_id)
            if not approved:
                await self.send_response(
                    message,
                    {"status": "error", "stage": "human_veto",
                     "error": "Spawn rejected: human veto or approval timeout."},
                )
                return

        # ---------------------------------------------------------
        # Step 5: Move file to final guild directory
        # ---------------------------------------------------------
        guild_dir_name = _infer_guild_dir(capability)
        agents_root = Path(__file__).resolve().parents[1]  # aerovyu/agents/
        final_dir = agents_root / guild_dir_name
        final_dir.mkdir(parents=True, exist_ok=True)
        final_path = final_dir / Path(staged_file).name

        try:
            shutil.move(str(staged_file), str(final_path))
        except Exception as mv_err:
            await self.send_response(
                message,
                {"status": "error", "stage": "file_move",
                 "error": f"Failed to move staged file to guild directory: {mv_err}"},
            )
            return

        # ---------------------------------------------------------
        # Step 6: Publish agent.spawned event
        # ---------------------------------------------------------
        integration_fragment = {
            "agent_id": f"agent-{agent_name.lower().replace('_', '-')}",
            "capability": capability,
            "file_path": str(final_path),
            "guild": guild_dir_name,
        }

        try:
            pub_token = self.token_authority.create_token(
                self.agent_id, ["orchestrator.audit"], lifespan=60
            )
            await self.bus.send_message("agent-kernel-auditor", {
                "sender": self.agent_id,
                "receiver": "agent-kernel-auditor",
                "correlation_id": corr_id,
                "token": pub_token,
                "type": "audit.record",
                "payload": {
                    "event": "agent.spawned",
                    **integration_fragment,
                },
            })
        except Exception as pub_err:
            logger.warning(f"AgentSpawner: could not publish agent.spawned event: {pub_err}")

        logger.info(f"AgentSpawner: Successfully spawned '{agent_name}' at '{final_path}'.")
        await self.send_response(
            message,
            {
                "status": "success",
                "agent_file": str(final_path),
                "integration_fragment": integration_fragment,
            },
        )
