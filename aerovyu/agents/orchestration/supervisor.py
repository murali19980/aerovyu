import asyncio
import json
import logging
import uuid
from typing import Dict, List, Any, Tuple, Optional, Union

from aerovyu.agents.base import BaseAgent
from aerovyu.core.encryption import DataVault
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class SupervisorAgent(BaseAgent):
    """SupervisorAgent coordinates high-level goal planning and execution across AeroVyu.

    Generates sequential sub-task execution plans, mints scoped tokens, registers ephemeral queues,
    orchestrates execution, and encrypts summary reports.
    """

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        data_vault: DataVault,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the SupervisorAgent."""
        super().__init__(agent_id, ["orchestrator.supervisor"], bus, token_authority, wiki_index)
        self.data_vault = data_vault

    def _build_plan(self, goal: str) -> Tuple[Optional[List[Dict[str, Any]]], List[str]]:
        """Determines task capability steps and plans based on goal classification."""
        if goal == "TEST_ECHO":
            plan = [
                {
                    "agent_id": "agent-demo",
                    "type": "demo.test",
                    "payload": {"echo": "Hello from Supervisor"},
                }
            ]
            return plan, ["demo.test"]

        elif goal == "TEST_FRAGMENT":
            plan = [
                {
                    "agent_id": "agent-task-fragmenter",
                    "type": "orchestrator.fragment",
                    "payload": {"task": "Test fragmentation"},
                }
            ]
            return plan, ["orchestrator.fragment"]

        elif goal == "TEST_CONFIDENCE":
            plan = [
                {
                    "agent_id": "agent-confidence",
                    "type": "confidence.update",
                    "payload": {"agent_id": "agent-demo", "score": 0.95},
                }
            ]
            return plan, ["orchestrator.confidence"]

        return None, []

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes high-level goals by building, elevating, and running sub-tasks."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        goal = payload.get("goal")

        if not goal:
            await self.send_response(message, {"status": "error", "error": "Missing required field: 'goal'"})
            return

        plan, required_capabilities = self._build_plan(goal)
        if plan is None:
            await self.send_response(message, {"status": "error", "error": "Unknown goal"})
            return

        # 1. Mint scoped elevated token
        session_id = f"plan-{goal[:20]}"
        scoped_token = self.token_authority.create_token(
            session_id=session_id,
            capabilities=required_capabilities,
            lifespan=120,
        )

        summary = []

        # 2. Execute plan sequentially
        for step in plan:
            temp_id = f"temp-{uuid.uuid4()}"

            # Register temporary agent client queue
            await self.bus.register(temp_id, [])
            temp_queue = await self.bus.get_queue(temp_id)

            correlation_uuid = str(uuid.uuid4())
            request_msg = {
                "sender": temp_id,
                "receiver": step["agent_id"],
                "correlation_id": correlation_uuid,
                "token": scoped_token,
                "type": step["type"],
                "payload": step["payload"],
            }

            try:
                # Dispatch request
                await self.bus.send_message(step["agent_id"], request_msg)

                # Await response with a timeout of 10 seconds
                response = await asyncio.wait_for(temp_queue.get(), timeout=10.0)
                temp_queue.task_done()

                # Extract response payload
                res_payload = response.payload if hasattr(response, "payload") else response.get("payload")
                res_status = res_payload.get("status")

                # If status is not set, infer from presence of 'error'
                if res_status is None:
                    res_status = "failure" if "error" in res_payload else "success"

                if res_status != "success":
                    # Abort if step failed
                    await self.bus.unregister(temp_id)
                    await self.send_response(
                        message,
                        {
                            "status": "failure",
                            "error": f"Step execution failed on '{step['agent_id']}': {res_payload.get('error', 'unknown error')}",
                        },
                    )
                    return

                # Record successful step result
                summary.append({"step": step, "result": res_payload})

            except asyncio.TimeoutError:
                await self.bus.unregister(temp_id)
                await self.send_response(
                    message,
                    {
                        "status": "failure",
                        "error": f"Step execution timed out waiting for '{step['agent_id']}' response.",
                    },
                )
                return
            except Exception as e:
                await self.bus.unregister(temp_id)
                await self.send_response(
                    message,
                    {
                        "status": "failure",
                        "error": f"Step execution encountered unexpected exception: {e}",
                    },
                )
                return

            # Clean up ephemeral queue
            await self.bus.unregister(temp_id)

        # 3. Encrypt execution summary logs
        try:
            encrypted_report = self.data_vault.encrypt(json.dumps(summary))
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Vault encryption failed: {e}"})
            return

        # 4. Dispatch final report response
        await self.send_response(message, {"status": "success", "encrypted_report": encrypted_report})
