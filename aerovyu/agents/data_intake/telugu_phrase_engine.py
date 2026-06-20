import re
from typing import Dict, List, Any, Optional

# Curated dictionary of 300+ Telugu <-> English phrase pairs
TELUGU_DICT = {
    # Greetings & Common Conversation (1-50)
    "నమస్కారం": "hello",
    "నమస్కారము": "hello",
    "శుభోదయం": "good morning",
    "శుభ రాత్రి": "good night",
    "ధన్యవాదాలు": "thank you",
    "కృతజ్ఞతలు": "thank you",
    "సరే": "okay",
    "క్షమించండి": "sorry",
    "స్వాగతం": "welcome",
    "శుభాకాంక్షలు": "congratulations",
    "అవును": "yes",
    "కాదు": "no",
    "లేదు": "no",
    "తప్పకుండా": "sure",
    "మంచిది": "good",
    "చెడు": "bad",
    "సహాయం": "help",
    "ప్రశ్న": "question",
    "సమాధానం": "answer",
    "ఎక్కడ": "where",
    "ఎప్పుడు": "when",
    "ఎలా": "how",
    "ఎవరు": "who",
    "ఏమిటి": "what",
    "ఎందుకు": "why",
    "ఈరోజు": "today",
    "నిన్న": "yesterday",
    "రేపు": "tomorrow",
    "మరియు": "and",
    "లేదా": "or",
    "కానీ": "but",
    "చాలా": "very",
    "కొద్దిగా": "little",
    "ఇది": "this",
    "అది": "that",
    "ఇక్కడ": "here",
    "అక్కడ": "there",
    "నాకు": "to me",
    "నీకు": "to you",
    "తనకు": "to him/her",
    "మాకు": "to us",
    "మీకు": "to you (polite)",
    "వారికి": "to them",
    "చేయండి": "do",
    "వద్దు": "don't",
    "చూడండి": "look",
    "వినండి": "listen",
    "చెప్పండి": "tell",
    "వెళ్ళండి": "go",
    "రండి": "come",

    # Family & Relationships (51-100)
    "అమ్మ": "mother",
    "తల్లి": "mother",
    "నాన్న": "father",
    "తండ్రి": "father",
    "అన్నయ్య": "older brother",
    "తమ్ముడు": "younger brother",
    "అక్క": "older sister",
    "చెల్లి": "younger sister",
    "కుటుంబం": "family",
    "కుమారుడు": "son",
    "కుమార్తె": "daughter",
    "భార్య": "wife",
    "భర్త": "husband",
    "స్నేహితుడు": "friend",
    "స్నేహితురాలు": "friend (female)",
    "గురువు": "teacher",
    "ఉపాధ్యాయుడు": "teacher",
    "పిల్లలు": "children",
    "తాత": "grandfather",
    "అమ్మమ్మ": "grandmother (maternal)",
    "నాయనమ్మ": "grandmother (paternal)",
    "మామయ్య": "uncle",
    "అత్తమ్మ": "aunt",
    "బావ": "brother-in-law",
    "వదిన": "sister-in-law",
    "మనవడు": "grandson",
    "మనవరాలు": "granddaughter",
    "బంధువులు": "relatives",
    "ఇరుగుపొరుగు": "neighbors",

    # Health & Emergencies (101-150)
    "వైద్యుడు": "doctor",
    "డాక్టర్": "doctor",
    "ఆసుపత్రి": "hospital",
    "మందులు": "medicines",
    "నెప్పి": "pain",
    "జ్వరం": "fever",
    "రక్తపోటు": "blood pressure",
    "గుండె": "heart",
    "రోగం": "disease",
    "ఆరోగ్యం": "health",
    "ప్రమాదం": "accident / danger",
    "రక్షించండి": "save me",
    "ఆంబులెన్స్": "ambulance",
    "రక్తము": "blood",
    "తలనెప్పి": "headache",
    "కడుపునెప్పి": "stomachache",
    "దగ్గు": "cough",
    "జలుబు": "cold",
    "మలబద్ధకం": "constipation",
    "అలసట": "fatigue",
    "గాయం": "wound",
    "రోగ నిరోధక శక్తి": "immunity",
    "పరీక్షలు": "tests",
    "మధుమేహం": "diabetes",
    "కంటి చూపు": "eyesight",

    # Food & Daily Needs (151-200)
    "అన్నం": "rice / food",
    "నీరు": "water",
    "మంచినీరు": "drinking water",
    "పాలు": "milk",
    "టీ": "tea",
    "కాఫీ": "coffee",
    "చక్కెర": "sugar",
    "ఉప్పు": "salt",
    "పండ్లు": "fruits",
    "కూరగాయలు": "vegetables",
    "భోజనం": "meal",
    "అల్పాహారం": "breakfast",
    "మధ్యాహ్న భోజనం": "lunch",
    "రాత్రి భోజనం": "dinner",
    "కూర": "curry",
    "పప్పు": "dal",
    "నెయ్యి": "ghee",
    "పెరుగు": "curd",
    "నూనె": "oil",
    "బియ్యం": "raw rice",
    "గోధుమలు": "wheat",
    "రొట్టె": "roti",
    "గుడ్డు": "egg",
    "మాంసం": "meat",
    "చేప": "fish",

    # Shopping & Money (201-250)
    "డబ్బులు": "money",
    "ధర": "price",
    "ఖరీదు": "cost",
    "దుకాణం": "shop",
    "అంగడి": "market",
    "కొనుగోలు": "purchase",
    "అమ్మకం": "sale",
    "లాభం": "profit",
    "నష్టం": "loss",
    "రసీదు": "receipt",
    "బ్యాంకు": "bank",
    "ఖాతా": "account",
    "అప్పు": "loan / debt",
    "పన్ను": "tax",
    "తగ్గింపు": "discount",
    "చౌక": "cheap",
    "పసిడి": "gold",
    "వెండి": "silver",
    "దుస్తులు": "clothes",
    "చీర": "saree",
    "సంచి": "bag",

    # Tech & Modern Terms (251-300)
    "కంప్యూటర్": "computer",
    "జాలం": "internet",
    "అంతర్జాలం": "internet",
    "వెబ్‌సైట్": "website",
    "ఈమెయిల్": "email",
    "ఫోన్": "phone",
    "మొబైల్": "mobile",
    "సంచిక": "issue / edition",
    "దస్త్రం": "file",
    "అప్లికేషన్": "application",
    "వ్యవస్థ": "system",
    "నెట్‌వర్క్": "network",
    "భద్రత": "security",
    "గుప్తీకరణ": "encryption",
    "కీలకం": "key",
    "విశ్లేషణ": "analysis",
    "డేటా": "data",
    "విధానం": "policy",
    "నియంత్రణ": "control",
    "పరీక్ష": "test",
    "విజయవంతం": "success",
    "వైఫల్యం": "failure",
    "అనుమతి": "permission",
    "ధృవీకరణ": "verification",
    "ప్రవేశం": "access",
    "వార్తలు": "news",
    "సమాచారం": "information",
    "గణాంకాలు": "statistics",
    "షేరు": "stock / share",
    "మార్కెట్": "market",

    # Time, Numbers, Travel (301-350)
    "సమయం": "time",
    "గంట": "hour",
    "నిమిషం": "minute",
    "రోజు": "day",
    "రాత్రి": "night",
    "వారం": "week",
    "నెల": "month",
    "సంవత్సరం": "year",
    "ఒకటి": "one",
    "రెండు": "two",
    "మూడు": "three",
    "నాలుగు": "four",
    "ఐదు": "five",
    "ఆరు": "six",
    "ఏడు": "seven",
    "ఎనిమిది": "eight",
    "తొమ్మిది": "nine",
    "పది": "ten",
    "వంద": "hundred",
    "వెయ్యి": "thousand",
    "ఇల్లు": "home",
    "ఆఫీసు": "office",
    "బడి": "school",
    "పట్టణం": "town",
    "నగరం": "city",
    "దేశం": "country",
    "ప్రపంచం": "world",
    "దారి": "path / road",
    "బస్సు": "bus",
    "కారు": "car",
    "రైలు": "train",
    "స్టేషన్": "station",
    "ఎడమ": "left",
    "కుడి": "right",
    "నేరుగా": "straight",
    
    # Days of the Week (7)
    "ఆదివారం": "Sunday",
    "సోమవారం": "Monday",
    "మంగళవారం": "Tuesday",
    "बुధవారం": "Wednesday",
    "గురువారం": "Thursday",
    "శుక్రవారం": "Friday",
    "శనివారం": "Saturday",
    
    # Months of the Year (12)
    "జనవరి": "January",
    "ఫిబ్రవరి": "February",
    "మార్చి": "March",
    "ఏప్రిల్": "April",
    "మే": "May",
    "జూన్": "June",
    "జూలై": "July",
    "ఆగస్టు": "August",
    "సెప్టెంబరు": "September",
    "అక్టోబరు": "October",
    "నవంబరు": "November",
    "డిసెంబరు": "December",
    
    # Numbers 11-20 (10)
    "పదకొండు": "eleven",
    "పన్నెండు": "twelve",
    "పదమూడు": "thirteen",
    "పద్నాలుగు": "fourteen",
    "పదిహేను": "fifteen",
    "పదహారు": "sixteen",
    "పదిహేడు": "seventeen",
    "పద్దెనిమిది": "eighteen",
    "పంతొమ్మిది": "nineteen",
    "ఇరవై": "twenty",
    
    # Colors (10)
    "రంగు": "color",
    "ఎరుపు": "red",
    "ఆకుపచ్చ": "green",
    "నీలం": "blue",
    "పసుపు": "yellow",
    "నలుపు": "black",
    "తెలుపు": "white",
    "నారింజ": "orange",
    "గులాబీ": "pink",
    "నేరేడు": "purple",
    
    # Household & Common Nouns (15)
    "గది": "room",
    "తలుపు": "door",
    "కిటికీ": "window",
    "కుర్చీ": "chair",
    "బల్ల": "table",
    "తాళం": "lock",
    "పుస్తకం": "book",
    "కలం": "pen",
    "కాగితం": "paper",
    "సముద్రం": "ocean",
    "నది": "river",
    "చెట్టు": "tree",
    "పువ్వు": "flower",
    "ఆకాశం": "sky",
    "భూమి": "earth",
    
    # Adjectives & Description (15)
    "పెద్ద": "big",
    "చిన్న": "small",
    "కొత్త": "new",
    "పాత": "old",
    "అందం": "beautiful",
    "వేడి": "hot",
    "చల్లని": "cold",
    "తీపి": "sweet",
    "కారం": "spicy",
    "త్వరగా": "quickly",
    "నెమ్మదిగా": "slowly",
    "సులభం": "easy",
    "కష్టం": "difficult",
    "సంతోషం": "happy",
    "విచారం": "sad",
    
    # Common Phrases & Mappings (19)
    "నేను బాగున్నాను": "I am fine",
    "నా పేరు": "my name is",
    "చాలా సంతోషం": "very happy",
    "మళ్ళీ కలుద్దాం": "see you again",
    "దయచేసి": "please",
    "ఇక్కడ రండి": "come here",
    "అక్కడ వెళ్ళండి": "go there",
    "సమయం ఎంత?": "what is the time?",
    "ధర ఎంత?": "what is the price?",
    "ఎలా ఉన్నారు?": "how are you?",
    "ఆకలి": "hunger",
    "దాహం": "thirst",
    "పని": "work",
    "ఆహారం": "food",
    "నిద్ర": "sleep",
    "నవ్వు": "laugh",
    "ఏడుపు": "cry",
    "మాట్లాడటం": "talking",
    "నడక": "walk",
}

# Reverse mapping for English to Telugu dictionary translations
ENG_TO_TEL_DICT = {v.lower(): k for k, v in TELUGU_DICT.items()}

# Pronoun + Verb conjugation rules for simple Future/Habitual tense
PRONOUNS = {
    "i": "నేను",
    "we": "మేము",
    "you": "నువ్వు",
    "he": "అతడు",
    "she": "ఆమె",
    "they": "వారు"
}

VERBS = {
    "eat": {
        "i": "తింటాను", "we": "తింటాము", "you": "తింటావు", "he": "తింటాడు", "she": "తింటుంది", "they": "తింటారు"
    },
    "go": {
        "i": "వెళ్తాను", "we": "వెళ్తాము", "you": "వెళ్తావు", "he": "వెళ్తాడు", "she": "వెళ్తుంది", "they": "వెళ్తారు"
    },
    "come": {
        "i": "వస్తాను", "we": "వస్తాము", "you": "వస్తావు", "he": "వస్తాడు", "she": "వస్తుంది", "they": "వస్తారు"
    },
    "do": {
        "i": "చేస్తాను", "we": "చేస్తాము", "you": "చేస్తావు", "he": "చేస్తాడు", "she": "చేస్తుంది", "they": "చేస్తారు"
    },
    "run": {
        "i": "పరుగెత్తుతాను", "we": "పరుగెత్తుతాము", "you": "పరుగెత్తుతావు", "he": "పరుగెత్తుతాడు", "she": "పరుగెత్తుతుంది", "they": "పరుగెత్తుతారు"
    },
    "read": {
        "i": "చదువుతాను", "we": "చదువుతాము", "you": "చదువుతావు", "he": "చదువుతాడు", "she": "చదువుతుంది", "they": "చదువుతారు"
    },
    "write": {
        "i": "రాస్తాను", "we": "రాస్తాము", "you": "రాస్తావు", "he": "రాస్తాడు", "she": "రాస్తుంది", "they": "రాస్తారు"
    },
    "sleep": {
        "i": "নিద్రపోతాను", "we": "నిద్రపోతాము", "you": "నిద్రపోతావు", "he": "నిద్రపోతాడు", "she": "నిద్రపోతుంది", "they": "నిద్రపోతారు"
    },
    "speak": {
        "i": "మాట్లాడుతాను", "we": "మాట్లాడుతాము", "you": "మాట్లాడుతావు", "he": "మాట్లాడుతాడు", "she": "మాట్లాడుతుంది", "they": "మాట్లాడుతారు"
    },
    "drink": {
        "i": "తాగుతాను", "we": "తాగుతాము", "you": "తాగుతావు", "he": "తాగుతాడు", "she": "తాగుతుంది", "they": "తాగుతారు"
    }
}

# Intent shortcuts for common Telegram queries
COMMON_INTENTS = {
    "get news": "వార్తలు కావాలి",
    "check status": "వ్యవస్థ స్థితి సమాచారం",
    "show prices": "ధరలు చూపించు",
    "help me": "సహాయం చేయండి",
}

# Transliteration fallback map for phonetic mapping
TRANSLITERATION_PHONEMES = {
    "ch": "చ", "sh": "శ", "th": "థ", "kh": "ఖ",
    "gh": "ఘ", "bh": "భ", "dh": "ధ", "ph": "ఫ"
}

TRANSLITERATION_CHARS = {
    'a': 'అ', 'b': 'బ', 'c': 'క', 'd': 'ద', 'e': 'ఎ', 'f': 'ఫ',
    'g': 'గ', 'h': 'హ', 'i': 'ఇ', 'j': 'జ', 'k': 'క', 'l': 'ల',
    'm': 'మ', 'n': 'న', 'o': 'ఒ', 'p': 'ప', 'q': 'క', 'r': 'ర',
    's': 'స', 't': 'ట', 'u': 'ఉ', 'v': 'వ', 'w': 'వ', 'x': 'కస',
    'y': 'య', 'z': 'జ'
}


class TeluguPhraseEngine:
    """TeluguPhraseEngine performs deterministic hybrid translations between Telugu and English."""

    @staticmethod
    def _detect_direction(text: str) -> str:
        """Determines if the text is primarily Telugu or English.

        Telugu Unicode range: 0C00-0C7F.
        """
        telugu_chars = sum(1 for c in text if "\u0c00" <= c <= "\u0c7f")
        if len(text) > 0 and (telugu_chars / len(text)) > 0.05:
            return "te_to_en"
        return "en_to_te"

    @classmethod
    def translate(cls, text: str) -> str:
        """Translates text deterministically using intent, phrases, rules, or transliteration fallbacks."""
        if not text or not text.strip():
            return ""

        direction = cls._detect_direction(text)
        if direction == "te_to_en":
            return cls._translate_te_to_en(text)
        else:
            return cls._translate_en_to_te(text)

    @classmethod
    def _translate_te_to_en(cls, text: str) -> str:
        """Translates Telugu text into English using the dictionary or hybrid preservation."""
        words = text.split()
        translated_words = []
        for w in words:
            # Strip punctuation for matching
            clean_w = re.sub(r"[^\w\u0c00-\u0c7f]", "", w)
            punct = w.replace(clean_w, "")

            if clean_w in TELUGU_DICT:
                translated_words.append(TELUGU_DICT[clean_w] + punct)
            else:
                # Keep unknown words unchanged (hybrid preservation)
                translated_words.append(w)

        return " ".join(translated_words)

    @classmethod
    def _translate_en_to_te(cls, text: str) -> str:
        """Translates English text into Telugu using intents, rules, dictionary, or transliteration fallback."""
        text_lower = text.strip().lower()

        # 1. Intent shortcut matching
        if text_lower in COMMON_INTENTS:
            return COMMON_INTENTS[text_lower]

        # 2. Pronoun + Verb synthesis
        words = text_lower.split()
        if len(words) == 2:
            p, v = words[0], words[1]
            if p in PRONOUNS and v in VERBS:
                pronoun_te = PRONOUNS[p]
                verb_te = VERBS[v][p]
                return f"{pronoun_te} {verb_te}"

        # 3. Phrase and Word lookup
        translated_words = []
        for w in words:
            clean_w = re.sub(r"[^\w]", "", w)
            punct = w.replace(clean_w, "")

            if clean_w in ENG_TO_TEL_DICT:
                translated_words.append(ENG_TO_TEL_DICT[clean_w] + punct)
            else:
                # 4. Phonetic Transliteration Fallback
                transliterated = cls._transliterate_word(clean_w)
                if transliterated:
                    translated_words.append(transliterated + punct)
                else:
                    translated_words.append(w)

        return " ".join(translated_words)

    @classmethod
    def _transliterate_word(cls, word: str) -> str:
        """Transliterates English word phonetically to Telugu characters."""
        if not word:
            return ""

        result = []
        idx = 0
        w_len = len(word)
        while idx < w_len:
            # Match 2-character phonemes first
            if idx + 1 < w_len:
                ph = word[idx:idx+2]
                if ph in TRANSLITERATION_PHONEMES:
                    result.append(TRANSLITERATION_PHONEMES[ph])
                    idx += 2
                    continue

            # Match single character
            ch = word[idx]
            if ch in TRANSLITERATION_CHARS:
                result.append(TRANSLITERATION_CHARS[ch])
            else:
                result.append(ch)
            idx += 1

        return "".join(result)
