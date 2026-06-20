from typing import Dict, List, Any, Union, Optional
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message


class KernelAuditorAgent(BaseAgent):
    """KernelAuditorAgent aggregates message latency metrics and system operational reports."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the KernelAuditorAgent."""
        super().__init__(agent_id, ["orchestrator.audit"], bus, token_authority, wiki_index)
        self.metrics: Dict[str, List[Dict[str, Any]]] = {}

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes audit records and compiles aggregated summaries."""
        msg_type = message.get("type") if isinstance(message, dict) else message.type
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        if msg_type == "audit.record":
            agent_target = payload.get("agent_id")
            response_time = payload.get("response_time")
            status = payload.get("status")

            if not all([agent_target, response_time is not None, status]):
                await self.send_response(
                    message,
                    {"status": "error", "error": "Missing 'agent_id', 'response_time', or 'status'"},
                )
                return

            self.metrics.setdefault(agent_target, []).append(
                {
                    "response_time": float(response_time),
                    "status": status,
                }
            )
            await self.send_response(message, {"status": "success"})

        elif msg_type == "audit.report":
            summary = {}
            for agent, records in self.metrics.items():
                if not records:
                    continue

                total_count = len(records)
                success_count = sum(1 for r in records if r["status"] == "success")
                success_rate = success_count / total_count if total_count > 0 else 0.0

                total_time = sum(r["response_time"] for r in records)
                avg_time = total_time / total_count if total_count > 0 else 0.0

                summary[agent] = {
                    "total_messages": total_count,
                    "success_rate": success_rate,
                    "avg_response_time": avg_time,
                }

            await self.send_response(message, {"status": "success", "report": summary})
        else:
            await self.send_response(
                message,
                {"status": "error", "error": f"Unsupported message type: {msg_type}"},
            )
