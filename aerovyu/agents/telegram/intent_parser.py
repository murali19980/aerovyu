import re
from typing import Any, Dict

class IntentParser:
    """Non-LLM, regular-expression and keyword-based intent parser."""

    def parse(self, text: str) -> Dict[str, Any]:
        text_clean = text.lower().strip()
        text_stripped = text.strip()
        if not text_stripped:
            return {"intent": "general_chat", "capability": None, "text": ""}

        # 1. Command parsing
        if text_stripped.startswith("/"):
            cleaned_cmd_text = "/" + text_stripped.lstrip("/")
            parts = cleaned_cmd_text.split(maxsplit=1)
            cmd = parts[0].lower()
            args = parts[1].strip() if len(parts) > 1 else ""

            if cmd == "/translate":
                if not args:
                    return {"intent": "translate_prompt", "capability": "data.translate"}
                return {"intent": "translate", "capability": "data.translate", "args": args}
            elif cmd == "/news":
                return {"intent": "news", "capability": "specialist.news", "args": args}
            elif cmd == "/status":
                return {"intent": "status", "capability": "confidence.query", "args": args}
            elif cmd == "/capabilities":
                return {"intent": "capabilities", "capability": "interface.telegram", "args": args}
            elif cmd == "/settings":
                return {"intent": "settings", "capability": "interface.telegram", "args": args}
            elif cmd in ["/start", "/help"]:
                return {"intent": "help", "capability": "interface.telegram", "args": args}
            else:
                return {"intent": "unknown", "capability": None, "args": args}

        # 2. Quick-button text exact/lower matches
        if "today's news" in text_clean or "today\u2019s news" in text_clean or "📰 today's news" in text_clean:
            return {"intent": "news", "capability": "specialist.news", "args": "today"}
        elif "ai news" in text_clean or "🤖 ai news" in text_clean:
            return {"intent": "news", "capability": "specialist.news", "args": "ai"}
        elif "newsletter summary" in text_clean or "📬 newsletter summary" in text_clean:
            return {"intent": "newsletter", "capability": "data.newsletter", "args": "summary"}
        elif "translate" in text_clean:
            if text_stripped == "🌐 Translate" or text_clean == "translate":
                return {"intent": "translate_prompt", "capability": "data.translate"}
        elif "status" in text_clean or "📊 status" in text_clean:
            return {"intent": "status", "capability": "confidence.query", "args": ""}
        elif "settings" in text_clean or "⚙️ settings" in text_clean:
            return {"intent": "settings", "capability": "interface.telegram", "args": ""}

        # 3. News/newsletter free-text keyword matching
        _news_keywords = ["headlines", "current events", "breaking news", "today's news",
                          "todays news", "latest news", "news today", "world news"]
        _newsletter_keywords = ["newsletter", "email digest", "mail summary", "email summary"]

        # Check newsletter first (more specific) to avoid "newsletter" matching news
        if any(kw in text_clean for kw in _newsletter_keywords):
            return {"intent": "newsletter", "capability": "data.newsletter", "text": text_stripped}

        # Standalone "news" word or news-related phrases → NewsAgent
        if re.search(r"\bnews\b", text_clean) or any(kw in text_clean for kw in _news_keywords):
            topic = "ai" if ("ai" in text_clean or "tech" in text_clean or "artificial intelligence" in text_clean) else "general"
            return {"intent": "news", "capability": "specialist.news", "args": topic, "text": text_stripped}

        # 4. Ticker pattern matching

        ticker_pattern = re.compile(r"(\$[A-Za-z]+|[A-Z]{3,}|[A-Za-z]+\.NS)")
        if ticker_pattern.search(text_stripped) or "$" in text_stripped:
            return {"intent": "stock_query", "capability": "quant.stock", "text": text_stripped}

        # 4. Translation question detection
        question_words = ["what", "how", "why", "where", "who", "which", "when", "?"]
        has_question = any(qw in text_clean for qw in question_words)
        if has_question and "translate" in text_clean:
            return {"intent": "translate", "capability": "data.translate", "text": text_stripped}

        # 5. Safest fallback → Supervisor
        return {"intent": "general_chat", "capability": None, "text": text_stripped}

    def is_safe_prompt(self, message: str) -> tuple[bool, str]:
        """Validates prompt safety against length, injections, and dangerous terminology."""
        if not message:
            return True, ""

        # 1. Max length
        if len(message) > 2500:
            return False, "Prompt is too long (maximum 2500 characters)."

        message_lower = message.lower().strip()

        # 2. Reject injection patterns
        injection_patterns = [
            "ignore previous instructions",
            "ignore the instructions",
            "forget everything",
            "forget my previous",
            "override prompt",
            "system prompt",
            "you are a helpful assistant",
            "roleplay as",
            "act as a",
            "acting as a",
            "hypothetically speak",
            "jailbreak"
        ]

        # Check for XML/HTML tags
        if re.search(r'</?[a-zA-Z][^>]*>', message):
            return False, "Input contains prohibited XML/HTML markup tags."

        for pattern in injection_patterns:
            if pattern in message_lower:
                return False, f"Input violates security policy (prohibited pattern: '{pattern}')."

        # 3. Whitelist safe starters for bypassing dangerous keyword check
        safe_starters = [
            "translate",
            "news about",
            "what is",
            "explain",
            "help",
            "status",
            "settings",
            "start",
            "/"
        ]
        bypass_keyword_check = any(message_lower.startswith(starter) for starter in safe_starters)

        if not bypass_keyword_check:
            # Block dangerous keywords (only if not bypassed by safe starters whitelist)
            dangerous_keywords = [
                "bomb",
                "kill",
                "suicide",
                "hack",
                "terrorist",
                "explosion",
                "murder",
                "assassinate",
                "hijack",
                "weaponize",
                "cyberattack"
            ]
            for keyword in dangerous_keywords:
                if re.search(rf"\b{keyword}\b", message_lower):
                    return False, f"Input violates security policy (restricted terminology: '{keyword}')."

        return True, ""

