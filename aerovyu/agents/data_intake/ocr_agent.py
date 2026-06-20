import asyncio
import logging
from typing import Dict, List, Any, Union, Optional
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class OCRAgent(BaseAgent):
    """OCRAgent handles optical character recognition (OCR) with pytesseract and vision fallback loops."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the OCRAgent.

        Args:
            ollama_worker: Optional OllamaWorker reference for vision LLM fallback.
        """
        super().__init__(agent_id, ["data.ocr"], bus, token_authority, wiki_index)
        self.llm = ollama_worker

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes OCR requests, attempting native pytesseract or LLM vision, falling back to errors."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        image_path = payload.get("image_path")
        lang = payload.get("lang", "eng+tel+hin")
        mode = payload.get("mode", "standard")
        is_handwriting = (mode == "handwriting")

        if not image_path:
            await self.send_response(message, {"status": "error", "error": "Missing 'image_path' in payload"})
            return

        extracted_text = None

        # Tier 1: Try pytesseract
        try:
            import pytesseract
            from PIL import Image

            config = "--psm 6" if is_handwriting else ""

            # image_to_string execution inside to_thread to prevent event loop block
            extracted_text = await asyncio.to_thread(
                pytesseract.image_to_string,
                Image.open(image_path),
                lang=lang,
                config=config,
            )
        except Exception:
            pass  # Fallback to next tier

        # Tier 2: Try Ollama vision if worker is configured and online (or if Tesseract returned low confidence/empty for handwriting)
        tesseract_low_confidence = is_handwriting and (not extracted_text or len(extracted_text.strip()) < 5)
        if (not extracted_text or tesseract_low_confidence) and self.llm and not getattr(self.llm, "_offline", False):
            try:
                system_prompt = "Describe the text written in the provided image. Return ONLY the transcribed text."
                if is_handwriting:
                    system_prompt = "You are an expert at reading messy handwriting. Transcribe the handwriting in this image accurately. Return ONLY the transcribed text."
                
                user_prompt = f"Analyze image at path: '{image_path}'"

                res = await self.llm.enqueue(system_prompt, user_prompt)
                if res and "mock" not in res:
                    extracted_text = res.get("content", "").strip()
            except Exception:
                pass  # Fallback to error return

        # Tier 3: Explicit fallback error when no native components are found
        if not extracted_text:
            logger.error("OCR extraction failed: No OCR engine or Vision LLM available.", extra={"component": "ocr"})
            err_msg = "OCR not available. Install Tesseract or configure Ollama vision."
            if is_handwriting:
                err_msg = "Handwriting OCR not available. Install Tesseract with handwriting-compatible models or configure a handwriting vision model in Ollama (e.g. Granite Vision)."
            await self.send_response(
                message,
                {
                    "status": "error",
                    "error": err_msg,
                },
            )
            return

        await self.send_response(
            message,
            {
                "status": "success",
                "extracted_text": extracted_text,
            },
        )
