import asyncio
import logging
from typing import Dict, List, Any, Union, Optional
from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class VoiceAgent(BaseAgent):
    """VoiceAgent provides localized Speech-To-Text (STT) and Text-To-Speech (TTS) transformations."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the VoiceAgent."""
        super().__init__(agent_id, ["data.voice"], bus, token_authority, wiki_index)
        self.llm = ollama_worker

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Invokes STT or TTS processing loops with explicit offline capability fallbacks."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        action = payload.get("action")

        if action not in ["stt", "tts"]:
            await self.send_response(
                message,
                {"status": "error", "error": f"Invalid or missing voice 'action': '{action}'"},
            )
            return

        # ================= STT Branch =================
        if action == "stt":
            audio_path = payload.get("audio_path")
            if not audio_path:
                await self.send_response(message, {"status": "error", "error": "Missing 'audio_path' for STT"})
                return

            transcribed = None

            # Tier 1: Try openai-whisper
            try:
                import whisper

                # Run whisper in thread to avoid blocking
                def _transcribe():
                    model = whisper.load_model("tiny")
                    return model.transcribe(audio_path)["text"]

                transcribed = await asyncio.to_thread(_transcribe)
            except Exception:
                pass

            # Tier 2: Try Ollama audio if online
            if not transcribed and self.llm and not getattr(self.llm, "_offline", False):
                try:
                    res = await self.llm.enqueue(
                        "Transcribe the audio prompt description.",
                        f"Speech file path: {audio_path}",
                    )
                    if res and "mock" not in res:
                        transcribed = res.get("content", "").strip()
                except Exception:
                    pass

            # Tier 3: Return explicit fallback error
            if not transcribed:
                logger.error("STT transcribing failed: No speech engine available.", extra={"component": "voice"})
                await self.send_response(
                    message,
                    {
                        "status": "error",
                        "error": "STT not available. Install whisper or configure Ollama audio.",
                    },
                )
                return

            await self.send_response(message, {"status": "success", "text": transcribed})

        # ================= TTS Branch =================
        elif action == "tts":
            text = payload.get("text")
            output_path = payload.get("output_path", "downloads/tts_output.mp3")

            if not text:
                await self.send_response(message, {"status": "error", "error": "Missing 'text' content for TTS"})
                return

            audio_created = False

            # Tier 1: Try pyttsx3 offline TTS engine
            try:
                import pyttsx3

                def _speak():
                    engine = pyttsx3.init()
                    engine.save_to_file(text, output_path)
                    engine.runAndWait()

                await asyncio.to_thread(_speak)
                audio_created = True
            except Exception:
                pass

            # Tier 2: Return explicit fallback error
            if not audio_created:
                logger.error("TTS generation failed: No speech engine available.", extra={"component": "voice"})
                await self.send_response(
                    message,
                    {
                        "status": "error",
                        "error": "TTS not available. Install pyttsx3 or alternative.",
                    },
                )
                return

            await self.send_response(message, {"status": "success", "audio_path": output_path})
