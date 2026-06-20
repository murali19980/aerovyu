from typing import Dict, List, Any, Union
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message


class ContextAggregatorAgent(BaseAgent):
    """ContextAggregatorAgent filters sub-task outputs and aggregates execution context results."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, wiki_index: Any = None):
        """Initializes the ContextAggregatorAgent."""
        super().__init__(agent_id, ["orchestrator.aggregate"], bus, token_authority, wiki_index)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Filters timeout failures and stitches final response strings."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        results = payload.get("results", [])

        valid_segments = []
        discrepancy_obj = None

        for res in results:
            if not isinstance(res, dict):
                continue

            status = res.get("status", "")
            error_msg = res.get("error", "")

            # Filter out execution noise (any result with error containing 'timeout')
            if status == "error" and "timeout" in str(error_msg).lower():
                continue

            # Outcome discrepancy detection (Fix 4)
            expected = res.get("expected_outcome")
            if expected:
                actual = res.get("actual_outcome")
                actual_type = actual.get("type") if (isinstance(actual, dict) and "type" in actual) else res.get("type")
                if status == "error" or actual_type != expected.get("type"):
                    discrepancy_obj = {
                        "expected": expected,
                        "actual_status": status,
                        "mismatch": True
                    }

            # Extract content value or standard keys from payload or base dictionary
            val = res.get("echo") or res.get("content") or res.get("payload") or res.get("data")
            if val is not None:
                valid_segments.append(str(val))
            else:
                # If no specific key matches, stringify the dictionary values
                values = [str(v) for k, v in res.items() if k not in ["status", "error", "expected_outcome", "actual_outcome"]]
                if values:
                    valid_segments.extend(values)

        combined_text = " | ".join(valid_segments)

        response_payload = {"status": "success", "aggregated_result": combined_text}
        if discrepancy_obj:
            response_payload["discrepancy"] = discrepancy_obj

        # Close the learning feedback loop: SkillsAgent -> Task -> ContextAggregator -> SkillsAgent
        task_id = payload.get("task_id") or (message.get("correlation_id") if isinstance(message, dict) else message.correlation_id) or "unknown"
        skills_used = payload.get("skills_used") or payload.get("skills") or []
        confidence_score = payload.get("confidence_score") or 0.85
        is_discrepant = discrepancy_obj is not None

        import hashlib
        import re
        intent_text = payload.get("intent_text") or combined_text or ""
        words = sorted(list(set(re.findall(r"\w+", intent_text.lower()))))
        normalized = " ".join(words)
        intent_hash = payload.get("intent_hash") or hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        score = confidence_score
        if is_discrepant:
            score = max(0.0, confidence_score - 0.4)

        token = self.token_authority.create_token(self.agent_id, ["orchestrator.skills"], lifespan=60)
        feedback_msg = {
            "sender": self.agent_id,
            "receiver": "agent-skills",
            "correlation_id": task_id,
            "token": token,
            "type": "orchestrator.skills",
            "payload": {
                "action": "feedback",
                "task_id": task_id,
                "skills_used": skills_used,
                "confidence_score": confidence_score,
                "discrepancy": is_discrepant,
                "intent_hash": intent_hash,
                "score": score
            }
        }
        try:
            await self.bus.send_message("agent-skills", feedback_msg)
        except Exception:
            pass

        await self.send_response(message, response_payload)
