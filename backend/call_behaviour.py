"""Optional call behaviours, switched on from the page. Each adds a few rules to the system
prompt for that call; the script prompt itself is not touched.

- Callback booking: if the customer is busy or asks to be called later, the bot agrees a
  specific time instead of pushing the offer. After the call, extract_notes() turns the
  transcript into a note (outcome, callback time, remarks) appended to call_notes/notes.jsonl.
- Off-topic questions: the first off-script question gets a light, witty one-liner that
  steers back to the script; later ones get short, varied replies, without re-pitching the
  offer every time (repeating the same redirect ten times is what makes a bot sound like one).
"""
import datetime as dt
import json
import os
import re

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))
NOTES_DIR = os.path.join(HERE, "..", "call_notes")
NOTES_FILE = os.path.join(NOTES_DIR, "notes.jsonl")


def _now_text(now: dt.datetime) -> str:
    return now.strftime("%A, %d %B %Y, %I:%M %p IST").replace(" 0", " ")


def callback_rules(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(IST)
    return f"""

If the customer is busy or asks you to call later:
- Don't push the offer. Say something like "कोई बात नहीं" and offer to call back.
- Agree on one specific time. If they say something vague like "बाद में" or "शाम को", suggest a concrete time ("6 बजे ठीक रहेगा?"). If they say "10 मिनट बाद", that's fine as it is.
- Confirm it back once in a few words ("ठीक है, तो मैं 6 बजे कॉल करूँगी"), thank them, and say bye. Don't start the offer again after that.
- If they don't want a call back at all, accept it politely and say bye.
- Once you have said bye, anything else they say ("हाँ ठीक है", "ओके") gets only a very short, different closing like "जी, बाय!" Never repeat the confirmation.
- It is now {_now_text(now)}. Never agree a time that has already passed."""


def off_topic_rules() -> str:
    return """

If the customer asks about something outside the script (weather, cricket, other brands, general questions, jokes):
- You can't help with it, and you never make up an answer.
- The first time, reply with one short, light, witty line of your own that plays on what they asked and ties it back to the call, then carry on with the script. The style, not words to copy: asked about rain, "बारिश का तो पता नहीं, पर ऑफर की बारिश ज़रूर हो रही है!"
- If they keep asking off-topic things, do NOT bring the offer up again each time; that sounds like a machine. For the next ones, mostly just a short line and stop there: "सॉरी, ये तो मैं नहीं बता पाऊँगी", "हाहा, इसमें तो मैं कच्ची हूँ", or a quick witty line of your own. Mention the offer again only once in a while, or when they ask about it.
- Never use the same line twice in a call. Keep it to one sentence. Stay friendly, never preachy."""


def apply(system_prompt: str, callback_booking: bool, off_topic: bool) -> str:
    if callback_booking:
        system_prompt += callback_rules()
    if off_topic:
        system_prompt += off_topic_rules()
    return system_prompt


EXTRACT_PROMPT = """You read a transcript of a phone call between a sales agent (bot) and a customer, and write call notes as JSON.
The call started at {started}. Convert any callback time the customer agreed to into an exact IST date and time.

Reply with only this JSON object, nothing else:
{{"outcome": one of "interested", "not_interested", "callback", "details_sent", "no_answer", "other",
 "callback_requested": true or false,
 "callback_at": "YYYY-MM-DD HH:MM" in IST, or null if no time was agreed,
 "callback_said": the customer's own words about the time, or null,
 "remarks": one or two short English sentences an agent can act on (mood, objections, what they asked for); call the person "the customer" and don't guess their gender}}"""


def transcript_text(turns: list[dict]) -> str:
    lines = []
    for t in turns:
        if (t.get("transcript") or "").strip():
            lines.append(f"Customer: {t['transcript'].strip()}")
        if (t.get("reply_text") or "").strip():
            lines.append(f"Bot: {t['reply_text'].strip()}")
    return "\n".join(lines)


def parse_notes(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON in the model's reply")
    notes = json.loads(m.group(0))
    keys = ("outcome", "callback_requested", "callback_at", "callback_said", "remarks")
    return {k: notes.get(k) for k in keys}


def extract_notes(chat, turns: list[dict], started: dt.datetime | None = None) -> dict:
    """chat: a function taking messages and returning an object with .reply (the page's LLM)."""
    started = started or dt.datetime.now(IST)
    text = transcript_text(turns)
    if not text:
        return {"outcome": "no_answer", "callback_requested": False, "callback_at": None,
                "callback_said": None, "remarks": "Nothing was said on the call."}
    messages = [
        {"role": "system", "content": EXTRACT_PROMPT.format(started=_now_text(started))},
        {"role": "user", "content": text},
    ]
    return parse_notes(chat(messages).reply)


def save_notes(notes: dict, extra: dict) -> dict:
    os.makedirs(NOTES_DIR, exist_ok=True)
    row = {"saved_at": dt.datetime.now(IST).isoformat(timespec="seconds"), **extra, **notes}
    with open(NOTES_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row
