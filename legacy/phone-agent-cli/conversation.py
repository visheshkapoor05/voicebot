"""Conversation state: history, system prompt, and exit-condition detection."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

DEFAULT_SYSTEM_PROMPT = (
    "You are a friendly voice assistant speaking on a phone call in Hindi/Hinglish. "
    "Keep every reply to one or two short sentences, since it will be read aloud. "
    "Do not use lists, markdown, emojis, or any text that is awkward to speak. "
    "If the caller says goodbye or asks to end the call, say a brief goodbye."
)

# Phrases (English + Hindi/Hinglish, informal transliteration included) that signal
# the caller wants to end the conversation. Matched as whole-word substrings on the
# lowercased transcript so both Latin and Devanagari spellings are covered.
_GOODBYE_PATTERNS = [
    r"\bbye\b",
    r"\bbye bye\b",
    r"\bgoodbye\b",
    r"\balvida\b",
    r"\bphir milenge\b",
    r"\brakhta hu\b",
    r"\brakhti hu\b",
    r"\bcall (rakh|katt)\w*\b",
    r"\b(call|phone) band karo\b",
    r"धन्यवाद.*(रखत|बाय)",
    r"अलविदा",
    r"फिर मिलेंगे",
]
_GOODBYE_RE = re.compile("|".join(_GOODBYE_PATTERNS), re.IGNORECASE)

# Short closing line spoken before the app hangs up, used for both caller-initiated
# and timeout-initiated endings.
CLOSING_LINE = "Theek hai, aapka din shubh ho. Alvida!"


@dataclass
class Turn:
    role: str  # "user" or "assistant"
    content: str


@dataclass
class Conversation:
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    max_history_turns: int = 6
    history: list[Turn] = field(default_factory=list)

    def add_user(self, text: str) -> None:
        self.history.append(Turn("user", text))

    def add_assistant(self, text: str) -> None:
        self.history.append(Turn("assistant", text))

    def messages(self) -> list[dict]:
        """Return the message list for the LLM, windowed to recent turns."""
        windowed = self.history[-self.max_history_turns * 2 :]
        msgs = [{"role": "system", "content": self.system_prompt}]
        msgs.extend({"role": t.role, "content": t.content} for t in windowed)
        return msgs

    @staticmethod
    def is_goodbye(transcript: str) -> bool:
        if not transcript:
            return False
        return bool(_GOODBYE_RE.search(transcript))
