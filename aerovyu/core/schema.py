from dataclasses import dataclass, field
from typing import Dict, Any
from aerovyu.core.exceptions import UnauthorizedMessage


@dataclass
class Message:
    sender: str
    receiver: str
    correlation_id: str
    token: str
    type: str
    payload: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        """Validates that all message fields have correct types and are non-empty where required.

        Raises:
            ValueError: If validation fails.
        """
        # Validate existence and types
        if not isinstance(self.sender, str) or not self.sender.strip():
            raise ValueError("Field 'sender' must be a non-empty string.")
        if not isinstance(self.receiver, str) or not self.receiver.strip():
            raise ValueError("Field 'receiver' must be a non-empty string.")
        if not isinstance(self.correlation_id, str) or not self.correlation_id.strip():
            raise ValueError("Field 'correlation_id' must be a non-empty string.")
        if not isinstance(self.token, str):
            raise ValueError("Field 'token' must be a string.")
        if not isinstance(self.type, str) or not self.type.strip():
            raise ValueError("Field 'type' must be a non-empty string.")
        if not isinstance(self.payload, dict):
            raise ValueError("Field 'payload' must be a dictionary.")

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the message into a dictionary."""
        return {
            "sender": self.sender,
            "receiver": self.receiver,
            "correlation_id": self.correlation_id,
            "token": self.token,
            "type": self.type,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Message":
        """Deserializes a dictionary into a Message instance."""
        try:
            return cls(
                sender=data["sender"],
                receiver=data["receiver"],
                correlation_id=data["correlation_id"],
                token=data["token"],
                type=data["type"],
                payload=data["payload"],
            )
        except KeyError as e:
            raise ValueError(f"Missing required message field: {str(e)}")
