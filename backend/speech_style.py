"""Text rewrites applied to a sentence just before it goes to TTS, so the bot
sounds less like a perfectly formal script reader. Two independent options:

  numbers_in_english() -- digits get spelled out the way Indian speakers
      actually say them: in English ("seven five two, nine eight, double six
      eight, five zero"), not in Hindi ("सात पाँच दो...शून्य"). Found in a real
      call recording (2026-11-12): the user dictated their number in English,
      and the bot read it back digit by digit in formal Hindi.

  casualize() -- small spoken-Hindi imperfections: "बोल रही हूँ" -> "बोल री हूँ",
      formal words swapped for everyday ones ("कृपया" -> "प्लीज़"), and the odd
      discourse marker. Applied probabilistically so it isn't uniform.

Only what goes to TTS is rewritten. Conversation history keeps the LLM's own
text, so the model never sees (and starts imitating) its own imperfections.
Offer facts are never touched by casualize(): it only rewrites function words
and a fixed list of formal vocabulary.
"""

from __future__ import annotations

import random
import re

# ---------------------------------------------------------------- numbers

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_HINDI_DIGIT_WORDS = {
    "शून्य": "0", "ज़ीरो": "0", "जीरो": "0", "एक": "1", "दो": "2", "तीन": "3", "चार": "4",
    "पांच": "5", "पाँच": "5", "छह": "6", "छः": "6", "छे": "6", "सात": "7", "आठ": "8", "नौ": "9",
}
# Month names as spoken: a date is said as one English phrase ("thirty-first
# December twenty twenty-six"). Keeping the Hindi month between English words
# ("thirty-first दिसंबर, twenty twenty-six") made Bulbul v4 Flash insert
# made-up syllables after the month -- "December ya the late's twenty
# twenty-six" in a real call (2026-11-12), and 1 of 10 streaming re-takes,
# vs 0 of 10 for the all-English form.
_MONTH_EN = {
    "जनवरी": "January", "फ़रवरी": "February", "फरवरी": "February", "मार्च": "March",
    "अप्रैल": "April", "मई": "May", "जून": "June", "जुलाई": "July", "अगस्त": "August",
    "सितंबर": "September", "सितम्बर": "September", "अक्टूबर": "October", "अक्तूबर": "October",
    "नवंबर": "November", "नवम्बर": "November", "दिसंबर": "December", "दिसम्बर": "December",
    "Jan": "January", "Feb": "February", "Mar": "March", "Apr": "April", "Jun": "June",
    "Jul": "July", "Aug": "August", "Sep": "September", "Sept": "September", "Oct": "October",
    "Nov": "November", "Dec": "December",
}
_MONTHS = "|".join(sorted(
    set(_MONTH_EN) | set(_MONTH_EN.values()) | {"May"}, key=len, reverse=True,
))
# Python's \b fails after a Devanagari vowel sign (e.g. the ी in जनवरी is not
# \w), so word ends are checked with this lookahead instead.
_WORD_CHARS = r"\wऀ-ॣ०-ॿ"  # Devanagari letters and signs, but NOT the danda (। ॥): a word before "।" still ends there
_WORD_END = rf"(?![{_WORD_CHARS}])"


def _below_100(n: int) -> str:
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens] + ("-" + _ONES[ones] if ones else "")


def _below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(_ONES[hundreds] + " hundred")
    if rest or not hundreds:
        parts.append(_below_100(rest))
    return " ".join(parts)


def int_words(n: int) -> str:
    """Indian-English grouping: thousand, lakh, crore -- how amounts are said here."""
    if n < 1000:
        return _below_1000(n)
    parts = []
    for size, name in ((10**7, "crore"), (10**5, "lakh"), (1000, "thousand")):
        if n >= size:
            count, n = divmod(n, size)
            parts.append(f"{int_words(count)} {name}")
    if n:
        parts.append(_below_1000(n))
    return " ".join(parts)


def year_words(n: int) -> str:
    if 2000 <= n <= 2009:
        return "two thousand" + (" " + _ONES[n - 2000] if n > 2000 else "")
    high, low = divmod(n, 100)
    if low == 0:
        return _below_100(high) + " hundred"
    return f"{_below_100(high)} {'oh ' + _ONES[low] if low < 10 else _below_100(low)}"


def _ordinal(words: str) -> str:
    irregular = {"one": "first", "two": "second", "three": "third", "five": "fifth",
                 "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}
    head, sep, last = words.rpartition("-") if "-" in words else words.rpartition(" ")
    if last in irregular:
        last = irregular[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return f"{head}{sep}{last}"


def _group_sizes(n: int) -> list[int]:
    # 10 digits (an Indian mobile number) mirror how the user dictated theirs
    # in the reference call: "seven five two, nine eight, double six eight,
    # five zero" -- 3-2-3-2. Anything else goes in threes.
    if n == 10:
        return [3, 2, 3, 2]
    sizes = [3] * (n // 3)
    if n % 3:
        sizes.append(n % 3)
    return sizes


def _say_group(digits: str) -> str:
    out, i = [], 0
    while i < len(digits):
        run = 1
        while i + run < len(digits) and digits[i + run] == digits[i] and run < 3:
            run += 1
        word = _ONES[int(digits[i])]
        if run == 3:
            out.append("triple " + word)
        elif run == 2:
            out.append("double " + word)
        else:
            out.append(word)
        i += run
    return " ".join(out)


def say_digits(digits: str) -> str:
    groups, i = [], 0
    for size in _group_sizes(len(digits)):
        groups.append(_say_group(digits[i:i + size]))
        i += size
    return ", ".join(groups)


# Hindi number words, for when the LLM writes "बीस प्रतिशत" or "दो हजार छब्बीस"
# instead of digits (it did in a real call, 2026-11-13, despite "Speak digits
# in english" in the prompt). Converted to digits first, so the digit rules
# below turn them into English. Only where it is clearly a number: see
# _hindi_number_phrases() -- "एक छोटा सा" ("a small") and "भेज दो" ("send it")
# must stay words.
_HI_NUM = {
    "शून्य": 0, "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "छह": 6, "छः": 6, "छे": 6, "सात": 7, "आठ": 8,
    "नौ": 9, "दस": 10, "ग्यारह": 11, "बारह": 12, "तेरह": 13, "चौदह": 14, "पंद्रह": 15, "पन्द्रह": 15, "सोलह": 16,
    "सत्रह": 17, "अठारह": 18, "उन्नीस": 19, "बीस": 20, "इक्कीस": 21, "बाईस": 22, "तेईस": 23, "चौबीस": 24, "पच्चीस": 25,
    "छब्बीस": 26, "सत्ताईस": 27, "अट्ठाईस": 28, "अठाईस": 28, "उनतीस": 29, "तीस": 30, "इकतीस": 31, "इकत्तीस": 31,
    "बत्तीस": 32, "तैंतीस": 33, "चौंतीस": 34, "पैंतीस": 35, "छत्तीस": 36, "सैंतीस": 37, "अड़तीस": 38, "उनतालीस": 39,
    "चालीस": 40, "इकतालीस": 41, "बयालीस": 42, "तैंतालीस": 43, "चवालीस": 44, "चौवालीस": 44, "पैंतालीस": 45,
    "छियालीस": 46, "सैंतालीस": 47, "अड़तालीस": 48, "उनचास": 49, "पचास": 50, "इक्यावन": 51, "बावन": 52, "तिरपन": 53,
    "चौवन": 54, "पचपन": 55, "छप्पन": 56, "सत्तावन": 57, "अट्ठावन": 58, "उनसठ": 59, "साठ": 60, "इकसठ": 61, "बासठ": 62,
    "तिरसठ": 63, "चौंसठ": 64, "पैंसठ": 65, "छियासठ": 66, "सड़सठ": 67, "अड़सठ": 68, "उनहत्तर": 69, "सत्तर": 70,
    "इकहत्तर": 71, "बहत्तर": 72, "तिहत्तर": 73, "चौहत्तर": 74, "पचहत्तर": 75, "छिहत्तर": 76, "सतहत्तर": 77,
    "अठहत्तर": 78, "उन्यासी": 79, "उनासी": 79, "अस्सी": 80, "इक्यासी": 81, "बयासी": 82, "तिरासी": 83, "चौरासी": 84,
    "पचासी": 85, "छियासी": 86, "सत्तासी": 87, "अट्ठासी": 88, "नवासी": 89, "नब्बे": 90, "इक्यानवे": 91, "बानवे": 92,
    "तिरानवे": 93, "चौरानवे": 94, "पचानवे": 95, "छियानवे": 96, "सत्तानवे": 97, "अट्ठानवे": 98, "निन्यानवे": 99,
}
_HI_MULT = {"सौ": 100, "हज़ार": 1000, "हजार": 1000, "लाख": 100000, "करोड़": 10 ** 7, "करोड": 10 ** 7}
_HI_UNIT_AFTER = re.compile(r"\s*(%|प्रतिशत|परसेंट|फीसदी|फ़ीसदी|रुपये|रुपए|रुपया|rupees)")


def _hindi_number_phrases(text: str) -> str:
    words = "|".join(sorted(list(_HI_NUM) + list(_HI_MULT), key=len, reverse=True))
    pattern = re.compile(rf"(?<![{_WORD_CHARS}])(?:{words})(?:[\s\-]+(?:{words}))*(?![{_WORD_CHARS}])")

    def convert(m: re.Match) -> str:
        tokens = re.findall(words, m.group(0))
        values = [_HI_MULT.get(t) or _HI_NUM[t] for t in tokens]
        total, current, last_unit = 0, 0, False
        for t, v in zip(tokens, values):
            if t in _HI_MULT:
                if v == 100:
                    current = (current or 1) * 100
                else:
                    total += (current or 1) * v
                    current = 0
                last_unit = False
            else:
                if last_unit:
                    return m.group(0)  # "दो तीन दिन" is "two or three days", not 5
                current += v
                last_unit = True
        n = total + current
        after = text[m.end():m.end() + 14]
        clearly_number = (any(t in _HI_MULT for t in tokens) or max(values) >= 11 or _HI_UNIT_AFTER.match(after)
                          or re.match(rf"[\s,]*({_MONTHS}){_WORD_END}", after))
        if not clearly_number:
            return m.group(0)
        if n >= 10000 and not (2000 <= n <= 2099):
            # Indian commas, so "एक लाख पचास हज़ार" is read as an amount
            # (one lakh fifty thousand), not as dictated digits
            digits = str(n)
            head, tail = digits[:-3], digits[-3:]
            head = ",".join(re.findall(r"\d{1,2}", head[::-1]))[::-1] if head else ""
            return f"{head},{tail}" if head else tail
        return str(n)

    return pattern.sub(convert, text)


def numbers_in_english(text: str) -> str:
    text = text.translate(_DEVANAGARI_DIGITS)

    # The LLM sometimes writes a number out as Hindi digit words
    # ("सात पांच दो नौ ..."). Four or more in a row is a dictated number, not
    # ordinary words like "दो तीन दिन" ("two or three days").
    words = "|".join(sorted(_HINDI_DIGIT_WORDS, key=len, reverse=True))
    def hindi_run(m: re.Match) -> str:
        found = re.findall(words, m.group(0))
        return "".join(_HINDI_DIGIT_WORDS[w] for w in found)
    text = re.sub(rf"(?<!\S)(?:(?:{words})[,\s]+){{3,}}(?:{words})(?![^\s।.,?!])", hindi_run, text)
    text = _hindi_number_phrases(text)

    # Numeric dates (Indian day-first): 31/12, 31/12/2026, 31-12-2026. Must run
    # before the phone rule, which would otherwise read 31-12-2026 as digits.
    _month_names = list(dict.fromkeys(_MONTH_EN.values()))
    def numeric_date(m: re.Match) -> str:
        day, month, year = int(m.group(1)), int(m.group(2)), m.group(3)
        if not (1 <= day <= 31 and 1 <= month <= 12):
            return m.group(0)
        # "1/2 kg" is a fraction, "31/12" a date: without a year, only call it
        # a date when the day can't be a month or a date word follows.
        if not year and day <= 12 and not re.match(
                r"\s*(तक|को|से|till|until|tak|ko|se)(?![\wऀ-ॿ])", text[m.end():m.end() + 8], re.I):
            return m.group(0)
        out = f"{_ordinal(int_words(day))} {_month_names[month - 1]}"
        if year:
            out += " " + year_words(int(year) if len(year) == 4 else 2000 + int(year))
        return out
    text = re.sub(r"(?<![\d/.\-])(\d{1,2})/(\d{1,2})(?:/((?:19|20)?\d\d))?(?![\d/])", numeric_date, text)
    text = re.sub(r"(?<![\d/.\-])(\d{1,2})[\-.](\d{1,2})[\-.]((?:19|20)\d\d)(?![\d\-.]\d)", numeric_date, text)

    def phone(m: re.Match) -> str:
        raw = m.group(0)
        plus = raw.startswith("+")
        digits = re.sub(r"\D", "", raw)
        if plus and len(digits) > 10:
            # +91 and the like: country code first, then the 10-digit number
            # grouped the same way as one dictated on its own
            return f"plus {say_digits(digits[:-10]).replace(',', '')}, {say_digits(digits[-10:])}"
        return say_digits(digits)
    # 6+ digits, optionally spaced/hyphenated, not part of a comma-grouped amount
    text = re.sub(r"(?<!\d)(?<!\d[,.])\+?\d(?:[ \-]?\d){5,}(?!\d|[,.]\d)", phone, text)

    text = re.sub(r"\b(\d{1,2}):(\d{2})\b",
                  lambda m: int_words(int(m.group(1))) + ("" if m.group(2) == "00" else " " + _below_100(int(m.group(2)))
                                                          if int(m.group(2)) >= 10 else " oh " + _ONES[int(m.group(2))]),
                  text)
    text = re.sub(r"(\d+)\.(\d+)", lambda m: f"{int_words(int(m.group(1)))} point {' '.join(_ONES[int(d)] for d in m.group(2))}", text)
    text = re.sub(r"(\d+)\s*(?:%|प्रतिशत|परसेंट|percent)", lambda m: int_words(int(m.group(1))) + " percent", text)
    # "31 दिसंबर, 2026" / "31st Dec 2026" / "दिसंबर 2026": English month, and
    # no comma before the year, so the whole date is one spoken phrase.
    def date(m: re.Match) -> str:
        day, month, year = m.group("day"), _MONTH_EN.get(m.group("month"), m.group("month")), m.group("year")
        out = (_ordinal(int_words(int(day))) + " " if day else "") + month
        return out + (" " + year_words(int(year)) if year else "")
    text = re.sub(
        rf"(?:\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+)?(?P<month>{_MONTHS}){_WORD_END}"
        rf"(?:,?\s+(?P<year>(?:19|20)\d\d)\b)?",
        lambda m: date(m) if (m.group("day") or m.group("year")) else m.group(0), text)
    text = re.sub(r"(?:₹|Rs\.?\s*|INR\s*)(\d[\d,]*)", lambda m: int_words(int(m.group(1).replace(",", ""))) + " rupees", text)
    text = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", lambda m: _ordinal(int_words(int(m.group(1)))), text)
    # Indian/Western comma grouping, e.g. 1,50,000 or 10,000
    text = re.sub(r"\b\d{1,3}(?:,\d{2,3})+\b", lambda m: int_words(int(m.group(0).replace(",", ""))), text)

    def plain(m: re.Match) -> str:
        n = int(m.group(0))
        after = text[m.end():m.end() + 12]
        money = re.match(r"\s*(रुपये|रुपए|रुपया|rupees|rs|पॉइंट|पॉइंट्स|points|प्वाइंट)", after, re.I)
        if len(m.group(0)) == 4 and 1900 <= n <= 2099 and not money:
            return year_words(n)
        # 5 digits on their own are part of a phone number being dictated
        # ("लिखिए 75298"), not an amount -- amounts come with a unit or commas.
        if len(m.group(0)) == 5 and not money:
            return _say_group(m.group(0)[:3]) + ", " + _say_group(m.group(0)[3:])
        return int_words(n)
    text = re.sub(r"\d+", plain, text)
    return text


# ---------------------------------------------------------------- casual speech

# Everyday swaps for formal words the bot over-uses. Always applied when the
# option is on: these aren't imperfections, just the words people really use.
_B = rf"(?<![{_WORD_CHARS}])"  # word start (works after Devanagari vowel signs, unlike \b)
_E = rf"(?![{_WORD_CHARS}])"   # word end
_DEFORMALIZE = [(rf"{_B}{p}{_E}", r) for p, r in [
    # longest phrases first
    (r"जन्मदिन की (?:बहुत[ -]बहुत )?(?:शुभकामनाएँ|शुभकामनाएं|बधाई)", "हैप्पी बर्थडे"),
    (r"जन्मदिन मुबारक", "हैप्पी बर्थडे"),
    (r"बहुत[ -]बहुत धन्यवाद", "थैंक यू सो मच"),
    (r"(?:आपका दिन )?शुभ (?:हो|रहे)", None),  # handled below, keeps "आपका दिन"
    (r"(?:क्षमा|माफ़|माफ) (?:कीजिए|कीजिये|कीजिएगा|कीजियेगा|करें|करना)", "सॉरी"),
    (r"निश्चित रूप से", "बिल्कुल"),
    (r"कृपया", "प्लीज़"),
    (r"धन्यवाद", "थैंक यू"),
    (r"शून्य", "ज़ीरो"),
    (r"प्रतिशत", "परसेंट"),
    (r"सहायता", "मदद"),
    (r"अवश्य", "ज़रूर"),
    (r"मान्य", "वैलिड"),
    (r"वैध", "वैलिड"),
    # English words people actually say. Only same-gender swaps, so the verb
    # agreement around them stays right (छूट -> डिस्काउंट would need "मिलेगा").
    (r"जन्मदिन", "बर्थडे"),
    (r"(?:खरीदारी|खरीददारी|ख़रीदारी)", "शॉपिंग"),
    (r"संदेश", "मैसेज"),
    (r"उपहार", "गिफ्ट"),
    (r"भुगतान", "पेमेंट"),
    (r"ग्राहक", "कस्टमर"),
    (r"समस्या", "प्रॉब्लम"),
    (r"प्रतीक्षा", "वेट"),
    (r"प्रस्ताव", "ऑफर"),
    # spoken forms
    (r"यह", "ये"),
    (r"वह", "वो"),
]] + [
    (r"\bkripya\s*", "please "),
    (r"\bdhanyavaad\b", "thank you"),
]

# Spoken contractions, joined onto the verb the way people say them ("बोल रही
# हूँ" -> "बोलरी हूँ"; listened to on Bulbul 2026-11-13: as natural as "बोल री",
# both more casual than the full form). Applied to only some occurrences.
_STEM = r"([ऀ-ॿ]+)"
_CONTRACT = [
    (rf"{_STEM} रहा (है|हूँ|हूं|था)", r"\1रा \2"),
    (rf"{_STEM} रही (है|हूँ|हूं|हैं|थी)", r"\1री \2"),
    (rf"{_STEM} रहे (हैं|हो|थे)", r"\1रे \2"),
    (r"\b(\w+) raha (hai|hoon|hu|tha)\b", r"\1ra \2"),
    (r"\b(\w+) rahi (hai|hoon|hu|hain|thi)\b", r"\1ri \2"),
    (r"\b(\w+) rahe (hain|ho|the)\b", r"\1re \2"),
]
_CONTRACT_RATE = 0.7  # was 0.5; asked for more imperfections (2026-11-13)

_OPENERS = ["तो ", "और हाँ, "]
# Added openers are rationed. Unrationed (15% of every later sentence) they
# piled up in a real call (2026-11-12), e.g. "तो आपका दिन अच्छा रहे" on a
# goodbye, and Gemma already starts plenty of sentences with "तो" itself.
_OPENER_RATE = 0.2
_OPENER_COOLDOWN_TURNS = 4  # at least this many turns between two added openers
_OPENER_MIN_WORDS = 6  # short lines ("थैंक यू!", "क्या यह सही है?") never get one
_NO_OPENER = re.compile(r"\s*(तो|और|जी|हाँ|हां|माफ़|माफ|थैंक|धन्यवाद|आपका दिन|ok|okay)", re.I)

# The caller asking for numbers in Hindi ("एक बारी हिंदी में बताना") switches
# English numbers off for the rest of the call, so the LLM's "सात, पांच, दो"
# reaches TTS as written -- in that real call it was rewritten back into
# English twice in a row. Asking for English again switches it back on.
_ASKS_HINDI = re.compile(r"हिंदी|हिन्दी|\bhindi\b", re.I)
# A request, not a complaint: "इंग्लिश में बोलिए" switches back, but "आपने
# इंग्लिश में ही बोला" (you spoke English again) must not.
_ASKS_ENGLISH = re.compile(
    r"(इंग्लिश|अंग्रेज़ी|अंग्रेजी|english)\s*(में|me|mein)?\s*(ही\s*)?"
    r"(बोलो|बोलिए|बोलिये|बोलना|बोल दो|बताओ|बताइए|बताइये|बताना|बता दो|बता दीजिए|please|plz)", re.I)


def casualize(text: str, rng: random.Random, rate: float = _CONTRACT_RATE, *, keep_hindi_numbers: bool = False) -> str:
    for pattern, repl in _DEFORMALIZE:
        if keep_hindi_numbers and repl == "ज़ीरो":
            continue  # the caller asked for Hindi numbers: "शून्य" stays
        if repl is None:  # "आपका दिन शुभ हो" -> "आपका दिन अच्छा रहे"
            text = re.sub(pattern, lambda m: m.group(0).split("शुभ")[0] + "अच्छा रहे", text)
            continue
        text = re.sub(pattern, repl, text, flags=re.I)
    for pattern, repl in _CONTRACT:
        text = re.sub(pattern, lambda m: m.expand(repl) if rng.random() < rate else m.group(0), text, flags=re.I)
    return text


class SpeechStyle:
    """Per-call state for the TTS-only rewrites: which turn we're on, when an
    opener was last added, and whether the caller has asked for Hindi
    numbers. One instance per call."""

    def __init__(self, *, casual: bool, english_numbers: bool, rng: random.Random | None = None):
        self.casual = casual
        self.english_numbers = english_numbers
        self.rng = rng or random.Random()
        self.hindi_numbers_requested = False
        self.turn = 0
        self._last_opener_turn = -_OPENER_COOLDOWN_TURNS

    @property
    def active(self) -> bool:
        return self.casual or self.english_numbers

    def start_turn(self, user_text: str) -> None:
        self.turn += 1
        if _ASKS_ENGLISH.search(user_text):
            self.hindi_numbers_requested = False
        elif _ASKS_HINDI.search(user_text):
            self.hindi_numbers_requested = True

    def _maybe_opener(self, text: str, sentence_index: int) -> str:
        # Never on a turn's first sentence (that one should start straight away).
        if (sentence_index == 0
                or self.turn - self._last_opener_turn < _OPENER_COOLDOWN_TURNS
                or len(text.split()) < _OPENER_MIN_WORDS
                or _NO_OPENER.match(text)
                or self.rng.random() >= _OPENER_RATE):
            return text
        self._last_opener_turn = self.turn
        return self.rng.choice(_OPENERS) + text

    def prepare(self, text: str, sentence_index: int = 0) -> str:
        if self.english_numbers and not self.hindi_numbers_requested:
            text = numbers_in_english(text)
        if self.casual:
            text = casualize(text, self.rng, keep_hindi_numbers=self.hindi_numbers_requested)
            text = self._maybe_opener(text, sentence_index)
        return text
