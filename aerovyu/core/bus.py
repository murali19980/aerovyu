import asyncio
from typing import Dict, List, Union, Any, Optional
from aerovyu.core.schema import Message
from aerovyu.core.exceptions import BusRoutingError, AgentNotFound


class MessageBus:
    def __init__(self, queue_size: int = 100):
        """Initializes the async MessageBus with thread/coroutine-safe locks."""
        self._queues: Dict[str, asyncio.Queue] = {}
        self._capabilities: Dict[str, List[str]] = {}
        self._lock = asyncio.Lock()
        self._queue_size = queue_size

    async def register(self, agent_id: str, capabilities: List[str]) -> None:
        """Registers an agent and establishes an ephemeral message queue for it.

        Uses Lock to prevent race conditions during concurrent registration.
        """
        async with self._lock:
            if agent_id in self._queues:
                # Agent is already registered, just update capabilities
                self._capabilities[agent_id] = list(capabilities)
                return

            self._queues[agent_id] = asyncio.Queue(maxsize=self._queue_size)
            self._capabilities[agent_id] = list(capabilities)

    async def unregister(self, agent_id: str) -> None:
        """Removes an agent and tears down its queue and capabilities."""
        async with self._lock:
            if agent_id in self._queues:
                del self._queues[agent_id]
            if agent_id in self._capabilities:
                del self._capabilities[agent_id]

    async def discover(self, capability: str, exclude_agent_id: Optional[str] = None) -> List[str]:
        """Discovers all agent IDs that possess the given capability, with optional self-exclusion."""
        # Standard dictionary traversal, doesn't need write lock
        agents = []
        for agent_id, caps in self._capabilities.items():
            if capability in caps:
                if exclude_agent_id is None or agent_id != exclude_agent_id:
                    agents.append(agent_id)
        return agents

    async def send_message(self, receiver_id: str, message: Union[Message, Dict[str, Any]]) -> None:
        """Validates and routes a message to a registered receiver's queue.

        Args:
            receiver_id: The destination agent's identifier.
            message: Either a Message dataclass instance or raw dict envelope.

        Raises:
            BusRoutingError: If receiver is not registered or queue is full.
            ValueError: If message fails validation.
        """
        # Convert dictionary to Message object if necessary
        if isinstance(message, dict):
            try:
                msg_obj = Message.from_dict(message)
            except Exception as e:
                raise ValueError(f"Message parsing failed: {e}")
        elif isinstance(message, Message):
            msg_obj = message
        else:
            raise TypeError("Message must be a Message instance or a dictionary.")

        # Strict validation
        msg_obj.validate()

        # Target validation
        if msg_obj.receiver != receiver_id:
            raise BusRoutingError(
                f"Routing conflict: destination receiver '{receiver_id}' does not match message receiver '{msg_obj.receiver}'"
            )

        # Queue lookup
        queue = self._queues.get(receiver_id)
        if queue is None:
            raise AgentNotFound(f"Routing failed: receiver agent '{receiver_id}' is not registered on the bus.")

        # Put message in receiver's queue
        try:
            # Non-blocking check for queue capacity
            if queue.full():
                raise BusRoutingError(f"Routing failed: queue for agent '{receiver_id}' is full.")
            queue.put_nowait(msg_obj)
        except asyncio.QueueFull:
            raise BusRoutingError(f"Routing failed: queue for agent '{receiver_id}' is full.")
        except Exception as e:
            raise BusRoutingError(f"Routing error: {e}")

    async def get_queue(self, agent_id: str) -> asyncio.Queue:
        """Retrieves the ephemeral message queue for a registered agent."""
        queue = self._queues.get(agent_id)
        if queue is None:
            raise AgentNotFound(f"Queue not found: agent '{agent_id}' is not registered.")
        return queue

    def subscribe(self, topic: str, callback: Any) -> None:
        """Subscribes a callback to a topic."""
        if not hasattr(self, "_subscribers"):
            self._subscribers: Dict[str, List[Any]] = {}
        if topic not in self._subscribers:
            self._subscribers[topic] = []
        self._subscribers[topic].append(callback)

    async def publish(self, topic: str, payload: Any) -> None:
        """Publishes a payload to a topic, notifying all subscribers."""
        if not hasattr(self, "_subscribers"):
            return
        subscribers = self._subscribers.get(topic, [])
        for cb in subscribers:
            try:
                if asyncio.iscoroutinefunction(cb):
                    await cb(payload)
                else:
                    cb(payload)
            except Exception:
                pass

