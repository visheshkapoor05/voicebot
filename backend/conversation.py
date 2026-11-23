"""Conversation history for one session: system prompt + windowed turns."""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_SYSTEM_PROMPT = (
    "You are a friendly voice assistant speaking with the user out loud. "
    "Keep every reply to one or two short sentences, since it will be read aloud. "
    "Do not use lists, markdown, emojis, or any text that is awkward to speak."
)


@dataclass
class Turn:
    role: str
    content: str


@dataclass
class Conversation:
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    max_history_turns: int = 8
    history: list[Turn] = field(default_factory=list)

    def add_user(self, text: str) -> None:
        self.history.append(Turn("user", text))

    def add_assistant(self, text: str) -> None:
        self.history.append(Turn("assistant", text))

    def messages(self) -> list[dict]:
        windowed = self.history[-self.max_history_turns * 2 :]
        msgs = [{"role": "system", "content": self.system_prompt}]
        msgs.extend({"role": t.role, "content": t.content} for t in windowed)
        return msgs
