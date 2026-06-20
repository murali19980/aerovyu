import logging
import re
from typing import Dict, List, Any, Union, Optional, Tuple

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")

# Comprehensive hardcoded dictionary fallback for offline scenarios (Telugu -> English)
TELUGU_DICT = {
    # Greetings & Phrases
    "నమస్కారం": "hello",
    "నమస్కారము": "hello",
    "ధన్యవాదాలు": "thanks",
    "కృతజ్ఞతలు": "thanks",
    "శుభోదయం": "morning",
    "సరే": "okay",
    "తప్పకుండా": "sure",
    "క్షమించండి": "sorry",
    "స్వాగతం": "welcome",
    "శుభాకాంక్షలు": "congratulations",
    "మంచిది": "good",
    
    # Conversational & Daily
    "నాకు": "I",
    "కావాలి": "need",
    "వార్తలు": "news",
    "సమాచారం": "information",
    "ప్రశ్న": "question",
    "సమాధానం": "answer",
    "ఉంది": "exists",
    "లేదు": "not",
    "అవును": "yes",
    "కాదు": "no",
    "మరియు": "and",
    "లేదా": "or",
    "కానీ": "but",
    "చాలా": "very",
    "కొద్దిగా": "little",
    "ఎక్కడ": "where",
    "ఎప్పుడు": "when",
    "ఎలా": "how",
    "ఎవరు": "who",
    "ఏమిటి": "what",
    "ఎందుకు": "why",
    "చేయండి": "do",
    "వద్దు": "no",
    "చూడండి": "look",
    "వినండి": "listen",
    "చెప్పండి": "tell",
    "వెళ్ళండి": "go",
    "రండి": "come",
    "కూర్చోండి": "sit",
    "నిలబడండి": "stand",
    "తినండి": "eat",
    "తాగండి": "drink",
    "నిద్రపోండి": "sleep",
    "మాట్లాడండి": "speak",
    "రాయండి": "write",
    "చదవండి": "read",
    
    # Family & Relations
    "అమ్మ": "mother",
    "నాన్న": "father",
    "అన్నయ్య": "brother",
    "తమ్ముడు": "brother",
    "అక్క": "sister",
    "చెల్లి": "sister",
    "స్నేహితుడు": "friend",
    "గురువు": "teacher",
    "పిల్లలు": "children",
    "కుటుంబం": "family",
    
    # Tech & Operations
    "కంప్యూటర్": "computer",
    "జాలం": "internet",
    "వెబ్సైట్": "website",
    "ఈమెయిల్": "email",
    "ఫోన్": "phone",
    "సంచిక": "issue",
    "దస్త్రం": "file",
    "అప్లికేషన్": "application",
    "వ్యవస్థ": "system",
    "నెట్వర్క్": "network",
    "భద్రత": "security",
    "గుప్తీకరణ": "encryption",
    "కీలకం": "key",
    "విశ్లేషణ": "analysis",
    "డేటా": "data",
    "విధానం": "policy",
    "నియంత్రణ": "control",
    "పరీక్ష": "test",
    "ఇది": "this",
    "ఒక": "a",
    "విజయవంతం": "success",
    "వైఫల్యం": "failure",
    "అనుమతి": "permission",
    "ధృవీకరణ": "verification",
    "ప్రవేశం": "access",
    "అंतర్జాలం": "internet",
    
    # Common Nouns & Places
    "రోజు": "day",
    "రాత్రి": "night",
    "సమయం": "time",
    "వారం": "week",
    "నెల": "month",
    "సంవత్సరం": "year",
    "గంట": "hour",
    "నిమిషం": "minute",
    "ఇల్లు": "home",
    "ఆఫీసు": "office",
    "బడి": "school",
    "పట్టణం": "town",
    "నగరం": "city",
    "దేశం": "country",
    "ప్రపంచం": "world",
    "నీరు": "water",
    "అన్నం": "food",
    "పుస్తకం": "book",
    "కార్యాలయం": "office",
    "సహాయం": "help",
    "పని": "work",
    "వ్యాపారం": "business",
    "ప్రయాణం": "travel",

    # Moods & Plans
    "సంతోషం": "happiness",
    "బాధ": "sadness",
    "కోపం": "anger",
    "భయం": "fear",
    "ఆశ్చర్యం": "surprise",
    "వివరణ": "explanation",
    "లక్ష్యం": "goal",
    "ప్రణాళిక": "plan",
}

# English value to Telugu key reverse mapping (value lowercased -> key)
ENG_TELUGU_DICT = {v.lower(): k for k, v in TELUGU_DICT.items()}


def tokenize_words(text: str) -> List[str]:
    """Helper to tokenize strings into words safely, supporting Indic scripts without fragmentation."""
    # Split by whitespace, then strip standard punctuation from start/end of each word
    raw_words = text.split()
    words = []
    for w in raw_words:
        clean = w.strip(".,!?;:()[]{}'\"")
        if clean:
            words.append(clean.lower())
    return words


def compute_jaccard(str1: str, str2: str) -> float:
    """Computes standard word-level Jaccard similarity between two strings."""
    words1 = set(tokenize_words(str1))
    words2 = set(tokenize_words(str2))

    if not words1 and not words2:
        return 1.0

    intersection = words1.intersection(words2)
    union = words1.union(words2)
    return len(intersection) / len(union)


class TranslatorAgent(BaseAgent):
    """TranslatorAgent parses script domains, translates foreign blocks via LLM/offline dicts, and logs confidence."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initializes the TranslatorAgent."""
        super().__init__(agent_id, ["data.translate"], bus, token_authority, wiki_index)
        self.llm = ollama_worker

    def _auto_detect_telugu(self, text: str) -> float:
        """Heuristically evaluates the ratio of Telugu characters in a string.

        Telugu Unicode range is 0C00-0C7F.
        """
        if not text:
            return 0.0

        telugu_chars = sum(1 for c in text if "\u0c00" <= c <= "\u0c7f")
        return telugu_chars / len(text)

    def _dictionary_fallback_translate(self, text: str) -> str:
        """Translates text using word-by-word lookups in the built-in dictionary."""
        words = text.split()
        translated_words = []
        for w in words:
            # Strip punctuation for matching
            clean_w = re.sub(r"[^\w\u0c00-\u0c7f]", "", w)
            punct = w.replace(clean_w, "")

            if clean_w in TELUGU_DICT:
                translated_words.append(TELUGU_DICT[clean_w] + punct)
            else:
                translated_words.append(w)

        return " ".join(translated_words)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Executes full mixed-language segment translation and verification workflows."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        text = payload.get("text", "")
        target_lang = payload.get("target_lang", "en")

        if not text:
            await self.send_response(message, {"status": "error", "error": "Missing 'text' in payload"})
            return

        # 1. Automatic target language bypass check
        is_telugu = self._auto_detect_telugu(text) > 0.05
        if target_lang == "en" and not is_telugu:
            # >95% English match -> bypass
            await self.send_response(message, {"status": "success", "translated": False, "translated_text": text})
            return

        # 2. Run LLM translation via OllamaWorker if online
        use_fallback = True
        translated_text = ""
        confidence = 0.3
        needs_human_review = False

        if self.llm and not getattr(self.llm, "_offline", False):
            try:
                system_prompt = (
                    f"Translate only the non-English parts of this text to {target_lang}. "
                    f"Keep English parts unchanged. Return ONLY the translated text."
                )
                user_prompt = text

                # Call LLM translation
                res = await self.llm.enqueue(system_prompt, user_prompt, timeout=15.0)

                if res and "mock" not in res:
                    translated_text = res.get("content", "").strip()

                    # Perform back-translation to measure Jaccard similarity confidence
                    back_system = f"Translate the following text back to the original source script. Return ONLY the translated text."
                    back_res = await self.llm.enqueue(back_system, translated_text, timeout=15.0)

                    if back_res and "mock" not in back_res:
                        back_translated = back_res.get("content", "").strip()
                        confidence = compute_jaccard(text, back_translated)
                        use_fallback = False
            except Exception as e:
                logger.warning(f"Ollama translation timed out or failed: {e}. Falling back to offline dictionary.")

        # 3. Apply Offline Telugu Phrase Engine Fallback
        if use_fallback:
            from aerovyu.agents.data_intake.telugu_phrase_engine import TeluguPhraseEngine
            translated_text = TeluguPhraseEngine.translate(text)
            
            # Back-translate and compute Jaccard confidence
            back_translated = TeluguPhraseEngine.translate(translated_text)
            confidence = compute_jaccard(text, back_translated)

        # 4. Human review trigger logs
        if confidence < 0.7:
            needs_human_review = True
            logger.warning(f"Translation confidence below threshold ({confidence:.2f}). Flagged for review.")
        else:
            needs_human_review = False

        await self.send_response(
            message,
            {
                "status": "success",
                "translated": True,
                "translated_text": translated_text,
                "confidence": round(confidence, 2),
                "needs_human_review": needs_human_review,
            },
        )
