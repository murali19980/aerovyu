import asyncio
import json
import logging
import urllib.request
import urllib.error
from typing import Dict, Any

logger = logging.getLogger("aerovyu")


class OllamaWorker:
    """Centralized LLM request queue that serializes all local inference requests.

    Prevents VRAM contention and GPU out-of-memory errors in single-GPU local development.
    """

    def __init__(self, model_name: str = "llama3", base_url: str = "http://127.0.0.1:11434/api/chat"):
        """Initializes the OllamaWorker.

        Args:
            model_name: Default model to invoke.
            base_url: Absolute URL endpoint for the local Ollama chat API.
        """
        self._queue: asyncio.Queue = asyncio.Queue()
        self._model_name = model_name
        self._base_url = base_url
        self._offline = False

    async def enqueue(self, system_prompt: str, user_prompt: str, timeout: float = 30.0, model_override: str = None) -> Dict[str, Any]:
        """Enqueues an LLM request and returns a future to be resolved.

        Args:
            system_prompt: System context guiding the model behavior.
            user_prompt: User prompt content.
            timeout: Maximum seconds to await inference before raising a timeout.
            model_override: Optional model name to override self._model_name for this request.
        """
        future = asyncio.get_running_loop().create_future()
        await self._queue.put((system_prompt, user_prompt, future, model_override))

        # Await future with timeout
        return await asyncio.wait_for(future, timeout=timeout)

    def _send_http_request(self, system_prompt: str, user_prompt: str) -> str:
        """Synchronously executes the HTTP POST request to Ollama.

        Run inside asyncio.to_thread to avoid blocking.
        """
        # Hardcode loopback URL to avoid host mismatch
        self._base_url = "http://127.0.0.1:11434/api/chat"

        payload = {
            "model": self._model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "format": "json",
            "stream": False,
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self._base_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        import time
        start_time = time.monotonic()

        # Disable proxies explicitly via build_opener and ProxyHandler
        proxy_handler = urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(proxy_handler)

        # Use opener.open to fully bypass system proxies, with an explicit 30s timeout
        with opener.open(req, timeout=30.0) as response:
            res_str = response.read().decode("utf-8")

        duration = time.monotonic() - start_time
        if duration > 5.0:
            logger.warning(
                f"Ollama connection slow: took {duration:.2f}s (exceeded warning threshold of 5.0s)",
                extra={"component": "ollama"}
            )

        return res_str


    async def run(self) -> None:
        """Continuously pulls requests from the queue and executes them sequentially.

        Gracefully falls back to simulation mode if the local server is offline.
        Retries once (after 2 s) before activating mock fallback so slow model
        loading does not permanently trip the worker offline.
        """
        logger.info("OllamaWorker active and polling request queue...", extra={"component": "ollama"})

        while True:
            try:
                item = await self._queue.get()
                if len(item) == 4:
                    system_prompt, user_prompt, future, model_override = item
                else:
                    system_prompt, user_prompt, future = item
                    model_override = None
            except asyncio.CancelledError:
                break

            # If the worker is already marked offline, return mock fallback immediately in 0ms
            if self._offline:
                mock_payload = {
                    "content": f"[MOCK] Processed: {user_prompt[:50]}...",
                    "mock": True,
                    "error": "OllamaWorker is offline.",
                }
                future.set_result(mock_payload)
                self._queue.task_done()
                continue

            original_model = self._model_name
            if model_override:
                self._model_name = model_override

            try:
                # Attempt 1
                response_str = None
                last_error = None
                for attempt in range(2):  # 2 attempts total (original + 1 retry)
                    try:
                        response_str = await asyncio.to_thread(self._send_http_request, system_prompt, user_prompt)
                        break  # Success – exit retry loop
                    except urllib.error.HTTPError as he:
                        # If model_override was phi3:mini and it is not found, try falling back to phi4-mini:latest
                        if model_override == "phi3:mini" and (he.code == 404 or "not found" in str(he).lower()):
                            logger.warning("phi3:mini is unavailable. Falling back to phi4-mini:latest.", extra={"component": "ollama"})
                            self._model_name = "phi4-mini:latest"
                            try:
                                response_str = await asyncio.to_thread(self._send_http_request, system_prompt, user_prompt)
                                break
                            except Exception as inner_e:
                                last_error = inner_e
                                break
                        else:
                            last_error = he
                            if attempt == 0:
                                logger.warning(
                                    f"OllamaWorker attempt {attempt + 1} failed: {he}. Retrying in 2s...",
                                    extra={"component": "ollama"}
                                )
                                await asyncio.sleep(2.0)
                    except Exception as e:
                        last_error = e
                        if attempt == 0:
                            logger.warning(
                                f"OllamaWorker attempt {attempt + 1} failed: {e}. Retrying in 2s...",
                                extra={"component": "ollama"}
                            )
                            await asyncio.sleep(2.0)

                if response_str is None:
                    raise last_error or RuntimeError("OllamaWorker: all attempts failed")

                parsed_res = json.loads(response_str)

                # Extract and parse response content
                message_content = parsed_res["message"]["content"]
                try:
                    # Attempt loading parsed response if it's already a JSON string
                    json_data = json.loads(message_content)
                    future.set_result(json_data)
                except Exception:
                    future.set_result({"content": message_content})

                # Reset offline flag on success (Ollama recovered)
                self._offline = False

            except Exception as e:
                # Local server offline or error -> activate simulation mode
                logger.warning(
                    "Ollama unavailable – using mock fallback.",
                    extra={"component": "ollama"},
                )
                self._offline = True

                # Generate elegant simulated response for seamless execution
                mock_payload = {
                    "content": f"[MOCK] Processed: {user_prompt[:50]}...",
                    "mock": True,
                    "error": str(e),
                }
                future.set_result(mock_payload)
            finally:
                self._model_name = original_model
                self._queue.task_done()
