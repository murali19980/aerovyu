import asyncio
import time
import uuid
from typing import Dict, List, Any, Union, Optional
from aerovyu.agents.base import BaseAgent
from aerovyu.core.wiki_helper import append_wiki_entry
from aerovyu.core.schema import Message


class BenchmarkAgent(BaseAgent):
    """BenchmarkAgent evaluates operational performance and latency statistics across guild agents."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the BenchmarkAgent."""
        super().__init__(agent_id, ["orchestrator.benchmark"], bus, token_authority, wiki_index)
        # Predefined validation test prompts per agent
        self.prompts: Dict[str, List[Dict[str, Any]]] = {
            "agent-demo": [{"type": "demo.test", "payload": {"echo": "benchmark_test"}}]
        }

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Invokes benchmark cycles on active agents using dynamic client queues."""
        msg_type = message.get("type") if isinstance(message, dict) else message.type

        if msg_type == "benchmark.run":
            scores = {}

            for agent_id, test_prompts in self.prompts.items():
                successful = 0
                total = len(test_prompts)

                for prompt in test_prompts:
                    temp_id = f"temp-bench-{uuid.uuid4()}"
                    await self.bus.register(temp_id, [])
                    temp_queue = await self.bus.get_queue(temp_id)

                    prompt_type = prompt["type"]
                    scoped_token = self.token_authority.create_token(
                        session_id=temp_id,
                        capabilities=[prompt_type],
                        lifespan=60,
                    )

                    request_msg = {
                        "sender": temp_id,
                        "receiver": agent_id,
                        "correlation_id": f"bench-{str(uuid.uuid4())[:8]}",
                        "token": scoped_token,
                        "type": prompt_type,
                        "payload": prompt["payload"],
                    }

                    try:
                        await self.bus.send_message(agent_id, request_msg)
                        # Await response with a timeout of 5.0 seconds
                        response = await asyncio.wait_for(temp_queue.get(), timeout=5.0)
                        temp_queue.task_done()

                        res_payload = response.payload if hasattr(response, "payload") else response.get("payload")
                        if "error" not in res_payload:
                            successful += 1

                    except Exception:
                        pass  # Record failure on exceptions or timeouts

                    # Clean up dynamic queue
                    await self.bus.unregister(temp_id)

                # Compute final accuracy
                accuracy = successful / total if total > 0 else 0.0
                scores[agent_id] = accuracy

                # Log outcomes inside localized knowledge wiki
                append_wiki_entry(
                    agent_id=self.agent_id,
                    entry={
                        "correlation_id": f"bench-{int(time.time())}",
                        "error_type": "BenchmarkReport",
                        "context": f"Evaluated target agent: '{agent_id}'",
                        "resolution": f"Accuracy: {accuracy:.2f} (success={successful}/{total})",
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "validation": "System benchmark complete",
                    },
                )

            await self.send_response(message, {"status": "success", "scores": scores})
        else:
            await self.send_response(
                message,
                {"status": "error", "error": f"Unsupported message type: {msg_type}"},
            )
