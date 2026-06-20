# 🚀 Developer Guide: Adding a New Agent

Adding a new cognitive agent to AeroVyu is simple. This guide walks you through the step-by-step process of creating, registering, instantiating, and verifying a new agent.

---

## 📅 Step 1: Create the Agent File
Create a new Python file inside the appropriate guild directory under `aerovyu/agents/` (e.g., `aerovyu/agents/specialist/calculator_agent.py`):

```python
import logging
from typing import Dict, List, Any, Union
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.specialist.calculator_agent")
```

---

## 🏷️ Step 2: Extend `BaseAgent` and Define Capabilities
Your agent must inherit from `BaseAgent`. Specify its unique `agent_id` and the capability it handles (e.g. `specialist.calculator`):

```python
class CalculatorAgent(BaseAgent):
    """CalculatorAgent performs basic operations in an isolated capability environment."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, wiki_index: Any = None):
        # Passes the unique capability list ['specialist.calculator'] to register on the bus
        super().__init__(agent_id, ["specialist.calculator"], bus, token_authority, wiki_index)
```

---

## ⚙️ Step 3: Implement the `process` Method
The `process` method handles incoming message envelopes. It validates payload inputs, processes calculations, and transmits the response envelope back using `send_response()`:

```python
    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        if not payload:
            await self.send_response(message, {"status": "error", "error": "Missing payload"})
            return

        action = payload.get("action")
        num1 = payload.get("num1", 0)
        num2 = payload.get("num2", 0)

        if action == "add":
            result = num1 + num2
            await self.send_response(message, {"status": "success", "result": result})
        else:
            await self.send_response(message, {"status": "error", "error": f"Unsupported action: {action}"})
```

---

## 🔌 Step 4: Add to `main.py`
To boot the agent with the AeroVyu Kernel:
1. Open `aerovyu/main.py`.
2. Import your agent at the top of the file or within the guild boot block:
   ```python
   from aerovyu.agents.specialist.calculator_agent import CalculatorAgent
   ```
3. Instantiate and launch the agent inside `run_demo` (or inside the Web UI Pipeline block if running a server):
   ```python
   agent_calc = CalculatorAgent("agent-calculator", bus, token_authority)
   p5_tasks.append(asyncio.create_task(agent_calc.run()))
   ```

---

## 🧪 Step 5: Write Tests
Create unit tests inside `tests/` matching the system patterns:

```python
import asyncio
import unittest
from aerovyu.agents.specialist.calculator_agent import CalculatorAgent
from aerovyu.core.bus import MessageBus
from aerovyu.core.schema import Message

class TestCalculatorAgent(unittest.TestCase):
    def test_calculator_add(self):
        async def run_test():
            bus = MessageBus()
            agent = CalculatorAgent("calc-agent", bus, None)
            
            msg = Message(
                sender="test", receiver="calc-agent", correlation_id="c1",
                token="dummy", type="specialist.calculator",
                payload={"action": "add", "num1": 10, "num2": 5}
            )
            
            agent.send_response = AsyncMock()
            await agent.process(msg)
            
            agent.send_response.assert_called_once()
            called_args = agent.send_response.call_args[0]
            self.assertEqual(called_args[1].get("result"), 15)
            
        asyncio.run(run_test())
```

---

## 🏁 Step 6: Verify
Run your new tests to ensure everything is operational:
```bash
python -m pytest tests/test_calculator.py
```
Then run the full regression test suite to verify no breakages:
```bash
python -m pytest tests/
```
