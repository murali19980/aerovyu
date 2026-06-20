import os
from typing import Dict, Any, Optional
from aerovyu.core.ollama_worker import OllamaWorker


class ModelRouter:
    """Routes prompts to appropriate local model based on capability map and task type."""

    def __init__(self, ollama_worker: OllamaWorker, model_map: Optional[Dict[str, str]] = None):
        """Initializes the ModelRouter.

        Args:
            ollama_worker: Centralized request queue instance.
            model_map: Dict mapping task types to model strings.
        """
        self.worker = ollama_worker
        self.model_map = model_map or {
            "code": "qwen2.5-coder:3b",
            "chat": "llama3.2:3b",
            "translate": "llama3.2:3b",
            "default": "llama3.2:3b",
        }

    async def route(
        self,
        system_prompt: str,
        user_prompt: str,
        task_type: str = "default",
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        """Selects the designated model, locks worker queue, and performs the inference request.

        Enforces system-wide model overrides via environmental variables if present.

        Args:
            system_prompt: Guiding context.
            user_prompt: User content.
            task_type: Task type classification (e.g. 'code', 'chat').
            timeout: Max timeout for inference completion.
        """
        # Select target model
        selected_model = self.model_map.get(task_type, self.model_map["default"])

        # Environment variable override check
        env_override = os.environ.get("AEROVYU_MODEL")
        if env_override:
            selected_model = env_override

        # Temporarily route using selected model
        original_model = self.worker._model_name
        self.worker._model_name = selected_model

        try:
            result = await self.worker.enqueue(system_prompt, user_prompt, timeout)
            return result
        finally:
            self.worker._model_name = original_model
class_docstring = __doc__
