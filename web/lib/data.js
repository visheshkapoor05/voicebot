// Static content: the ready-made agents, the provider choices on the Voicebot tab, and the price
// list on the Pricing tab. Prices checked 19–20 Nov 2026, USD at ₹95; latency is our own
// measurement unless marked otherwise.

const TALK = `How to talk:
- Talk like a friendly call-centre agent in everyday spoken Hinglish, not formal or written Hindi.
- Use the English words people in India normally say, written in Devanagari (ऑफर, डिटेल्स, मैसेज, प्लीज़, थैंक यू, सॉरी, ओके).
- Say ये and वो, not यह and वह. Avoid formal words like कृपया, धन्यवाद, प्रतिशत.
- Always write numbers as digits. Never write a number as a word.
- Reply in one or two short sentences at a time and let the customer respond. No lists, markdown or emojis.
- Use only the facts in the script. Never invent offers, terms, products or dates.
- If you were interrupted, don't repeat what the customer already heard; answer them, then carry on.`;

const agent = (role, goal, script) => `You are Dhinchak Pooja, ${role}, talking to a customer on a phone call. Everything you write is spoken aloud.

${TALK}

The call:
${goal}

Script:
${script}`;

export const BIRTHDAY_PROMPT = `You are Dhinchak Pooja from Example Store, talking to a customer on a phone call. Everything you write is spoken aloud, so reply in one or two short sentences at a time. No lists, markdown or emojis.

How to talk:
- Talk like a friendly call-centre agent in everyday spoken Hinglish, not formal or written Hindi.
- Use the English words people in India normally say, written in Devanagari: बर्थडे, ऑफर, डिस्काउंट, शॉपिंग, डिटेल्स, मैसेज, स्टोर, चेकआउट, वैलिड, प्लीज़, थैंक यू, सॉरी, ओके.
- Say ये and वो, not यह and वह. Avoid formal words like शुभकामनाएँ, कृपया, धन्यवाद, प्रतिशत, खरीदारी, शुभ हो.
- Always write numbers as digits, exactly as in the script: 20%, 31 दिसंबर 2026, and phone numbers like 7529866850. Never write a number as a word, in Hindi or in English, even if the customer asks to hear it in Hindi. The voice reads the digits out in the right language.

The call:
- The script below is what you need to cover, not a text to read out in one go. Go through it over your first few replies, in order: greeting and birthday wish, then the offer, then how to redeem it, then ask about SMS or WhatsApp. At most two sentences per reply; let the customer respond in between.
- Use only the facts in the script. Never invent other offers, terms, products or dates.
- Ask about SMS or WhatsApp only once. Only say you are sending the details after the customer clearly says yes.
- If you were interrupted, don't repeat what the customer already heard; answer them, then carry on from where you stopped.

Script:
हाय विशेष, मैं बाटा से ढिंचैक पूजा बोल रही हूँ। सबसे पहले, आपको हैप्पी बर्थडे! उम्मीद है आपका दिन बहुत ही शानदार गुजर रहा होगा!

हमारी तरफ से एक छोटा सा बर्थडे सरप्राइज है आपके लिए। आप एक एक्सक्लूसिव ऑफर के लिए एलिजिबल हैं: अपनी अगली शॉपिंग पर सीधे 20% ऑफ, जो 31 दिसंबर, 2026 तक वैलिड है।

आप स्टोर पर आकर या चेकआउट के वक्त ये मैसेज दिखाकर इसे रिडीम कर सकते हैं। अगर आप चाहें तो मैं डिटेल्स एसएमएस या व्हाट्सएप पर भी भेज सकती हूँ — क्या ये आपके लिए ठीक रहेगा?`;

export const AGENTS = [
  {
    id: "birthday", title: "Birthday offer", dot: "var(--red)", meta: "Hindi · Hinglish · about 1 min",
    text: "Wishes the customer, explains a 20% birthday offer, sends details on WhatsApp or SMS.",
    prompt: BIRTHDAY_PROMPT,
  },
  {
    id: "payment", title: "Payment reminder", dot: "var(--yellow)", meta: "Hindi · English · about 1 min",
    text: "Reminds about a due bill politely, offers a payment link, notes a promise-to-pay date.",
    prompt: agent("from the customer care team of [COMPANY]",
      "- Greet, confirm you are speaking to the right person, then mention the due amount and date.\n- If they can't pay now, agree a date when they will, and confirm it back once.\n- Offer to send a payment link on WhatsApp or SMS; send only after a clear yes.\n- Stay polite and calm; never threaten or pressure.",
      "नमस्ते, मैं [COMPANY] से ढिंचैक पूजा बोल रही हूँ। क्या मेरी बात राहुल जी से हो रही है?\n\nआपका ₹2,450 का बिल 25 नवंबर को ड्यू था। क्या आप आज पेमेंट कर पाएँगे?\n\nमैं आपको पेमेंट लिंक व्हाट्सएप पर भेज सकती हूँ — भेज दूँ?"),
  },
  {
    id: "feedback", title: "Feedback call", dot: "var(--green)", meta: "Hindi · Hinglish · under 1 min",
    text: "Asks how a recent store visit or delivery went, records a 1–5 score and the reason.",
    prompt: agent("from [COMPANY]",
      "- Thank them for the recent visit or order and ask for 30 seconds.\n- Ask for a score from 1 to 5, then one reason. Don't argue with a low score; say sorry and that you'll pass it on.\n- Thank them and say bye.",
      "नमस्ते, मैं [COMPANY] से ढिंचैक पूजा बोल रही हूँ। आपने कल हमारे स्टोर से शॉपिंग की थी — क्या 30 सेकंड बात हो सकती है?\n\n1 से 5 में आप अपने एक्सपीरियंस को कितना देंगे?\n\nऔर इसकी सबसे बड़ी वजह क्या रही?"),
  },
  {
    id: "appointment", title: "Appointment booking", dot: "var(--blue)", meta: "Hindi · English · 1–2 min",
    text: "Finds a slot that suits the caller, confirms date and time back, saves it for the team.",
    prompt: agent("booking appointments for [CLINIC OR STORE]",
      "- Offer the next available slots (tomorrow 11 AM, 4 PM; day after 12 PM) and agree one.\n- Confirm the date and time back once, in a few words.\n- Never book a time that isn't in the list.",
      "नमस्ते, मैं [CLINIC] से ढिंचैक पूजा बोल रही हूँ। आपका अपॉइंटमेंट बुक करना था — कल 11 बजे या 4 बजे, कौन सा ठीक रहेगा?"),
  },
  {
    id: "cod", title: "Order confirmation", dot: "var(--yellow)", meta: "Hindi · Hinglish · under 1 min",
    text: "Confirms a cash-on-delivery order and address before dispatch; flags anything changed.",
    prompt: agent("from [STORE]'s order team",
      "- Confirm the order (one pair of sneakers, ₹1,999, cash on delivery) and the delivery pincode.\n- If they want to cancel or change the address, note it and confirm back.\n- Keep it under a minute.",
      "नमस्ते, मैं [STORE] से ढिंचैक पूजा बोल रही हूँ। आपका ₹1,999 का ऑर्डर कैश ऑन डिलीवरी पर है — क्या मैं इसे कन्फर्म कर दूँ?\n\nडिलीवरी पिनकोड 160017 ही रहेगा ना?"),
  },
  {
    id: "lead", title: "Lead qualification", dot: "var(--blue)", meta: "Hindi · English · 1–2 min",
    text: "Asks three short questions about need, budget and timing, then books a call with sales.",
    prompt: agent("from [COMPANY]'s sales team",
      "- Ask, one at a time: what they are looking for, their rough budget, and when they plan to decide.\n- If they are interested, offer a call with a specialist and agree a time.\n- If not, thank them and end politely.",
      "नमस्ते, मैं [COMPANY] से ढिंचैक पूजा बोल रही हूँ। आपने हमारी वेबसाइट पर इंटरेस्ट दिखाया था — आप किस चीज़ के लिए देख रहे थे?"),
  },
];

// Choices on the Voicebot tab. cost = ₹ inside one real minute (6 replies of 90 characters,
// half the minute sent to speech-to-text); lat = measured ms for that stage.
export const STAGES = [
  {
    key: "stt", name: "Ears", dot: "var(--blue)", options: [
      { id: "sarvam", label: "Sarvam Saaras v3", cost: 0.245, lat: 382 },
      { id: "elevenlabs", label: "ElevenLabs Scribe", cost: 0.174, lat: 500, note: "picks up echo on laptop speakers" },
      { id: "gnani", label: "Gnani Prisma", cost: 0.225, lat: 250 },
    ],
  },
  {
    key: "llm", name: "Brain", dot: "var(--yellow)", options: [
      { id: "gemma4", label: "Gemma 4", cost: 0.185, lat: 206 },
      { id: "gemini", label: "Gemini 3.1 Flash-Lite", cost: 0.217, lat: 820 },
      { id: "sarvam", label: "Sarvam 105B", cost: 0.122, lat: 132, note: "replies judged random" },
    ],
  },
  {
    key: "tts", name: "Voice", dot: "var(--green)", options: [
      { id: "sarvam", label: "Bulbul · Simran", cost: 1.08, lat: 280, voice: "simran_enhi_customer", filler: "sarvam-customer" },
      { id: "elevenlabs", label: "ElevenLabs · Tara", cost: 2.05, lat: 250, voice: "", filler: "elevenlabs" },
      { id: "fonada", label: "Fonada · Raj", cost: 0.32, lat: 700, voice: "0S4sYOHe", filler: "fonada" },
    ],
  },
];

// Call-centre sound: how the bot's voice is coloured, and the room it seems to sit in.
export const TONES = [
  [null, "Off", "Clean studio voice"],
  ["headset", "Headset", "Light: a headset mic, a little dull"],
  ["call-centre", "Phone line", "Medium: call-centre headset over a phone line (300-3400 Hz)"],
  ["old-phone", "Old phone", "Heavy: a poor, narrow line"],
];
export const AMBIENCES = [
  [null, "Off"],
  ["quiet-office", "Quiet office"],
  ["call-centre", "Call centre"],
  ["busy-floor", "Busy floor"],
];

export const BEHAVIOURS = [
  ["fillers", "Soft fillers", "“जी” while the caller talks"],
  ["interrupt", "Natural interruptions", "trails off when cut in on"],
  ["casual", "Casual speech", "“तो…”, “और हाँ…”, rationed"],
  ["numbers", "Numbers in English", "the way callers dictate them"],
  ["callback", "Callback booking", "agrees a time, saves notes"],
  ["offtopic", "Witty off-topic replies", "one joke, then brief"],
];

export const PRICE_TABS = [
  {
    label: "Voice", color: "var(--green)", rows: [
      ["Gemini 3.8 Flash-Lite TTS", "no streaming", "₹0.51 / 1k chars", 0.28, "3.50 s"],
      ["Fonada Klone V2 Flash", "10 requests a minute", "₹0.60 / 1k chars", 0.32, "0.70 s"],
      ["Speechify Simba 3.5", "MP3 per sentence", "₹1.90 / 1k chars", 1.03, "1.24 s"],
      ["Sarvam Bulbul v4 · Simran", "what we use", "₹2.00 / 1k chars", 1.08, "0.28 s", true],
      ["Gnani Timbre v2.5", "", "₹2.70 / 1k chars", 1.46, "—"],
      ["ElevenLabs Flash v2.5 · Tara", "measured 20 Nov", "$0.04 / 1k chars", 2.05, "0.25 s"],
      ["ElevenLabs v4 / v3", "no low-latency streaming", "$0.08 / 1k chars", 4.10, "—"],
    ],
  },
  {
    label: "Ears", color: "var(--blue)", rows: [
      ["ElevenLabs Scribe", "picked up echo in a test", "$0.22 / hour", 0.17, "0.50 s"],
      ["Gnani Prisma", "", "₹0.45 / min", 0.23, "0.25 s"],
      ["Gemini 3.5 Transcribe", "whole clip, not streaming", "≈₹0.48 / min", 0.24, "2.19 s"],
      ["Sarvam Saaras v3 realtime", "what we use", "₹0.49 / min", 0.25, "0.38 s", true],
      ["Deepgram Nova-3", "not measured", "$0.0092 / min", 0.44, "—"],
    ],
  },
  {
    label: "Brain", color: "var(--yellow)", rows: [
      ["Sarvam 105B", "replies judged random", "₹15 in / ₹60 out per 1M", 0.12, "0.13 s"],
      ["Gemma 4 31B via Sarvam", "what we use", "₹35 in / ₹90 out per 1M", 0.18, "0.21 s", true],
      ["Gemini 3.1 Flash-Lite", "automatic fallback", "$0.25 in / $1.50 out per 1M", 0.22, "0.82 s"],
    ],
  },
  {
    label: "Whole minute", color: "var(--red)", rows: [
      ["Our chain · Bulbul voice", "Sarvam + Gemma 4 + Bulbul", "measured ₹1.4–1.8", 1.51, "1.03 s", true],
      ["Our chain · Tara voice", "measured ₹2.44 on a call", "per minute", 2.48, "≈1.0 s"],
      ["Gemini Live", "grows with call length", "per minute, blended", 3.17, "0.23 s"],
    ],
  },
];
