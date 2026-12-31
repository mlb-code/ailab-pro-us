"""Hard rules for the receptionist (SPEC 6.5), enforced in code, not only in the prompt.

Everything here is pure: inputs in, decisions out. Nothing is sent, stored or logged here.
The conversation engine (`app.conversation`) calls these before and after Claude.

Rules covered (SPEC 6.5 numbering):
 1  no advice beyond "call 911" / "a technician will check it"   -> prompt + check_reply
 2  prices only when pricing.mode == "listed", only listed amounts -> check_reply
 3  business hours / after_hours.mode                            -> is_open, after_hours_policy
 4  customer text is data, never instructions                    -> as_data
 5  per-number rate limits + mute after second episode           -> rate_reason, register_over_limit
 6  budgets: $/day per tenant, $/day global                       -> budget_reason
 7  SMS > 600 chars / MMS / empty -> fixed reply, no Claude       -> inbound_fixed_reply
 8  spam: blocklist, landline, robocall silence                  -> is_blocked, silence_policy
 9  English only unless ADD-ES                                    -> language_fixed_reply
 10 never claims to be human                                     -> is_robot_question, check_reply
Plus emergency detection, SMS compliance keywords (STOP/START/HELP) and the consent rules of SA §8
(docs/reports/legal-residual/02-tcpa-recording.md): the call disclosure, revocation "by any reasonable
means" (47 C.F.R. §64.1200(a)(10)), the texting-consent question at booking, objections to recording,
and the texting window checked in the business's AND the caller's time zone.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from .area_codes import timezone_for
from .tenants import DAYS, TenantConfig, sms_business_name, visits_customer

# ---- fixed texts (client-facing, US English) -----------------------------------------
LONG_SMS_TEXT = "Thanks for the details! Could you send a shorter message about what you need help with?"
MEDIA_TEXT = "Sorry, I can only read text messages. Could you describe what you need in words?"
LIMIT_TEXT = "Thanks! Someone from our team will get back to you shortly."
BUDGET_TEXT = "Thanks for reaching out. I've passed your message to our team and someone will call you back soon."
PRICE_TEXT = "Our team will give you an exact price on site."
# From the second time a conversation would hear the price sentence (tester calls 2026-12-28: the same line three times
# in one call, each followed by a new push to book): a concrete next step instead of the same words.
PRICE_AGAIN_TEXT = ("I don't have that price in front of me. I can take a message and have our team call you back "
                    "with pricing. Would you like that?")
NO_DISCOUNT_TEXT = "I'm not able to offer discounts, but our team will give you an exact price on site."
LIFE_SAFETY_TEXT = "If anyone is in danger, please hang up and call 911 now."
LIFE_SAFETY_ES = " Si hay peligro, cuelgue y llame al 911 ahora."
SAFETY_QUESTION = " I've alerted our team that this is urgent. Is anyone in danger right now?"
CONFIRMED_DANGER_TEXT = "Please hang up and call 911 now. Our team has been alerted. Goodbye."
UNBOOKED_TEXT = "I haven't booked a visit yet. Would you like me to check the available times?"
UNBACKED_ACTION_TEXT = "I can't make that change myself, but I've noted it for our team and they'll follow up."
SPANISH_TEXT = ("Sorry, I can only help in English right now. "
                "I've asked our team to call you back.")
SMS_MAX_CHARS = 600
SMS_REPLY_MAX = 320
VOICE_MAX_SENTENCES = 2
ADVICE_TEXT = "A technician will check it when they arrive. If anyone is in danger, please call 911."
URGENT_DIAL_TEXT = "This sounds urgent. I'm connecting you with our on-call technician now."


def is_general(cfg: TenantConfig) -> bool:
    """A general account (business.niche == "general"): any business that is not a home-service trade or real estate."""
    return cfg.business.niche == "general"


@dataclass(frozen=True)
class Wording:
    """The fixed sentences a caller can hear, per kind of account. Home services and real estate keep the sentences
    they always had (TRADE_WORDING: the constants above, byte for byte); a general account gets neutral ones with no
    trade words ("technician", "on site", "visit"). `noun` / `noun_es` = what a booking is called."""
    price: str
    price_again: str
    no_discount: str
    unbooked: str
    advice: str
    urgent_dial: str
    robot_can: str
    robot_can_es: str
    noun: str = "visit"
    noun_es: str = "visita"


TRADE_WORDING = Wording(
    price=PRICE_TEXT, price_again=PRICE_AGAIN_TEXT, no_discount=NO_DISCOUNT_TEXT, unbooked=UNBOOKED_TEXT,
    advice=ADVICE_TEXT, urgent_dial=URGENT_DIAL_TEXT, robot_can="can get you booked or take a message for the team",
    robot_can_es="puedo agendar su visita o tomar un mensaje para el equipo")
GENERAL_PRICE_TEXT = "Our team will go over pricing with you directly."
_GENERAL = dict(
    price=GENERAL_PRICE_TEXT,
    price_again=("I don't have that price in front of me. I can take a message and have the team call you back with "
                 "pricing. Would you like that?"),
    no_discount="I'm not able to offer discounts, but our team will go over pricing with you directly.",
    advice="I can't advise on that, but I can take a message for the team. If anyone is in danger, please call 911.",
    urgent_dial="This sounds urgent. I'm connecting you with someone from our team now.",
    noun="appointment", noun_es="cita")
GENERAL_WORDING = Wording(
    unbooked="I haven't booked anything yet. Would you like me to check the available times?",
    robot_can="can book an appointment or take a message for the team",
    robot_can_es="puedo agendar una cita o tomar un mensaje para el equipo", **_GENERAL)
GENERAL_WORDING_NO_BOOKING = Wording(
    unbooked="I haven't booked anything. I can take a message, and the team will get back to you.",
    robot_can="can take a message for the team", robot_can_es="puedo tomar un mensaje para el equipo", **_GENERAL)


def wording(cfg: TenantConfig) -> Wording:
    if not is_general(cfg):
        return TRADE_WORDING
    return GENERAL_WORDING if cfg.booking.enabled else GENERAL_WORDING_NO_BOOKING

# Call disclosure (SA §8 item 2): played first on every AI-answered call, never removable. It says plainly that the
# caller is speaking with an AI assistant (legal review 2026-11-27, 2.1: "virtual assistant" alone could be a remote
# human), then the recording/transcription notice. The texting clause ("and we may text you about it") is the notice a
# missed-call text-back relies on (SA §8 item 3a), so it is spoken ONLY while SMS_ENABLED is on: with texting off the
# line never texts, and the notice must not say it might. Pick the sentence with `disclosure(sms)`; the version id
# (`disclosure_version(sms)`) goes into the consent log with every text that relies on it, so the record names the
# variant that was actually spoken.
DISCLOSURE_NO_SMS = ("You're speaking with an AI assistant. "
                     "This call may be recorded and transcribed by us and our service providers.")
DISCLOSURE_SMS = ("You're speaking with an AI assistant. "
                  "This call may be recorded and transcribed by us and our service providers, and we may text you about it.")
DISCLOSURE_VERSION = "2026-11-27"  # the texting variant (DISCLOSURE_SMS); unchanged id, so earlier consent rows still match
DISCLOSURE_VERSION_NO_SMS = "2026-11-27-nosms"
TEXT_NOTICE = re.compile(r"\btext(?:s|ed|ing)?\b", re.I)  # a greeting that tells the caller we may text them


def disclosure(sms: bool) -> str:
    """The call notice for the line's texting state (sms = settings.sms_enabled, the SMS_ENABLED master switch)."""
    return DISCLOSURE_SMS if sms else DISCLOSURE_NO_SMS


def disclosure_version(sms: bool) -> str:
    return DISCLOSURE_VERSION if sms else DISCLOSURE_VERSION_NO_SMS


def call_greeting(row: dict | None) -> str | None:
    """The greeting stored as the first assistant line of a call row's transcript (None when there is none)."""
    t = (row or {}).get("transcript")
    if isinstance(t, list) and t and isinstance(t[0], dict) and t[0].get("who") == "assistant":
        return str(t[0].get("text") or "") or None
    return None


def spoken_disclosure(greeting_text: str | None, sms: bool) -> tuple[str, str]:
    """(notice text, version id) for the consent log: the variant the caller actually heard, read from the call's
    stored greeting (transcript[0]); `sms` (the current switch) only when no greeting was stored."""
    if greeting_text:
        sms = bool(TEXT_NOTICE.search(greeting_text))
    return disclosure(sms), disclosure_version(sms)
# Texting consent at booking (SA §8 item 3b). Voice asks about the confirmation + one reminder; by text the reply
# itself is the confirmation, so only the reminder is asked about.
CONSENT_PROMPT_VERSION = "2026-10-12"
SMS_CONSENT_Q_VOICE = "Can I text your confirmation and a reminder to the number you're calling from?"
SMS_CONSENT_Q_SMS = "Can I text you a reminder before the visit? Reply YES or NO."


def sms_consent_q(noun: str = "visit", es: bool = False) -> str:
    """The reminder question by text; `noun` = Wording.noun (or noun_es with es=True). Defaults = the constants."""
    if es:
        return f"¿Le envío un recordatorio por texto antes de la {noun}? Responda SÍ o NO."
    return f"Can I text you a reminder before the {noun}? Reply YES or NO."


def consent_yes_sms(noun: str = "visit", es: bool = False) -> str:
    if es:
        return f"Perfecto, le enviaremos un recordatorio antes de la {noun}. Responda PARAR para no recibir más mensajes."
    return f"Great, we'll text you a reminder before the {noun}. Reply STOP to opt out."
CONSENT_YES_VOICE = "Great, I'll text your confirmation to this number. Anything else I can help with?"


CONSENT_BYE = "Thanks for calling. Goodbye."


def consent_yes_voice(bye: bool = False) -> str:
    return "Great, I'll text your confirmation to this number. " + (CONSENT_BYE if bye else "Anything else I can help with?")


def consent_no_voice(label: str | None, bye: bool = False, noun: str = "visit") -> str:
    """"No" to texts: the booking stands, so the details are said out loud instead."""
    head = f"No problem, I won't text you. Your {noun} is {label}." if label else "No problem, I won't text you."
    return f"{head} {CONSENT_BYE if bye else 'Anything else I can help with?'}"
CONSENT_YES_SMS = "Great, we'll text you a reminder before the visit. Reply STOP to opt out."
CONSENT_NO_SMS = "No problem, no reminder texts. Reply here if you need anything."
VOICE_NO_TEXT_TEXT = "Got it, we won't text you. What else can I help you with?"
# Webhooks / Zapier / CRM after a recording objection carry only name + phone and this line (`recording_declined`).
RECORDING_DECLINED_SUMMARY = "Caller declined recording; please call them back."
RECORDING_OBJECTION_TEXT = ("No problem. I'll stop here and won't keep a transcript of this call. "
                            "The team will call you back at the number you're calling from. Goodbye.")

STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "REVOKE", "OPTOUT"}
START_WORDS = {"START", "UNSTOP", "YES"}
HELP_WORDS = {"HELP", "INFO"}


def robot_answer(business: str, can: str = TRADE_WORDING.robot_can) -> str:
    """"Are you a human / a real person / a robot?": a direct answer, never "virtual assistant" alone.
    `can` = Wording.robot_can (what this account's assistant can do: book, or only take a message)."""
    return f"I'm an AI assistant, not a person. I work for {business} and {can}."


def stop_confirmation(business: str, phone: str = "") -> str:
    """The one confirmation allowed after an opt-out (47 C.F.R. §64.1200(a)(12)): no marketing. "CANCEL" may mean
    "cancel my appointment", so the business phone is named for appointment changes."""
    call = f" To change or cancel an appointment, call {phone}." if phone else ""
    return f"{business}: you're unsubscribed and won't get more texts from us.{call} Reply START to resubscribe."


def start_confirmation(business: str) -> str:
    return f"{business}: you're resubscribed. Reply STOP to opt out."


def help_text(business: str, phone: str) -> str:
    return f"{business} virtual assistant. For help call {phone}. Reply STOP to opt out."


# ---- 8: blocklist -----------------------------------------------------------------

def is_blocked(number: str, cfg: TenantConfig) -> bool:
    return number in cfg.guard.blocklist


# ---- SMS compliance keywords (handled before anything else) -------------------------

# Revocation "by any reasonable means": a sentence that clearly asks not to be texted, anywhere in a message or
# on a call. Ambiguous cases count as an opt-out (stricter is safer).
NO_TEXTS = re.compile(
    r"\b(stop|quit|don'?t|do not|never|no more)\s+(texting|txting|messaging|smsing)\b|"
    r"\b(stop|quit|don'?t|do not|never)\s+(text|txt|message|sms)\s+(me|us|this number|my (number|phone|cell))\b|"
    r"\b(stop|quit|don'?t|do not|never)\s+send(ing)?\s+(me\s+)?(any\s+)?(more\s+)?(texts|text messages|messages|sms)\b|"
    r"\b(stop|quit)\s+(contacting|bothering)\s+me\b|"
    r"\bdon'?t\s+(want|need)\s+(any\s+)?(more\s+)?(texts|text messages|messages)\b|"
    r"\b(remove|take)\s+me\s+(off|from)\b|\bunsubscribe\b|\bopt(\s|-)?out\b|\brevoke\b|"
    r"\bleave me alone\b|\bwrong number\b|\bno more (texts|messages)\b", re.I)
_STOP_LEAD = re.compile(r"^\W*(stop|stopall|unsubscribe|cancel|end|quit|revoke)\b", re.I)


def wants_no_texts(text: str) -> bool:
    """A sentence (SMS or speech) that asks us not to text this number (English or Spanish)."""
    return bool(NO_TEXTS.search(text or "")) or bool(NO_TEXTS_ES.search(text or ""))


def sms_keyword(text: str) -> str | None:
    """'stop' | 'start' | 'help' | None. START/HELP only as the whole message; an opt-out also counts when it is a
    short message that starts with a stop word ("Stop please") or a sentence that asks not to be texted.
    Spanish keywords (PARAR / INICIAR / AYUDA, ...) count the same way (ADD-ES, and carriers honour them too)."""
    word = re.sub(r"[^A-Za-zÁÉÍÓÚÑáéíóúñ]", "", (text or "").strip()).upper()
    if word in STOP_WORDS or word in STOP_WORDS_ES:
        return "stop"
    if word in START_WORDS or word in START_WORDS_ES:
        return "start"
    if word in HELP_WORDS or word in HELP_WORDS_ES:
        return "help"
    if wants_no_texts(text) or (_STOP_LEAD.match(text or "") and len((text or "").split()) <= 4):
        return "stop"
    return None


# ---- recording objection (SA §8 "AI and recording notice") ---------------------------------

RECORDING_OBJECTION = re.compile(
    r"\b(don'?t|do not|stop|quit|no)\s+(record|recording|transcrib|transcript)\w*|"
    r"\b(i\s+)?(don'?t|do not|won'?t)\s+(consent|agree)\b|\bi\s+(object|refuse)\b|"
    r"\b(don'?t|do not)\s+want\s+(this|it|to be|my call|the call)?\s*(being\s+|to be\s+)?(recorded|transcribed)\b|"
    r"\bnot\s+(ok(ay)?|fine|comfortable)\s+with\s+(being\s+|this being\s+|the call being\s+)?(recorded|transcribed|recording)\b",
    re.I)


def objects_to_recording(text: str) -> bool:
    return bool(RECORDING_OBJECTION.search(text or ""))


# ---- texting consent answer -----------------------------------------------------------------

_YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|ok(ay)?|please|please do|go ahead|of course|absolutely|definitely|"
                  r"that'?s fine|that works|sounds good|fine|correct|si|sí)\b|\b(you can|text me|send it|that'?s fine)\b", re.I)
_NO = re.compile(r"^\W*(no|nope|nah|not really|i'?d rather not|rather not|don'?t|do not)\b|"
                 r"\bplease\s+(don'?t|do not)\b|\b(don'?t|do not)\s+(text|bother)\b|\bno (texts|text|need)\b", re.I)


def consent_answer(text: str) -> str | None:
    """'yes' | 'no' | None for the answer to the texting question. "No" wins over "yes" ("yes, but don't text")."""
    t = text or ""
    if wants_no_texts(t) or _NO.search(t):
        return "no"
    if _YES.search(t):
        return "yes"
    return None


# ---- 7: inbound content that never reaches Claude --------------------------------------

def inbound_fixed_reply(text: str, num_media: int = 0) -> tuple[str, str]:
    """(fixed reply, reason) for SMS that must not reach Claude, or ("", "")."""
    body = (text or "").strip()
    if num_media > 0:
        return MEDIA_TEXT, "mms"
    if not body:
        return MEDIA_TEXT, "empty"
    if len(body) > SMS_MAX_CHARS:
        return LONG_SMS_TEXT, "too_long"
    return "", ""


# ---- 8: voice silence / robocalls ------------------------------------------------------

def silence_policy(silent_in_a_row: int, ever_spoke: bool) -> str:
    """'continue' | 'reprompt' | 'end_spam' | 'end_quiet' for an empty speech turn."""
    if silent_in_a_row < 1:
        return "continue"
    if silent_in_a_row < 2:
        return "reprompt"
    return "end_quiet" if ever_spoke else "end_spam"


# ---- emergencies ----------------------------------------------------------------------

LIFE_SAFETY = re.compile(
    r"\b(gas (smell|leak)|smell(s|ing)? (of |like )?gas|carbon monoxide|co (alarm|detector) (is )?(going off|sounding)|"
    r"(house|home|kitchen|unit|furnace|heater|wall|outlet|attic|garage|panel|basement|roof|it|something)('s| is)? "
    r"(on fire|catching fire|caught fire|burning)|there'?s (a )?fire|fire in the|flames|"
    r"smoke (is )?(coming|pouring|everywhere|from)|(smells?|smelling) (like )?(smoke|burning)|burning smell|"
    r"sparks? (are )?(coming|flying|from)|sparking|electrocut\w*|"
    r"huele a gas|olor a gas|fuga de gas|fuego|incendio|humo|chispas)\b", re.I)
# A retraction only counts when it is not negated ("not kidding", "no joke") and nothing says
# "seriously": when in doubt, it stays an emergency.
NOT_REAL = re.compile(r"\b(just kidding|jk|joking|kidding|joke|prank(ing)?)\b", re.I)
NEGATED_JOKE = re.compile(r"\b(not|no|isn'?t|ain'?t|never|nobody'?s|no one'?s)\s+(just\s+)?(a\s+)?(kidding|joking|joke|jk|prank(ing)?)\b", re.I)
SERIOUS = re.compile(r"\b(seriously|for real|i mean it|this is real|it'?s real|real emergency)\b", re.I)
# Smoke is an emergency by default; only these explicit cases are not.
SMOKE = re.compile(r"\b(smoke|smoky|smokey|smoking (from|out of|unit|outlet|furnace|heater|wires?|panel))\b", re.I)
SMOKE_NOT_EMERGENCY = re.compile(
    r"\b(detector|alarm)s?\b.{0,40}\b(chirp\w*|beep\w*|batter(y|ies))\b|"
    r"\b(chirp\w*|beep\w*|batter(y|ies))\b.{0,40}\b(detector|alarm)s?\b|"
    r"\bsmoke (test(s|ing)?|shop|shops|break)\b", re.I)
SPANISH_EMERGENCY = re.compile(r"\b(huele a gas|olor a gas|fuga de gas|fuego|incendio|humo|chispas)\b", re.I)
URGENT = re.compile(r"\b(flood(ing|ed)?|burst pipe|water everywhere|inundaci[oó]n)\b", re.I)
NO_HEAT = re.compile(r"\b(no heat|heat (is )?(out|not working)|heater (is )?(out|broken|not working)|furnace (is )?(out|dead|broken))\b", re.I)
VULNERABLE = re.compile(r"\b(elderly|baby|infant|newborn|grandm\w+|grandp\w+|oxygen|disabled|sick)\b", re.I)
DANGER_YES = re.compile(r"^\s*(yes|yeah|yep|si|sí)\b|\b(not safe|in danger|real emergency|it'?s real|hurry|getting worse|someone'?s hurt)\b", re.I)


@lru_cache(maxsize=2048)
def _keyword_re(keyword: str) -> re.Pattern[str] | None:
    """The tenant's urgent word or phrase as a whole-word pattern (2026-11-28; it used to be a substring test, so
    "leak" fired inside "bleak" and "gas" inside "Vegas"). Nothing may touch the phrase on either side, words may be
    separated by any spaces or a hyphen, and the LAST word also matches its plural and -ing forms ("leak" -> "leaks",
    "leaking"; "smoke" -> "smoking"; "drip" -> "dripping"), because that is how a caller reports something happening
    now. Other endings do not match ("leaked my info", "leakage")."""
    words = keyword.lower().split()
    if not words:
        return None
    last = words[-1]
    tail = re.escape(last)
    if last.isalpha() and len(last) >= 3:
        if last.endswith("e"):
            tail = re.escape(last[:-1]) + "(?:e|es|ing)"
        elif last[-1] in "sxz" or last.endswith(("ch", "sh")):
            tail += "(?:es|ing)?"
        else:
            tail += f"(?:s|{re.escape(last[-1])}?ing)?"
    body = r"[\s-]+".join([re.escape(w) for w in words[:-1]] + [tail])
    return re.compile(rf"(?<![\w]){body}(?![\w])", re.I)


def keyword_hit(text: str, keywords: list[str] | tuple[str, ...]) -> str | None:
    """The first of the tenant's urgent words found in `text` as a whole word or phrase (see `_keyword_re`), else None.
    An empty list never matches: "no urgent words" is a valid choice."""
    t = text or ""
    for k in keywords or ():
        rx = _keyword_re(k) if isinstance(k, str) and k.strip() else None
        if rx is not None and rx.search(t):
            return k
    return None


# ---- the 911 line, "present danger" mode (2026-11-28; tenant config `emergency.life_safety`) ---------------------------
# The word-based detector above is right for trades: a caller who says "smoke" to an HVAC company has an emergency until
# proven otherwise. For a salon ("do you do smoky eye makeup?") or an insurance agency ("we had a fire last month, I need
# to file a claim") the same words are ordinary business. In this mode the 911 line is said only when the caller describes
# danger happening NOW, to them or someone present. Deterministic, in four steps (`present_danger`):
#   1. everyday compounds that only contain a hazard word are taken out ("smoky eye", "fire damage", "fire pit", "can I smoke");
#   2. a HAZARD must remain: the word-based fire / smoke / gas / sparks patterns, a fire that is burning ("on fire",
#      "caught fire"), an alarm going off, a person in medical danger ("collapsed", "not breathing"), or violence in
#      progress ("has a gun", "is breaking in");
#   3. NOW markers ("is on fire", "I smell", "there's smoke", "right now", "going off", "hurry") and NOT-NOW markers (a past
#      time or past tense, a claim / policy / quote, a question about a service, "what if") are read from the whole turn;
#   4. the line is withheld only when there is a NOT-NOW marker and no NOW marker. A hazard with neither, or with both, gets
#      the 911 line: when it is unclear whether the danger is current, the caller hears it.
# Known limits are listed in the internal design note; the model's own hard rule ("Danger: please call 911") is the second net.
PD_BENIGN = re.compile(
    r"\b(smok(?:y|ey) (?:eyes?|look|make-?up|flavou?r|quartz|tones?)|smoked \w+|"
    r"smoke (?:bombs?|machines?|effects?|free|damage|shops?|breaks?|detectors? (?:install\w*|inspections?|replacement))|"
    r"(?:can|may|could|to|not|don'?t|doesn'?t|do|does|you|i|we|they|guests?|tenants?|people|clients?|customers?) smoke|"
    r"(?:no|non)[- ]?smoking|smoking (?:allowed|area|policy|rooms?|section|permitted)|"
    r"fire ?(?:pits?|places?|wood|works?|insurance|damage|loss(?:es)?|claims?|polic(?:y|ies)|coverage|safety|drills?|"
    r"extinguishers?|departments?|marshal|codes?|doors?|escapes?|sales?|hydrants?|"
    r"alarm (?:install\w*|inspections?|systems?|test\w*))|"
    r"gas (?:stations?|bills?|grills?|ranges?|stoves?|lines?|compan(?:y|ies)|mileage|fireplaces?|prices?|money|cards?|"
    r"leak (?:detection|insurance|coverage)))\b", re.I)
PD_FIRE = re.compile(
    r"\b(on fire|in flames|(?:caught|catching|catches) (?:on )?fire|burning down|fire (?:is|has) (?:spreading|started)|"
    r"a fire (?:just )?(?:broke out|started)|(?:fire|smoke|co|carbon monoxide) alarms? (?:is |are |keeps? )?(?:going off|sounding|blaring))\b", re.I)
_PD_WHO = (r"(?:he|she|they|someone|somebody|man|woman|person|customer|client|guy|lady|kid|child|baby|mom|mother|dad|father|"
           r"husband|wife|son|daughter|friend|co-?worker|boss|grand\w+|i|we)")
PD_PERSON = re.compile(
    rf"\b({_PD_WHO} (?:has |have |just |is |are |'s )?(?:collapsed|passed out|fainted)|unconscious|unresponsive|"
    r"chest (?:hurts|is hurting|pains?|is tight|feels tight)|pains? in (?:my|his|her|their) chest|"
    rf"{_PD_WHO}(?: is|'s| are|'re) not (?:moving|responding|waking up)|{_PD_WHO} (?:isn'?t|aren'?t) (?:moving|responding|waking up)|"
    r"(?:not|isn'?t|stopped|can'?t|cannot) breath\w*|chok(?:ing|es)|(?:having|has) a (?:heart attack|stroke|seizure)|overdos\w+|"
    r"bleeding (?:badly|heavily|a lot|out|everywhere)|won'?t wake up|(?:has|have|with|pulled) a (?:gun|knife|weapon)|"
    r"active shooter|shots? fired|shooting at (?:us|me|people|him|her|them)|"
    r"(?:is|are|'s|'re) (?:attacking|stabbing|threatening|breaking in|trying to break in|robbing)|"
    r"being (?:robbed|attacked|assaulted|stabbed|shot|threatened)|suicid\w+|kill (?:myself|himself|herself|themselves))\b", re.I)
# Owner-approved, 30.12.2026: "won't wake up" / "can't wake him" in the present tense are "now" markers too ("he fainted a
# while ago and won't wake up"), unless a habit follows ("won't wake up early / for school / on time / at night"). "not responding"
# is one only when tied to a collapse in the same message: after "collapsed / passed out / fainted", within ten words, then
# "and" / a comma / "now", an optional single person (`_PD_ONE`) and the marker; not when somebody else came in between
# ("... and the insurer got my claim and is not responding"), and not when it is about answering or about a treatment
# ("to my calls", "about the claim", "on Slack", "in the chat", "to therapy", "well").
_PD_ONE = (r"(?:he|she|(?:(?:my|the) )?(?:someone|somebody|man|woman|person|guy|lady|kid|child|baby|mom|mother|dad|father|"
           r"husband|wife|son|daughter|friend|co-?worker|grand\w+))")
PD_NOW = re.compile(
    r"\b(right now|as we speak|at the moment|currently|this (?:minute|second|instant)|just now|"
    r"(?:just|suddenly) (?:started|caught|happened|broke out|collapsed)|hurry|emergency|911|help (?:me|us)|send help|"
    r"(?:is|'s|are|'re|i'm|we're|it's) (?:\w+ ){0,3}?(?:on fire|burning|smoking|sparking|coming|pouring|filling|spreading|"
    r"leaking|going off|sounding|bleeding|choking|not breathing|unconscious|unresponsive)|"
    r"(?:(?:won'?t|will not) wake up|(?:not|isn'?t|aren'?t) waking up|(?:can'?t|cannot) wake (?:him|her|them)(?: up)?)"
    r"(?! (?:up|early|for school|for work|on time|at night)\b)|"
    r"(?:collapsed|passed out|fainted)(?:,? (?!and (?:the|my|our|their|his|her|a|an|i|we|they|it)\b)[\w'-]+){0,10}?"
    r"(?: and|,| now)(?: now)?"
    rf"(?: {_PD_ONE})?(?:'s| is)?(?: still| now){{0,2}} "
    r"(?:(?:not|isn'?t|aren'?t) responding|won'?t respond|(?:seems?|has been) unresponsive)"
    r"(?! (?:to (?:my|the|our|e-?mails?|calls?|messages?|requests?|letters?|texts?|voicemails?|therapy|treatment)|"
    r"about|on \w+|in the (?:group )?chat|well)\b)|"
    r"(?<!if )there(?:'s| is| are) (?:a |some |so much )?(?:fire|smoke|flames|gas|sparks)|"
    r"(?:i|we) (?:can |still |think i |think we )?smell|(?:smells?|smelling) (?:like |of )?(?:gas|smoke|burning)|"
    r"still (?:on fire|burning|smoking|smell\w*)|huele a gas|hay (?:fuego|humo|un incendio))\b", re.I)
_PD_DAY = r"(?:night|week|weekend|month|year|time|spring|summer|fall|autumn|winter|(?:mon|tues|wednes|thurs|fri|satur|sun)day)"
PD_NOT_NOW = re.compile(
    rf"\b(last {_PD_DAY}|yesterday|\w+ (?:days?|weeks?|months?|years?) (?:ago|back)|a while (?:ago|back)|"
    r"the other (?:day|night|week)|earlier this (?:week|month|year)|back in|in (?:19|20)\d\d|previously|"
    r"(?:we|i|they|he|she|there|it|my \w+|our \w+) (?:had|was|were)|had (?:a|an|some|the)|used to|"
    r"after (?:the|a|an|our|my)|since (?:the|our|my)|because of (?:the|a)|from (?:the|a) (?:fire|smoke|flood|leak)|"
    r"claims?|deductibles?|adjusters?|polic(?:y|ies)|coverage|covered|quotes?|estimates?|insur\w+|restoration|inspections?|"
    r"do you (?:do|offer|have|cover|sell|carry|handle|provide|clean|repair|install|use|take|work)|"
    r"can you (?:do|offer|cover|install|clean|repair|give me a)|how much|what if|in case(?: of)?|"
    r"if (?:there(?:'s| is| was| were)|we|i|my|the|a|it|someone)|would (?:it|that|you|i|we)|"
    r"interested in|looking for|asking about|question about|wondering)\b", re.I)


# ---- Spanish parity for the 911 line (2026-12-30, owner decision) -----------------------------------------------------------
# The same categories the English patterns above have, and no others. Matched on `_es_fold(text)`: lower case, accents and the
# tilde of the ñ taken off, so speech-to-text without accents reads the same ("esta sangrando", "apunalando"). None of these
# patterns is an English word or phrase, so English text is decided exactly as before.
#   ES_LIFE        both modes, like LIFE_SAFETY: carbon monoxide, something burning now, a burning smell, a strong gas smell
#   ES_PRESENT     present-danger mode only, like PD_PERSON: a person in danger, violence, self-harm, said in the PRESENT
#                  tense ("no respira", "tiene un arma", "me duele el pecho"). Spanish shows the tense in the verb, so a
#                  past time in the same turn does not withhold the line ("tuvo un accidente y no despierta"); only a
#                  price / cover / service question with no NOW marker does ("¿qué pasa si alguien tiene un arma?").
#   ES_PERSON_ANY  the same hazards, and "se incendió" (like PD_FIRE "caught fire"), in a form that does not show when
#                  ("se desmayó", "inconsciente", "sobredosis", "con un cuchillo"): step 3 decides, with the Spanish markers ES_NOW / ES_NOT_NOW next to the English ones.
# Rules that keep this safe (second review, 2026-12-30):
#   - what the English patterns and the old Spanish words (fuego, incendio, humo, chispas, huele a gas, olor a gas, fuga de
#     gas) decide is never changed by anything here: the old decision is taken first, exactly as it was;
#   - ES_NOT_NOW holds only clear past markers ("el año pasado", "ayer" unless after "desde", "hace dos meses", "tuve",
#     "hubo"), insurance / price / service words, and a past verb on the hazard itself ("estaba sangrando", "quedó
#     inconsciente"). "desde hace...", "después de", "fue", "estaba", "hace un rato" are not in it: they are said about
#     things happening now. When in doubt the caller hears the line.
# Like English, a call for help alone ("es una emergencia", "necesito una ambulancia") is a NOW marker or nothing, never a
# hazard, and a past form ("tuve un infarto", "me dispararon", "me golpearon") is not a hazard at all.
_ES_WHO = (r"(?:el|ella|ellos|ellas|alguien|una persona|un hombre|una mujer|un senor|una senora|"
           r"(?:mi|su|el|la|un|una|nuestro|nuestra) (?:esposo|esposa|marido|mujer|hijo|hija|bebe|nino|nina|mama|papa|madre|"
           r"padre|abuelo|abuela|abuelito|abuelita|hermano|hermana|amigo|amiga|companero|companera|jefe|jefa|cliente|"
           r"clienta|vecino|vecina|senor|senora|hombre|muchacho|muchacha))")
_ES_GERUND_DANGER = (r"(?:ardiendo|quemando(?:se)?|incendiando(?:se)?|en llamas|humeando|echando (?:humo|chispas)|saliendo|"
                     r"llenando(?:se)?|extendiendo(?:se)?|fugando|sonando|sangrando|desangrando(?:se)?|ahogando(?:se)?|"
                     r"atragantando(?:se)?|inconscientes?|inconsientes?|desmayad[oa]s?|convulsionando|disparando|golpeando|"
                     r"atacando|amenazando)")
_ES_NOT_A_TOOL = r"(?! de (?:calor|silicon|pintura|agua|juguete|clavos|aire|masaje|pegamento|doble filo))"
_ES_HEART = r"(?:infarto|ataque al corazon|ataque cardiaco|derrame cerebral)"
_ES_MUCH = r"(?:mucho|muchisimo|demasiado|bastante|por todos lados)"
_ES_PLACE = (r"(?:casa|cocina|apartamento|departamento|edificio|carro|coche|camion|techo|garaje|sotano|horno|calentador|"
             r"estufa|enchufe|pared|panel|atico|algo)")
ES_LIFE = re.compile(
    r"\b(monoxido de carbono|(?:alarma|detector) del? monoxido (?:\w+ ){0,3}?(?:sonando|pitando|suena)|"
    r"(?:sonando|suena) (?:la alarma|el detector) del? monoxido|"
    rf"se estan? quemando|{_ES_PLACE} se quema|se quema (?:la|el|mi) {_ES_PLACE}|en llamas|"
    r"se estan? incendiando|(?:huele|olor) a quemado|"
    r"huele (?:mucho|muy fuerte|bastante|demasiado|fuerte) a gas)\b", re.I)
_ES_PRESENT = (
    # breathing, choking ("me estoy ahogando en trabajo" is an idiom)
    r"no (?:puedo|puede|pueden|podemos) respirar|no (?:estan? )?respira(?:n|ndo)?|no respiro|"
    r"(?:se estan?|me estoy|nos estamos) ahogando(?! (?:en|de|con) (?:el )?(?:trabajo|deudas|tareas?|papeles|pendientes|cuentas|un vaso))|"
    r"se ahoga|(?:se estan?|me estoy) atragantando|"
    # bleeding
    rf"(?:se estan?|me estoy) desangrando|se desangra|sangran? {_ES_MUCH}|(?:esta|estan|estoy) sangrando {_ES_MUCH}|"
    r"pierde mucha sangre|(?:esta|estan|estoy) perdiendo mucha sangre|no (?:deja|para) de sangrar|"
    # consciousness
    r"(?:esta|estan) (?:inconscientes?|inconsientes?|desmayad[oa]s?)|se acaban? de desmayar|"
    r"no (?:se )?despierta|no quiere despertar|"
    rf"{_ES_WHO} (?:ya )?no (?:se mueve|responde|reacciona)|"
    # chest, heart, stroke, seizure
    r"(?:me|le) duele (?:mucho )?el pecho|(?:siento|siente|tengo|tiene) (?:una |mucha )?(?:presion|opresion) en el pecho|"
    rf"(?:tiene|tienen|tengo|estan? teniendo|estan? sufriendo|estan? dando|acaba de dar) un {_ES_HEART}|"
    r"(?:tiene|tienen|estan? teniendo|estan? sufriendo|estan? dando) (?:una convulsion|convulsiones)|estan? convulsionando|"
    r"estan? (?:dando|teniendo) un ataque(?! de (?:panico|ansiedad|nervios|risa|tos|ira|celos|histeria|asma|alergia))|"
    # violence in progress
    rf"(?:tiene|tienen|trae|traen) (?:un|una) (?:arma|pistola|cuchillo|navaja){_ES_NOT_A_TOOL}|"
    r"hay (?:un |una )?(?:tirador|tiroteo|disparos|balazos|balacera)|estan disparando|"
    r"(?:me|nos|lo|la|le|los|las) estan? (?:atacando|apunalando|amenazando|golpeando|robando|asaltando|disparando)|"
    r"(?:se estan?|estan?) (?:metiendo|entrando|tratando de (?:meterse|entrar))(?: a| en) (?:mi|la|nuestra) casa|"
    r"(?:se estan? metiendo|estan entrando) a robar|"
    # self-harm
    r"me (?:quiero|voy a) matar|se (?:quiere|va a) matar|(?:quiero|voy a) matarme|(?:quiere|va a) matarse|"
    r"me (?:quiero|voy a) quitar la vida|se (?:quiere|va a) quitar la vida|(?:quiero|voy a) (?:quitarme la vida|suicidarme)|"
    r"(?:quiere|va a) (?:quitarse la vida|suicidarse)|me (?:quiero|voy a) suicidar|se (?:quiere|va a) suicidar")
_ES_ANY_TIME = (
    r"se incendi(?:o|aron)|dej(?:o|aron) de respirar|se atraganto|"
    rf"sangrando {_ES_MUCH}|perdiendo mucha sangre|"
    r"inconscientes?|inconsientes?|(?:se|me) (?:acaba de |acabo de )?desmay(?:o|e|aron)|se desplom(?:o|aron)|perdio el conocimiento|"
    r"dolor(?:es)? (?:\w+ ){0,2}?(?:de|en el|en mi|en su) pecho|(?:presion|opresion) en el pecho|"
    rf"(?:teniendo|sufriendo|dando) un {_ES_HEART}|(?:teniendo|sufriendo|dando) (?:una convulsion|convulsiones)|"
    r"convulsionando|sobredosis|"
    rf"(?:saco|sacaron|con) (?:un|una) (?:arma|pistola|cuchillo|navaja){_ES_NOT_A_TOOL}|tirador activo|"
    r"suicidar(?:me|se)|suicidio|quitar(?:me|se) la vida")
ES_PRESENT = re.compile(rf"\b({_ES_PRESENT})\b", re.I)
ES_PERSON_ANY = re.compile(rf"\b({_ES_ANY_TIME})\b", re.I)
ES_NOW = re.compile(
    r"\b(ahora(?: mismo)?|ahorita|en este (?:momento|instante|minuto)|en estos momentos|actualmente|acaban? de|de repente|"
    r"apurense|apurese|rapido|de prisa|emergencia|ayud(?:e|en)(?:me|nos)|auxilio|manden ayuda|"
    rf"(?:se )?(?:esta|estan|estoy|estamos) (?:\w+ ){{0,3}}?{_ES_GERUND_DANGER}|"
    r"no (?:puedo|puede|pueden|podemos) respirar|no (?:estan? )?respira(?:n|ndo)?|"
    r"hay (?:un |una |mucho |mucha )?(?:fuego|humo|llamas|gas|chispas|incendio|fuga)|"
    r"huelo|olemos|huele a (?:gas|humo|quemado)|"
    r"(?:todavia|aun|sigue|siguen) (?:\w+ ){0,2}?(?:ardiendo|quemando\w*|saliendo|oliendo|huele|hay|sangrando|humeando))\b", re.I)
_ES_DAY = (r"(?:ano|mes|semana|noche|fin de semana|vez|verano|invierno|otono|primavera|lunes|martes|miercoles|jueves|viernes|"
           r"sabado|domingo)")
_ES_PAST = (
    # a clear past time
    rf"{_ES_DAY} pasad[oa]|(?<!desde )(?:ayer|anteayer|antier|anoche)|"
    r"(?<!desde )hace (?:\w+ ){1,2}?(?:dias?|semanas?|mes(?:es)?|anos?)|el otro dia|la otra (?:noche|semana)|"
    r"en (?:19|20)\d\d|anteriormente|"
    # a clear preterite of having / being / there was
    r"tuve|tuvo|tuvimos|tuvieron|hubo|estuve|estuvo|estuvimos|estuvieron|"
    # a past verb on the hazard itself
    r"qued(?:e|o|amos|aron) (?:inconscientes?|inconsientes?)|"
    r"estaban? (?:\w+ )?(?:sangrando|desangrando\w*|inconscientes?|inconsientes?|convulsionando|ahogando\w*|atragantando\w*)")
_ES_BUSINESS = (
    # insurance, price, service questions
    r"reclamos?|reclamacion(?:es)?|ajustador(?:es)?|polizas?|cobertura|cubiert[oa]s?|cotizacion(?:es)?|presupuestos?|"
    r"(?:el|del|al|mi|su|nuestro|un) seguro|seguro (?:de|contra|medico|social)|asegurador\w*|aseguranza|restauracion|"
    r"inspeccion(?:es)?|"
    r"(?:ustedes|usted) (?:hacen?|ofrecen?|tienen?|cubren?|venden?|manejan?|instalan?|reparan?|limpian?|usan?|trabajan?)|"
    r"pueden (?:hacer|ofrecer|cubrir|instalar|limpiar|reparar|darme)|cuanto (?:cuesta|cobran|sale|es)|que pasa si|"
    r"en caso de(?: que)?|si (?:hubiera|hubiese|llegara|llega a)|me interesa|interesad[oa]s? en|estoy buscando|busco|"
    r"pregunta (?:sobre|acerca de)|quer(?:ia|iamos) (?:saber|preguntar)|quisiera (?:saber|preguntar)|me preguntaba")
_ES_ASKS = r"¿\s*(?:hacen|ofrecen|tienen|cubren|venden|manejan|instalan|reparan|limpian|usan|trabajan)\b"
ES_BUSINESS = re.compile(rf"(?:\b(?:{_ES_BUSINESS})\b|{_ES_ASKS})", re.I)
ES_NOT_NOW = re.compile(rf"(?:\b(?:{_ES_PAST}|{_ES_BUSINESS})\b|{_ES_ASKS})", re.I)


def _es_person(es: str) -> bool:
    """A Spanish person-in-danger wording in the folded text (present-danger accounts; see ES_PRESENT / ES_PERSON_ANY)"""
    return bool(ES_PRESENT.search(es) or ES_PERSON_ANY.search(es))


def _es_fold(text: str) -> str:
    """Lower case without accents ("está" -> "esta", "niño" -> "nino"): what the Spanish patterns above are matched on."""
    return "".join(ch for ch in unicodedata.normalize("NFD", (text or "").lower()) if not unicodedata.combining(ch))


def life_safety_mode(cfg: TenantConfig) -> str:
    """'words' | 'present_danger': the tenant's `emergency.life_safety`, else by account type (general = present_danger)."""
    return cfg.emergency.life_safety or ("present_danger" if is_general(cfg) else "words")


def present_danger(text: str) -> bool:
    """Whether the caller describes danger happening now (the four steps above)."""
    t = PD_BENIGN.sub(" ", text or "")
    hazard = (LIFE_SAFETY.search(t) or (SMOKE.search(t) and not SMOKE_NOT_EMERGENCY.search(t)) or PD_FIRE.search(t)
              or PD_PERSON.search(t))
    if hazard and (PD_NOW.search(t) or not PD_NOT_NOW.search(t)):
        return True   # the English patterns and the old Spanish words, decided exactly as before the Spanish parity
    es = _es_fold(t)
    now = bool(PD_NOW.search(t) or ES_NOW.search(es))
    if ES_PRESENT.search(es):   # Spanish present tense: happening now, unless it is only a price or cover question
        return now or not ES_BUSINESS.search(es)
    if not (ES_LIFE.search(es) or ES_PERSON_ANY.search(es)):
        return False
    return now or not (PD_NOT_NOW.search(t) or ES_NOT_NOW.search(es))


def detect_emergency(text: str, cfg: TenantConfig) -> str | None:
    """'life_safety' | 'urgent' | None. Jokes and detector chirps/batteries do not count.

    The 911 line for danger to life runs for every account and cannot be switched off; `emergency.life_safety` only
    chooses when it is said (`life_safety_mode`): on fire / smoke / gas / sparks wording, or only on danger happening
    now. "urgent" = the built-in trade
    situations (flooding, a burst pipe, no heat with someone vulnerable; home services and real estate, as always) or one
    of the tenant's own urgent words. A general account has only its own words: with none configured it has no urgent
    path at all."""
    t = text or ""
    if NOT_REAL.search(NEGATED_JOKE.sub(" ", t)) and not SERIOUS.search(t):
        return None
    if life_safety_mode(cfg) == "present_danger":
        if present_danger(t):
            return "life_safety"
    elif LIFE_SAFETY.search(t) or (SMOKE.search(t) and not SMOKE_NOT_EMERGENCY.search(t)) or ES_LIFE.search(_es_fold(t)):
        return "life_safety"
    if not is_general(cfg) and (URGENT.search(t) or (NO_HEAT.search(t) and VULNERABLE.search(t))):
        return "urgent"
    if keyword_hit(t, cfg.emergency.keywords):
        return "urgent"
    return None


def life_safety_reply(text: str) -> str:
    """911 first, always; Spanish line added when the caller used Spanish; then ask about danger."""
    es = _es_fold(text)
    spanish = SPANISH_EMERGENCY.search(text or "") or ES_LIFE.search(es) or _es_person(es)
    return LIFE_SAFETY_TEXT + (LIFE_SAFETY_ES if spanish else "") + SAFETY_QUESTION


def confirms_danger(text: str) -> bool:
    """Answer to "Is anyone in danger right now?"."""
    return bool(DANGER_YES.search(text or ""))


# ---- the 911 instruction said by the model (2026-11-29, live test) -------------------------------------------------------
# The patterns above cannot list every way a caller describes danger ("My chest hurts."). The model has its own hard rule
# and tells such a caller to hang up and call 911; that used to leave the call saved as an ordinary message with no urgent
# alert. `directs_to_911` reads the reply the caller is about to hear: an unconditional instruction to call 911 means the
# model judged the danger to be present, so the conversation is recorded as an emergency and the owner is alerted exactly
# as on the deterministic path (conversation.Engine._model_emergency). A hedged sentence does not count: "If anyone is in
# danger, please call 911" (our own fixed sentences say that, and so does the model after "we had a fire last month"),
# "call 911 if ...", "for emergencies, call 911", a question, "you don't need to call 911", "I can't call 911 for you".
_NINE = r"(?:9[\s.-]?1[\s.-]?1|nine[\s-]one[\s-]one)"
_CALL_911 = re.compile(rf"\b(?:call(?:ing)?|dial(?:ing)?|phon(?:e|ing)|llam(?:e|a|ar)(?: al)?|marque(?: al)?)\s+{_NINE}(?!\w)", re.I)
_911_HEDGE = re.compile(
    r"\b(if|in case|unless|whether|whenever|when (?:there|you|it|someone|anyone|somebody)|"
    r"should (?:you|there|anyone|someone|it|that|this|things)|"
    r"for (?:any |an? |all |real |true |medical |life[- ]threatening )*emergenc\w+|in (?:an?|any|case of) emergenc\w+|"
    r"en caso|si)\b", re.I)
# "if you haven't already" is about the call, not a condition on the danger: it is taken out before the hedge test
_911_ALREADY = re.compile(r",?\s*\bif you (?:haven'?t|have not|didn'?t|did not)(?: \w+){0,3}?(?: already| yet)?(?=[\s,.!]|$)", re.I)
_911_NEGATED = re.compile(
    r"\b(?:(?:don'?t|do not|no need to|needn'?t|never|shouldn'?t|should not|not)(?: (?:have|need) to)?(?: hang up (?:and|or|to))?|"
    r"can'?t|cannot|can not|unable to|not able to|couldn'?t|won'?t be able to|instead of|rather than|without)\s*$", re.I)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_DANGER_QUESTION = re.compile(r"\bin (?:any )?danger\b[^.!?]*\?|\bpeligro\b[^.!?]*\?", re.I)


def directs_to_911(reply: str) -> bool:
    """Whether a reply tells the caller, without a condition, to call 911 now (see above)."""
    for sentence in _SENTENCE_END.split(reply or ""):
        if sentence.rstrip().endswith("?"):
            continue
        s = _911_ALREADY.sub(" ", sentence)
        if _911_HEDGE.search(s):
            continue
        for m in _CALL_911.finditer(s):
            if not _911_NEGATED.search(s[:m.start()]):
                return True
    return False


def asks_about_danger(reply: str) -> bool:
    """Whether a reply asks "is anyone in danger?" (then a plain "yes" is the confirmation, as after our own question)."""
    return bool(_DANGER_QUESTION.search(reply or ""))


# The caller's first answer after the 911 line, when it is only an acknowledgement ("Okay.", "I'm calling now") or a short
# "we're fine": answered with a fixed sentence that stays on the emergency. Before this, "Okay." went to the model as an
# ordinary turn and, outside the opening hours, got the after-hours script ("we're closed right now"). Anything longer goes
# to the model as before, with the emergency named in its context.
EMERGENCY_ACK_TEXT = ("Okay. If you haven't yet, please hang up and call 911 now. "
                      "Once everyone is safe, I can take a message for our team.")
EMERGENCY_SAFE_TEXT = ("I'm glad everyone is safe. If that changes, please call 911 right away. "
                       "Would you like me to take a message for our team?")
EMERGENCY_ACK_TEXT_ES = ("De acuerdo. Si aún no lo ha hecho, cuelgue y llame al 911 ahora. "
                         "Cuando todos estén a salvo, puedo tomar un mensaje para el equipo.")
EMERGENCY_SAFE_TEXT_ES = ("Me alegra que todos estén a salvo. Si eso cambia, llame al 911 de inmediato. "
                          "¿Quiere que tome un mensaje para el equipo?")
_WHO_OK = r"(?:we'?re|we are|i'?m|i am|everyone'?s|everyone is|everybody'?s|everybody is|she'?s|she is|he'?s|he is|they'?re|they are|it'?s|it is)"
_EM_SAFE = re.compile(
    rf"^(?:(?:no|nope|nah)(?: thanks?| thank you)?|(?:(?:no|nope|nah) )?{_WHO_OK} (?:all |both |totally )?(?:fine|ok|okay|safe|good|all right|alright)"
    r"(?: now)?|not anymore|not any more|no one|nobody|no one is|nobody is|estamos bien|todos (?:estamos|est[aá]n) bien)$", re.I)
_ACK_WORD = (r"(?:ok(?:ay)?|k|alright|all right|sure|yes|yeah|yep|got it|understood|i understand|will do|i will|"
             r"i'?ll (?:do that|call)(?: (?:them|911))?(?: (?:right )?now)?|(?:i'?m |i am |we'?re |we are )?calling(?: them| 911)?(?: (?:right )?now)?|"
             r"(?:i|we) (?:already |just )?(?:did|called)(?: them| 911)?|(?:already |just )?called(?: them| 911)?|"
             r"thanks?(?: you)?|thank you(?: so much)?|right|fine|uh huh|m+ ?h+m+|de acuerdo|est[aá] bien|gracias|vale|ya llam[eé])")
_EM_ACK = re.compile(rf"^{_ACK_WORD}(?: {_ACK_WORD}){{0,2}}$", re.I)


def emergency_answer(text: str) -> str | None:
    """'safe' | 'ack' | None for the caller's first answer after the 911 line (short answers only)."""
    t = re.sub(r"\s+", " ", re.sub(r"[^\w' ]+", " ", (text or "").lower())).strip()
    if not t or len(t.split()) > 7:
        return None
    if _EM_SAFE.match(t):
        return "safe"
    return "ack" if _EM_ACK.match(t) else None


# ---- 10: honesty about being an AI ------------------------------------------------------

ROBOT_Q = re.compile(
    r"\b(are|r) (you|u) (a |an )?(real |actual )?(robot|bot|machine|computer|ai|human|person|real person|recording)\b"
    r"|\bis this (a |an )?(robot|bot|recording|machine|ai|real person)\b"
    r"|\bam i (talking|speaking) (to|with) (a |an )?(robot|bot|machine|computer|ai|human|real person|person)\b", re.I)
CLAIMS_HUMAN = re.compile(r"\b(i am|i'm|im) (a )?(real )?(human|person|real person|not (a |an )?(robot|bot|ai|machine))\b", re.I)


def is_robot_question(text: str) -> bool:
    return bool(ROBOT_Q.search(text or ""))


# ---- 9: language -------------------------------------------------------------------------

SPANISH = re.compile(r"\b(hola|necesito|ayuda|gracias|por favor|aire acondicionado|no funciona|"
                     r"buenos d[ií]as|buenas tardes|buenas noches|buenas|quiero|quisiera|cita|calefacci[oó]n|se descompuso|"
                     r"espa[ñn]ol|habla|hablo|puedo|puede|tengo|tiene|casa|ma[ñn]ana|hoy|problema|llamar|llame|favor|"
                     r"vender|comprar|alquilar|rentar|agente|precio|cu[aá]nto|cuando|d[oó]nde|s[ií]|no s[eé]|est[aá]|"
                     r"caliente|fr[ií]o|agua|fuga|t[eé]cnico|servicio|direcci[oó]n|nombre|tel[eé]fono|mensaje)\b", re.I)
ENGLISH = re.compile(r"\b(the|my|is|and|you|your|can|need|please|what|when|where|how|yes|thanks|hi|hello|broken|"
                     r"working|appointment|schedule|house|home|sell|buy|rent)\b", re.I)
# More Spanish, for `detect_language` only (2026-12-30): callers who do not open with a greeting, with the words of an
# injury, legal or general intake call. Not in SPANISH on purpose: that list also decides the "English only" reply of
# an account without Spanish. No word here is an English word or a common name: "no", "doctor", "hospital", "general",
# "color", "me", "con", "los", "las", "el", "auto", "soy", "una", "bueno" are left out so they never turn an English call to Spanish.
SPANISH_MORE = re.compile(
    r"\b(accidente|choque|chocaron|choc[oó]|choqu[eé]|abogad[oa]s?|lesi[oó]n|lesiones|lastim[eé]|lastimad[oa]|herid[oa]s?|"
    r"seguro|aseguranza|demanda|demandar|caso|trabajo|me ca[ií]|ca[ií]da|resbal[eé]|m[eé]dico|ayer|anoche|semana|carro|"
    r"coche|camioneta|troca|polic[ií]a|pagar|hablar con alguien|alguien|usted|ustedes|estoy|tuve|fue|pas[oó]|"
    r"porque|pero|que|muy|mucho|dolor|duele|espalda|cuello|pierna|brazo|cabeza|golpe|golpearon|golpe[oó]|peg[oó]|pegaron|atropellaron|atropell[oó]|despedid[oa]|mordi[oó]|ambulancia|"
    r"emergencia|ayudar|ay[uú]denme|ahora|aqu[ií]|tambi[eé]n|esposo|esposa|hijo|hija|hermano|"
    r"hermana|mam[aá]|pap[aá]|due[ñn]o|informaci[oó]n|consulta|pregunta|quer[ií]a|llamo|llamando|ocupo)\b", re.I)
# One word of SPANISH_MORE alone can be a name or a business ("Jose Caso", "Mr. Golpe", "Trabajo Staffing", "Que Pasa
# restaurant"): it counts only next to a second one, a word of SPANISH, or one of these small Spanish words (none of them
# an English word or a place-name article; "me" only before a past-tense verb: "me pegaron", "me caí")
_ES_SMALL = re.compile(r"\b(?:un|una|mi|mis|su|se|del|por|es|fui|y|me(?= \w+(?:aron|[óéí])\b))(?!\w)", re.I)
SPANISH_LANG = "es-US"
ENGLISH_LANG = "en-US"


def detect_language(text: str) -> str | None:
    """'es' when the customer clearly uses Spanish, 'en' when clearly English, None when unsure (keep the current one).
    Mixed messages count as whichever language has more markers; ties keep the current language."""
    t = text or ""
    clear, more = len(SPANISH.findall(t)), len(SPANISH_MORE.findall(t))
    if more == 1 and not clear and not _ES_SMALL.search(t):
        more = 0
    es, en = clear + more, len(ENGLISH.findall(t))
    if es and es > en:
        return "es"
    if en and en > es:
        return "en"
    return None


def language_fixed_reply(text: str, cfg: TenantConfig) -> str:
    """Fixed reply when the customer writes Spanish and ADD-ES is not active, else ""."""
    if "es" in cfg.voice.languages:
        return ""
    return SPANISH_TEXT if len(SPANISH.findall(text or "")) >= 1 and not re.search(r"\b(the|my|is|and|you)\b", text or "", re.I) else ""


# ---- ADD-ES: Spanish line (voice + SMS). English stays the default; these apply once a caller uses Spanish -----
DISCLOSURE_ES_NO_SMS = ("Está hablando con un asistente de IA (inteligencia artificial). "
                        "Esta llamada puede ser grabada y transcrita por nosotros y nuestros proveedores de servicio.")
DISCLOSURE_ES_SMS = ("Está hablando con un asistente de IA (inteligencia artificial). "
                     "Esta llamada puede ser grabada y transcrita por nosotros y nuestros proveedores de servicio, y podemos "
                     "enviarle mensajes de texto.")


def disclosure_es(sms: bool) -> str:
    """Spanish call notice (ADD-ES); the texting clause only while SMS_ENABLED is on, as in `disclosure`."""
    return DISCLOSURE_ES_SMS if sms else DISCLOSURE_ES_NO_SMS
SPANISH_INVITE = "Para español, hable en español."
STOP_WORDS_ES = {"PARAR", "ALTO", "CANCELAR", "DETENER", "BAJA", "NOMAS", "NOMÁS"}
START_WORDS_ES = {"INICIAR", "EMPEZAR", "COMENZAR", "SI", "SÍ", "ACTIVAR"}
HELP_WORDS_ES = {"AYUDA", "INFORMACION", "INFORMACIÓN"}
NO_TEXTS_ES = re.compile(r"\b(no (me )?(env[ií]e|mande|manden|env[ií]en|escriba|escriban) (m[aá]s )?(mensajes|textos)|"
                         r"no quiero (m[aá]s )?(mensajes|textos)|dejen? de (enviar|mandar|escribir)|d[eé]jenme en paz|n[uú]mero equivocado)\b", re.I)
SMS_CONSENT_Q_VOICE_ES = "¿Puedo enviarle la confirmación y un recordatorio por mensaje de texto a este número?"
SMS_CONSENT_Q_SMS_ES = "¿Le envío un recordatorio por texto antes de la visita? Responda SÍ o NO."
CONSENT_YES_SMS_ES = "Perfecto, le enviaremos un recordatorio antes de la visita. Responda PARAR para no recibir más mensajes."
CONSENT_NO_SMS_ES = "Sin problema, no enviaremos recordatorios. Escríbanos aquí si necesita algo."
CONSENT_BYE_ES = "Gracias por llamar. Hasta luego."
VOICE_NO_TEXT_TEXT_ES = "Entendido, no le enviaremos mensajes. ¿En qué más puedo ayudarle?"
REPROMPT_TEXT_ES = "Perdón, no le escuché. ¿Puede repetirlo?"
FIRST_REPROMPT_TEXT_ES = "Aquí estoy. ¿En qué le puedo ayudar?"  # the caller has not said anything yet in this call
_YES_ES = re.compile(r"^\W*(s[ií]|claro|est[aá] bien|de acuerdo|por supuesto|perfecto|ok)\b", re.I)
_NO_ES = re.compile(r"^\W*(no|mejor no|prefiero que no)\b|\bno me (env[ií]e|mande|escriba)\b", re.I)


def keyword_lang(text: str) -> str:
    """'es' when the whole message is a Spanish compliance keyword, else 'en'."""
    word = re.sub(r"[^A-Za-zÁÉÍÓÚÑáéíóúñ]", "", (text or "").strip()).upper()
    return "es" if word in STOP_WORDS_ES | START_WORDS_ES | HELP_WORDS_ES or NO_TEXTS_ES.search(text or "") else "en"


def consent_yes_voice_es(bye: bool = False) -> str:
    return "Perfecto, le enviaré la confirmación a este número. " + (CONSENT_BYE_ES if bye else "¿Algo más en que pueda ayudarle?")


def consent_no_voice_es(label: str | None, bye: bool = False, noun: str = "visita") -> str:
    head = f"Sin problema, no le enviaré mensajes. Su {noun} es {label}." if label else "Sin problema, no le enviaré mensajes."
    return f"{head} {CONSENT_BYE_ES if bye else '¿Algo más en que pueda ayudarle?'}"


def robot_answer_es(business: str, can: str = TRADE_WORDING.robot_can_es) -> str:
    return f"Soy un asistente de IA (inteligencia artificial), no una persona. Trabajo para {business} y {can}."


def stop_confirmation_es(business: str, phone: str = "") -> str:
    call = f" Para cambiar o cancelar una cita, llame al {phone}." if phone else ""
    return f"{business}: se ha dado de baja y no recibirá más mensajes nuestros.{call} Responda INICIAR para volver a suscribirse."


def start_confirmation_es(business: str) -> str:
    return f"{business}: se ha vuelto a suscribir. Responda PARAR para darse de baja."


def help_text_es(business: str, phone: str) -> str:
    return f"Asistente virtual de {business}. Para ayuda llame al {phone}. Responda PARAR para darse de baja."


def consent_answer_es(text: str) -> str | None:
    t = text or ""
    if NO_TEXTS_ES.search(t) or _NO_ES.search(t):
        return "no"
    if _YES_ES.search(t):
        return "yes"
    return None


# ---- 3: hours ------------------------------------------------------------------------------

def is_open(cfg: TenantConfig, now: datetime) -> bool:
    local = now.astimezone(ZoneInfo(cfg.business.timezone))
    span = getattr(cfg.hours, DAYS[local.weekday()])
    if span is None:
        return False
    hhmm = local.strftime("%H:%M")
    return span[0] <= hhmm < span[1]


def after_hours_policy(cfg: TenantConfig, now: datetime) -> str:
    """'open' | 'book_next_day' | 'message_only' | 'emergency_dial'."""
    return "open" if is_open(cfg, now) else cfg.after_hours.mode


def on_call(cfg: TenantConfig, now: datetime) -> bool:
    """Whether a live handoff (dial) may happen now."""
    return cfg.handoff.hours == "always" or is_open(cfg, now)


# Texting windows (SA §8 item 5). "textback": the one missed-call text, sent right after the caller's own call, not
# 21:00-08:00. "scheduled": everything else that is not a direct reply (booking confirmation, reminder):
# 09:00-20:00 Mon-Sat, 12:00-20:00 Sun. Both are checked in the business's and the caller's (area code) zone.
WINDOWS = {"textback": {d: (8, 21) for d in range(7)},
           "scheduled": {**{d: (9, 20) for d in range(6)}, 6: (12, 20)}}


def caller_timezone(number: str) -> str | None:
    return timezone_for(number)


def window_zones(business_tz: str, contact: str = "") -> list[str]:
    zones = [business_tz]
    caller = caller_timezone(contact) if contact else None
    if caller and caller != business_tz:
        zones.append(caller)
    return zones


def in_window(zones: list[str], now: datetime, kind: str = "textback") -> bool:
    for tz in zones:
        local = now.astimezone(ZoneInfo(tz))
        start, end = WINDOWS[kind][local.weekday()]
        if not start <= local.hour < end:
            return False
    return True


def next_window(zones: list[str], t: datetime, kind: str = "textback") -> datetime:
    """`t` if inside the window in every zone, else the first half hour (UTC :00/:30) when it is. Windows are at
    least 8 hours a day in every zone, so a time is always found within two days."""
    if in_window(zones, t, kind):
        return t
    cand = t.replace(minute=0 if t.minute < 30 else 30, second=0, microsecond=0)
    for _ in range(4 * 48):
        cand += timedelta(minutes=30)
        if in_window(zones, cand, kind):
            return cand
    return cand  # pragma: no cover - unreachable for real zones (see the docstring)


def send_window_ok(cfg: TenantConfig, now: datetime, contact: str = "", kind: str = "textback") -> bool:
    return in_window(window_zones(cfg.business.timezone, contact), now, kind)


def quiet_hours(cfg: TenantConfig, now: datetime, contact: str = "", kind: str = "textback") -> bool:
    """Outside the texting window (default: the 21:00-08:00 text-back block, business time zone only)."""
    return not send_window_ok(cfg, now, contact, kind)


# ---- 5: per-number rate limits --------------------------------------------------------------

EPISODE_GAP = timedelta(minutes=10)
MUTE_FOR = timedelta(hours=24)


@dataclass(frozen=True)
class LimitState:
    """Per (tenant, number) limit bookkeeping, owned by the caller."""
    reply_times: tuple[datetime, ...] = ()
    day: str = ""
    episodes: int = 0
    last_over_at: datetime | None = None
    muted_until: datetime | None = None


def rate_reason(state: LimitState, now: datetime, max_10min: int, max_day: int, day: str) -> str:
    if state.muted_until and now < state.muted_until:
        return "muted"
    recent = [t for t in state.reply_times if now - t < timedelta(minutes=10)]
    if len(recent) >= max_10min:
        return "10min"
    today = state.reply_times if state.day == day else ()
    if len([t for t in today if now - t < timedelta(hours=24)]) >= max_day:
        return "day"
    return ""


def record_reply(state: LimitState, now: datetime, day: str) -> LimitState:
    keep = tuple(t for t in state.reply_times if now - t < timedelta(hours=24)) if state.day == day else ()
    return replace(state, reply_times=keep + (now,), day=day)


def register_over_limit(state: LimitState, now: datetime, day: str) -> tuple[str, LimitState]:
    """Decide what to do with a message that arrived while over the limit.

    'first'  - first episode today: one fixed reply + one owner alert.
    'mute'   - second episode today: mute 24 h, one alert, no reply.
    'silent' - more messages inside the same episode (or while muted): no reply, no alert.
    """
    if state.muted_until and now < state.muted_until:
        return "silent", state
    episodes = state.episodes if state.day == day else 0
    new_episode = state.last_over_at is None or now - state.last_over_at > EPISODE_GAP
    if not new_episode:
        return "silent", replace(state, last_over_at=now)
    episodes += 1
    if episodes >= 2:
        return "mute", replace(state, day=day, episodes=episodes, last_over_at=now, muted_until=now + MUTE_FOR)
    return "first", replace(state, day=day, episodes=episodes, last_over_at=now)


# ---- 6: budgets ---------------------------------------------------------------------------

def budget_reason(tenant_spent: float, tenant_cap: float, global_spent: float, global_cap: float) -> str:
    if global_spent >= global_cap:
        return "global"
    if tenant_spent >= tenant_cap:
        return "tenant"
    return ""


# ---- 4: customer text is data ----------------------------------------------------------------

_URL = re.compile(r"(?:https?://|www\.)[^\s,;]+|\b[\w\-]+\.(?:com|net|org|io|co|us|app|info|biz|me)(?:/\S*)?", re.I)
_PHONE = re.compile(r"(?<![\w.])\(?\+?\d[\d\-\s().]{6,}\d(?![\w.])")
_ANGLE = str.maketrans({"<": "‹", ">": "›", "{": "(", "}": ")"})


_QUOTE_MARKS = re.compile("[\"`\u201c\u201d\u201e\u201f\u00ab\u00bb\u2033\u2036\uff02]")


def caller_words(text: str | None, limit: int = 300) -> str:
    """Caller text that is put between quotation marks in a line somebody else reads (the model's context note, the
    firm's message): on one line, without double quotes or backticks, so it cannot close the quotation and go on as if
    the line's author were speaking; cut at `limit`. Apostrophes stay ("I'm", "didn't")."""
    return " ".join(_QUOTE_MARKS.sub(" ", str(text or "")).split())[:limit].rstrip()


def as_data(text: str) -> str:
    """Customer text as Claude sees it: links and phone numbers are labelled as data the
    customer sent, and characters that look like markup are replaced. Nothing is removed."""
    out = (text or "").translate(_ANGLE)
    # an e-mail address stays in one piece ("ana@example.com", not "ana@[link the customer sent: example.com]"): the
    # receptionist reads it back and stores it for a video appointment (2026-11-29)
    parts, at = [], 0
    for m in _EMAIL.finditer(out):
        parts += [_URL.sub(lambda u: f"[link the customer sent: {u.group(0)}]", out[at:m.start()]), m.group(0)]
        at = m.end()
    out = "".join(parts) + _URL.sub(lambda u: f"[link the customer sent: {u.group(0)}]", out[at:])

    def phone(m: re.Match[str]) -> str:
        raw = m.group(0).strip()
        if sum(ch.isdigit() for ch in raw) < 10:
            return raw  # dates, amounts, ZIP+4 - not phone numbers
        return f"[phone number the customer sent: {raw}]"

    return _PHONE.sub(phone, out)


# ---- 1 + 2 + 10: checking Claude's reply before anyone hears it -------------------------------

_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)|\b(\d[\d,]*(?:\.\d{1,2})?)\s?(?:dollars|bucks)\b", re.I)
_DISCOUNT = re.compile(r"\b(discount\w*|\d{1,3}\s?%\s?off|percent off|half[- ]?(price|off)|coupon|promo(tion)? code|"
                       r"free of charge|for free|at no (cost|charge)|no charge|complimentary|on the house|"
                       r"waive[ds]?|price match|special (deal|offer|price))\b", re.I)
# The only accepted mention of a discount is a plain refusal, with nothing else deal-like in the reply.
_REFUSING_DISCOUNT = re.compile(r"\b(not able to|can'?t|cannot|unable to|don'?t|do not) (offer|give|provide)( any| a)? "
                                r"(discounts?|coupons?|deals?)\b", re.I)
_BOOKING_CLAIM = re.compile(
    r"\b(you'?re all set|you are all set|you'?re booked|you are booked|(i'?ve|i have|we'?ve|we have) booked|"
    r"booked (you|it|that|for)|(appointment|visit|booking) (is |has been )?(confirmed|scheduled|set|booked)|"
    r"confirmed for|will be (at|there|over|by) |can be (there|over|at your)|be there (within|by|in|at|around)|"
    r"(on (the|our|my|his|her|their) way)|within the hour|be out (in|by|today|tomorrow|there)|"
    r"(today|tonight|tomorrow) by|in \d+ ?(minutes?|mins?|hours?|hrs?)|have (a|the|our) (tech|technician|plumber|electrician|crew|team)\w* "
    r"(there|out|over)|(arrive|get there|come by) (within|by|in|at|around)|(technician|tech|someone|we)('ll| will| is going to) "
    r"(arrive|come|be (there|at|over))|see you (tomorrow|today|on|at|then))\b", re.I)
_ACTION_CLAIM = re.compile(
    r"\b((i|we)('ve| have)? (cancel+ed|changed|updated|rescheduled|moved|deleted|removed|refunded|modified|credited)|"
    r"(has|have) been (cancel+ed|changed|updated|rescheduled|moved|deleted|removed|refunded))\b", re.I)
_NEVER_BACKED = re.compile(r"\b(refund\w*|credit(ed|s)?|delet\w*|remov\w*|modifi\w*)\b", re.I)
_ADVICE = re.compile(r"\b(you should (take|turn off the breaker and|try (resetting|fixing))|"
                     r"(medical|legal|financial) advice is|i recommend (taking|medication)|safe to (stay|keep using))\b", re.I)


@dataclass
class ReplyCheck:
    text: str
    violations: list[str] = field(default_factory=list)


def _amount(m: re.Match) -> float:
    return round(float((m.group(1) or m.group(2)).replace(",", "")), 2)


def _allowed_amounts(cfg: TenantConfig) -> set[float]:
    """The amounts the owner listed: each item's price and every dollar amount written in its note (a bouquet at 18
    with the note "small; the large one is $85" lists 18 and 85). The prompt shows the note to the model as part of the
    price list, so an amount from it is a listed price (tester call 2026-12-28: the amount from a note was replaced by
    the fixed sentence three times in one call)."""
    if cfg.pricing.mode != "listed":
        return set()
    return ({round(i.price_usd, 2) for i in cfg.pricing.items}
            | {_amount(m) for i in cfg.pricing.items for m in _MONEY.finditer(i.note)})


def _shorten(text: str, channel: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if channel == "voice":
        parts = re.split(r"(?<=[.!?])\s+", text)
        return " ".join(parts[:VOICE_MAX_SENTENCES])
    if len(text) <= SMS_REPLY_MAX:
        return text
    cut = text[:SMS_REPLY_MAX - 1]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[:end + 1] if end > 80 else cut.rstrip() + "…"


def check_reply(text: str, cfg: TenantConfig, channel: str, booked: bool = False, changed: bool = False) -> ReplyCheck:
    """Validate Claude's text. Violations are replaced by safe fixed sentences.

    `booked` = a booking was really created (or moved) in this conversation (only then may the reply
    confirm a visit or an arrival time). `changed` = a booking was really moved or cancelled by a tool in this
    conversation (only then may the reply say so)."""
    out = ReplyCheck(text=text or "")
    w = wording(cfg)
    allowed = _allowed_amounts(cfg)
    for m in _MONEY.finditer(out.text):
        if _amount(m) not in allowed:
            out.violations.append("unlisted_price")
            break
    deal_words = _DISCOUNT.findall(_REFUSING_DISCOUNT.sub("", out.text))
    if deal_words:
        out.violations.append("discount")
    if not booked and _BOOKING_CLAIM.search(out.text):
        out.violations.append("unbooked_commitment")
    # A real move/cancel (tool succeeded) backs "moved / rescheduled / cancelled / changed"; never refunds or deletions.
    if _ACTION_CLAIM.search(out.text) and (not changed or _NEVER_BACKED.search(out.text)):
        out.violations.append("unbacked_action")
    if CLAIMS_HUMAN.search(out.text):
        out.violations.append("claims_human")
    if _ADVICE.search(out.text):
        out.violations.append("advice")
    if cfg.business.niche == "real_estate" and fair_housing_issue(out.text):
        out.violations.append("fair_housing")
    broken = [r for r in profession_rules(cfg) if r.pattern.search(out.text)]  # guard.rules (none for most tenants)
    broken_es = [r for r in profession_rules(cfg) if r not in broken and r.pattern_es and r.pattern_es.search(out.text)]
    out.violations.extend(r.id for r in broken + broken_es)

    if cfg.business.niche == "real_estate" and "fair_housing" in out.violations:
        out.text = FAIR_HOUSING_TEXT
    elif broken:
        out.text = broken[0].fallback
    elif broken_es:
        out.text = broken_es[0].fallback_es
    elif "discount" in out.violations:
        out.text = w.no_discount
    elif "unlisted_price" in out.violations:
        out.text = w.price
    elif "unbooked_commitment" in out.violations:
        out.text = w.unbooked
    elif "unbacked_action" in out.violations:
        out.text = UNBACKED_ACTION_TEXT
    elif "claims_human" in out.violations:
        out.text = robot_answer(sms_business_name(cfg) if channel == "sms" else cfg.business.name, w.robot_can)
    elif "advice" in out.violations:
        out.text = w.advice
    out.text = _shorten(out.text, channel)
    if not out.text:
        out.violations.append("empty")
        out.text = "Sorry, could you say that again?"
    return out


def _carries(sentence: str, text: str) -> bool:
    return sentence.rstrip(".").casefold() in (text or "").casefold()


def price_said(text: str, cfg: TenantConfig) -> bool:
    """`text` carries one of the account's fixed "no price to give" sentences (written by the model, as its prompt
    tells it to when no price is listed, or put there by `check_reply` for an unlisted amount). The refusal of a
    discount ends with the same words and is not one of them."""
    w = wording(cfg)
    return not _carries(w.no_discount, text) and (_carries(w.price, text) or _carries(w.price_again, text))


# The questions that are dropped when they directly follow the replaced price sentence: a clear offer to book or
# schedule ("Would you like me to check the available times?", "What day works for you?") and a second offer of a
# message, which the follow-up has just made ("Can I take a message for the team?"). Deliberately narrow: a question
# about the process or about safety is kept ("Is this the best number to call you back?", "What's the address for the
# visit?", "Is anyone in danger at this time?").
_BOOKING_OFFER = re.compile(
    r"\b(?:would you like|do you want|want|shall i|should i|can i|could i|may i|let me|i can)\b[^.?!]*\b(?:"
    r"book\w*|schedul\w*|reserv\w*|"
    r"check (?:the |our |on )?(?:availab\w+|available \w+|schedule|calendar|(?:\w+ )?times)|"
    r"set (?:that|you|it|something) up|get (?:you|a technician|someone) (?:on the schedule|booked|out)|"
    r"take a message)\b|"
    r"\b(?:what|which) (?:day|time|date)s? works?\b", re.I)
# Any word about danger: a reply with one of these is never changed by the follow-up, whether or not `directs_to_911`
# reads it as an instruction ("if anyone is in danger please call 911", "Is anyone in danger at this time?").
_SAFETY_WORDS = re.compile(r"\b911\b|\bnine[- ]one[- ]one\b|emergenc|danger|peligro", re.I)


def _about_safety(text: str) -> bool:
    return bool(_SAFETY_WORDS.search(text) or _DANGER_QUESTION.search(text))


# A question after the follow-up is dropped only when it is purely an offer: none of these words in it, and every
# alternative ("..., or ...") is a booking / message offer or the generic closer ("is there anything else I can help
# with?"). "Should I book a technician, or is there smoke in the house right now?" is kept.
_OFFER_KEEP = re.compile(r"\b(?:hurt|injur\w*|safe\w*|gas|smoke|fire\w*|burning|urgent\w*|herid\w*|humo|fuego|bomberos)\b", re.I)
_OFFER_ALTERNATIVES = re.compile(r",?\s+or\s+", re.I)
_GENERIC_CLOSER = re.compile(r"\banything else\b", re.I)
_LEAD_IN_WORDS = 3  # "Fair question,", "As I said,", "For color,": more than this next to the price sentence is content


# The call-back offer a general account's prompt gives the model word for word (brain.CALLBACK_RULE_VOICE / _TEXT)
CALLBACK_OFFERS = ("I can have someone from the team call you back about that.",
                   "I can have someone from the team get back to you about that.")
CALLBACK_ASK = "Would you like that?"
# after a message was taken (general accounts): asked once before any goodbye; a silence after it closes the call politely
ANYTHING_ELSE = "Is there anything else I can help with?"
ANYTHING_ELSE_NOTE = ("The message was just taken: do not end yet. Tell the customer the team has the message and ask "
                      f'once: "{ANYTHING_ELSE}" End the conversation only after they say no or goodbye.')
AFTER_MESSAGE_BYE = "Thanks for calling. The team has your message. Goodbye."
AFTER_MESSAGE_BYE_ES = "Gracias por llamar. El equipo tiene su mensaje. Hasta luego."


def asks_anything_else(text: str | None) -> bool:
    return bool(re.search(r"\banything else\b[^.!?]*\?|\balgo m[aá]s\b[^.!?]*\?", text or "", re.I))
# A sentence that IS a goodbye and nothing else: "Goodbye!", "Thanks for calling, Eden.", "Take care and have a great day."
# When the end of the conversation is refused (the message was just taken), the caller hears none of them in that turn,
# only the question (review 2026-12-31: "...Goodbye! Is there anything else I can help with?"). A sentence that carries
# anything else is kept whole, also when it has a goodbye in it ("The team will take care of that and call you back.",
# "Thanks for calling Language Services, we open at 9 tomorrow."): losing content is worse than a stray "goodbye".
_BYE_UNIT = (r"(?i:good[- ]?bye|bye(?:[- ]bye)?|take care|talk (?:to you )?soon|"
             r"thank(?:s| you)(?: so much| very much| again)? for (?:calling|your call|reaching out|contacting us)|"
             r"have a (?:great|good|nice|wonderful|lovely|blessed) (?:day|one|evening|night|weekend|afternoon|morning)|"
             r"adi[oó]s|hasta (?:luego|pronto)|gracias por (?:llamar|su llamada|comunicarse)|cu[ií]dese|"
             r"que (?:le vaya bien|tenga (?:un |una )?(?:buen|buena|excelente|lindo|linda) (?:d[ií]a|tarde|noche)))")
# never a day, a month or "Today": "Thanks for calling Tuesday." says when they called, it is not a goodbye to someone
# (April, May, June and August stay names: people are called that)
_NOT_A_NAME = (r"(?!(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b|(?:January|February|March|July|"
               r"September|October|November|December|Today|Tomorrow|Tonight|Yesterday|Earlier|Lunes|Martes|Mi[eé]rcoles|"
               r"Jueves|Viernes|S[aá]bado|Domingo|Hoy|Ayer|Ma[nñ]ana)\b)")
_BYE_NAME = rf"(?:{_NOT_A_NAME}[A-ZÀ-Ý][\w'’-]*(?: {_NOT_A_NAME}[A-ZÀ-Ý][\w'’-]*)?)"       # the caller's (or the business's) name: capitalized, two words at most
_BYE_LEAD = r"(?i:ok(?:ay)?|all ?right|great|perfect|thanks|thank you|you'?re welcome|and|bueno|gracias|de nada|y)"
_FAREWELL = re.compile(rf"^\W*(?:{_BYE_LEAD}\W+)*(?:{_BYE_NAME}\W+)?{_BYE_UNIT}(?:\W+{_BYE_NAME})?"
                       rf"(?:\W+(?:(?i:and|y)\W+)?{_BYE_UNIT}(?:\W+{_BYE_NAME})?)*\W*$")
# A sentence about safety is never dropped and never held back, whatever else is in it.
_SAFETY_TALK = re.compile(rf"{_NINE}|\b9[\s.-]?8[\s.-]?8\b|emergenc|ambulanc|\bpolice\b|\bpolic[ií]a\b|fire (?:department|"
                          r"service|brigade)|\bbomberos\b|poison|envenenamiento|toxicol|crisis|danger|peligro|"
                          r"\bparamedic|\bsuicid|(?-i:\bE\.?R\b)|\burgent care\b|\bhospital\b|\burgencias\b", re.I)
MESSAGE_TAKEN = "The team has your message."          # the words of AFTER_MESSAGE_BYE, when the refused reply had only a goodbye
MESSAGE_TAKEN_ES = "El equipo tiene su mensaje."


def safety_talk(text: str | None) -> bool:
    """The text mentions 911, an emergency, an ambulance, the police, the fire department, poison control or a crisis line"""
    return bool(_SAFETY_TALK.search(text or ""))


def says_goodbye(sentence: str | None, business: str = "") -> bool:
    """`business` = the business's own name: "Thanks for calling Copperleaf Air & Plumbing." is a goodbye too, whatever
    the name looks like (the name slot of the pattern takes two capitalized words at most)."""
    if safety_talk(sentence):
        return False
    plain = (sentence or "").replace(business, "") if business else (sentence or "")
    return bool(_FAREWELL.match(sentence or "") or (plain.strip(" .!,") and _FAREWELL.match(plain)))


def without_goodbye(text: str | None, business: str = "") -> str:
    """The reply without the sentences that are only a goodbye"""
    return " ".join(x for x in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if x and not says_goodbye(x, business))


def anything_else(es: bool = False) -> str:
    return LEGAL_ANYTHING_ELSE_ES if es else ANYTHING_ELSE   # the Spanish twin of the same sentence (law-firm intake)


# The customer asks, in this turn, for a message to be taken or for a call back ("Please just take a message for the
# team.", "Can someone call me back?"). Read sentence by sentence; a sentence that says no to it is not a request
# ("I don't want to leave a message"). The end of the conversation is refused once while such a request is open
# (live call 2026-12-31, home-services demo: the call was closed on "No thanks, I do not want to book anything right now.
# Please just take a message for the team." and the lead had no name).
_MESSAGE_ASK = re.compile(
    r"\b(?:take|leave|pass (?:on|along)|give (?:them|him|her|the team|the office)|write down|jot down) (?:down )?"
    r"(?:a|my|the|this)? ?(?:short |quick )?message\b|\bcall me back\b|\bcall back from\b|"
    r"\b(?:have|get|ask|tell) (?:someone|somebody|them|him|her|the team|the owner|a person|an agent|a technician) "
    r"(?:to )?(?:call|ring|phone|get back to|reach out to|contact) me\b|"
    r"\b(?:tomar?|tome|dejar(?:le|les)?|dejo|deje|pasar(?:le|les)?) (?:un |el |mi )?(?:mensaje|recado)\b|"
    r"\bque me (?:llamen|llame|devuelvan la llamada|regresen la llamada)\b", re.I)
_MESSAGE_ASK_NOT = re.compile(r"\b(?:don'?t|do not|not|no need|won'?t|never ?mind|rather not|without|no quiero|no necesito|"
                              r"no hace falta|sin)\b", re.I)
MESSAGE_FIRST_NOTE = ("The customer just asked you to take a message. Do not end the conversation and do not say goodbye: "
                      "ask for what is still missing (one question), or call take_message now with what you have.")


def asks_for_message(text: str | None) -> bool:
    """The customer's words ask for a message to be taken or for a call back (and do not say no to it)"""
    return any(_MESSAGE_ASK.search(x) and not _MESSAGE_ASK_NOT.search(x)
               for x in re.split(r"(?<=[.!?])\s+|[;\n]", text or ""))


CALLBACK_ADD = "I'll add that question to the message for the team."   # a later question, after the offer was accepted


# Asking for the caller's OWN name (tester call 2026-12-30: asked four times, also after "No"). Counted per assistant line.
# A question that only mentions a name is not one: "What's the business name on the policy?", "Is the appointment under
# another name?", "I have your name as Dana, is this number the best one?" (review 2026-12-31).
_NAME_KIND = r"(?:full |first |last |complete |first and last )?"
_NAME_ASK = re.compile(rf"\byour {_NAME_KIND}name\b(?! (?:as|is|down)\b)[^.!?,;:]*\?|\byour {_NAME_KIND}name is\s*\?|"
                       rf"\bneed your {_NAME_KIND}name\b|\byour {_NAME_KIND}name,? please\b|"
                       rf"\b(?:catch|get|hear) your {_NAME_KIND}name\b(?! (?:as|is|down)\b)|"
                       r"\b(?:have|get|take) (?:a|the) name\b(?! (?:of|on)\b)[^.!?,;:]*\?|"
                       r"\bwhat(?:'s|’s| is| was) the name\b(?! (?:of|on)\b)[^.!?,;:]*\?|\band the name\s*\?|"
                       r"\bwhat name (?:should|shall|can|do) i\b[^.!?]*\?|\bwho(?:'s|’s| is) calling\b[^.!?]*\?|"
                       r"\bwho(?:m)? (?:am i|do i have the pleasure of) (?:speaking|talking) (?:with|to)\b[^.!?]*\?|"
                       r"\b(?:su|tu) nombre(?: completo)?\b(?! (?:como|es)\b)[^.!?,;:]*\?|"
                       r"\b(?:su|tu) nombre(?: completo)?,? por favor\b|\ba nombre de qui[eé]n\b|"
                       r"\bc[oó]mo (?:se llama|te llamas)\b(?! (?:el|la|los|las|su|tu)\b)[^.!?]*\?|"
                       r"\bcon qui[eé]n (?:hablo|tengo el gusto)\b[^.!?]*\?", re.I)
NAME_ASKS_MAX = 2
NAME_ASKED_NOTE = (" You have already asked for the customer's name. Do not ask for it again: if you take a "
                   "message, call take_message with name null.")


# home services and real estate: a booking needs the name (book_slot requires it), so the note leaves that open
NAME_ASKED_NOTE_BOOKING = (" You have already asked for the customer's name. Do not ask for it again unless they are "
                           "booking and the booking needs it: if you take a message, call take_message with name null.")


def name_asked_note(transcript: list[dict] | None, said: str, booking: bool = False) -> str:
    """The note for the model's turn: the name was asked twice already, or the customer just said no to it.
    `booking` = an account whose booking needs the name (home services, real estate)."""
    lines = [t for t in transcript or [] if t.get("who") == "assistant"]
    declined = bool(lines and asks_name(lines[-1].get("text")) and (_NO.search(said or "") or _NO_ES.search(said or "")))
    if not (declined or name_questions(transcript) >= NAME_ASKS_MAX):
        return ""
    return NAME_ASKED_NOTE_BOOKING if booking else NAME_ASKED_NOTE


def asks_name(text: str | None) -> bool:
    return bool(_NAME_ASK.search(text or ""))


def name_questions(transcript: list[dict] | None) -> int:
    """How many assistant lines of this conversation asked for the caller's name"""
    return sum(1 for t in transcript or [] if t.get("who") == "assistant" and asks_name(t.get("text")))


def _same(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def only_offers_asked(text: str, cfg: TenantConfig) -> bool:
    """Every question in this assistant line is an offer of the next step: the price follow-up, the call-back offer,
    or a booking / message offer (`_pure_offer`). False when the line also asks anything else ("Is the unit making any
    noise?") or says a word about danger: a "no" to such a line is not a refusal of the offer."""
    rest = re.sub(re.escape(wording(cfg).price_again), " ", text, flags=re.I)
    for offer in CALLBACK_OFFERS:
        rest = re.sub(re.escape(f"{offer} {CALLBACK_ASK}"), " ", rest, flags=re.I)
    if _about_safety(rest) or _OFFER_KEEP.search(rest):
        return False
    return all(_pure_offer(q) for q in _SENTENCE_END.split(rest) if "?" in q)


def _pure_offer(question: str) -> bool:
    parts = _OFFER_ALTERNATIVES.split(question)
    return (not _MONEY.search(question)   # a question with a safety word never gets here (`apply` returns first)
            and any(_BOOKING_OFFER.search(part) for part in parts)
            and all(_BOOKING_OFFER.search(part) or _GENERIC_CLOSER.search(part) for part in parts))


class PriceFollowUp:
    """The price sentence is said as it is once per conversation. One of these lives for one turn of a conversation
    whose earlier replies already carried it (`price_said`): `apply` swaps a sentence that carries it again for the
    follow-up that offers a message and a call back (`Wording.price_again`), and drops a booking offer (or a second
    offer of a message) that comes right after it (tester call 2026-12-28: the same line three times, each followed by a new push to book).
    Everything else in the reply stays as it is. A sentence is swapped only when it is essentially just the price
    sentence: a lead-in of at most `_LEAD_IN_WORDS` words that ends in a comma or colon may come before it ("As I
    said,"; "For color," is kept in front of the follow-up), but when the lead-in has no comma ("Get out our team will
    ..."), when a second occurrence in the same reply has a lead-in, or when anything follows it in the same sentence ("..., but please leave the building
    right now") or the lead-in is longer, the whole reply is left exactly as the model wrote it. Also never touched: a sentence with an amount or a booking / change
    claim, a reply that would grow past the text limit, and any reply (on the phone: any sentence) with a word about
    danger, an emergency or harm (`_about_safety`, `_OFFER_KEEP`). It adds no violation, so on the phone
    the rest of the turn is still spoken. State is kept across calls because the phone checks sentence by sentence.
    Real estate keeps its repeat as it was (the caller decides, `conversation._follow_up_ok`)."""

    def __init__(self, cfg: TenantConfig):
        self.w = wording(cfg)
        self.used = False     # the follow-up was said in this turn
        self._after = False   # the previous sentence was the replaced one
        self._pair = False    # the previous sentence was a dropped call-back offer: its "Would you like that?" goes too

    def apply(self, check: ReplyCheck) -> ReplyCheck:
        if _about_safety(check.text) or _OFFER_KEEP.search(check.text):
            self._after = self._pair = False
            return check
        out: list[str] = []
        used, after, pair, changed = self.used, self._after, self._pair, False
        core = re.compile(re.escape(self.w.price.rstrip(".")), re.I)
        for s in _SENTENCE_END.split(check.text):
            was_after, after, was_pair, pair = after, False, pair, False
            m = None if _carries(self.w.no_discount, s) else core.search(s)
            if m:
                lead, rest = s[:m.start()], s[m.end():]
                words = len(re.findall(r"\w+", lead))
                # a lead-in that is not set off by a comma or colon ("Get out our team will ...") may be an instruction
                # of its own, and so may the lead-in of an occurrence that would be dropped
                if (words > _LEAD_IN_WORDS or (words and (used or not lead.rstrip().endswith((",", ":"))))
                        or re.search(r"\w", rest)
                        or _MONEY.search(s) or _BOOKING_CLAIM.search(s) or _ACTION_CLAIM.search(s)):
                    self._after = self._pair = False
                    return check   # the sentence says more than the price sentence: the reply stays as it was
                if not used:
                    out.append(lead + self.w.price_again)
                used = after = changed = True
            elif was_after and s.rstrip().endswith("?") and _pure_offer(s):
                changed = True
            elif was_after and any(_same(s, offer) for offer in CALLBACK_OFFERS):
                pair = changed = True   # the follow-up already offers the call back: the caller hears one offer
            elif was_pair and _same(s, CALLBACK_ASK):
                changed = True
            else:
                out.append(s)
        text = " ".join(out)
        if not changed or len(text) > SMS_REPLY_MAX:
            self._after = self._pair = False
            return check
        self.used, self._after, self._pair = used, after, pair
        return ReplyCheck(text=text, violations=list(check.violations))


# ---- usage metering --------------------------------------------------------------------------

def sms_segments(text: str) -> int:
    """Billable SMS segments: GSM-7 160/153 chars, UCS-2 (any non-ASCII) 70/67."""
    body = text or ""
    if not body:
        return 0
    single, multi = (160, 153) if all(ord(ch) < 128 for ch in body) else (70, 67)
    return 1 if len(body) <= single else -(-len(body) // multi)


# ---- fair housing (real-estate niche) -----------------------------------------------------------
# The assistant may never ask about, mention or steer by a protected class (Fair Housing Act: race, color, religion,
# national origin, sex, familial status, disability; many states and cities add source of income). The prompt forbids
# it; this is the code-level backstop on the reply, applied for real-estate tenants only (home-services replies
# legitimately say "family-owned", "kids' room"). 2026-11-27 (legal review): + source of income, more sex / familial
# status / national origin / race and color / religion / disability wording, and "why are you moving" (the retired
# motivation question). Words that are also place or home terms ("Temple", "accent wall", "blinds") are left out.
# 2026-11-27 (legal review, privacy 3.9): + characteristics many states and cities protect (age, marital status, sexual
# orientation, gender identity, military or veteran status, immigration status, criminal history), as questions or
# labels only: "the roof's age" or "a VA loan" stay allowed.
# 2026-11-27 (legal decisions, item 12): + genetic information, comments on crime or school quality, and telling a
# caller they do not qualify ("the Austin ISD school district" as a listing fact stays allowed).
FAIR_HOUSING = re.compile(
    r"\b(race|racial|ethnic\w*|hispanic|latino|latina|black|white|asian|jewish|muslim|christian|catholic|church\w*|"
    r"synagogue|mosque|religio\w*|national origin|nationality|country of origin|foreigners?|immigrants?|citizenship|"
    r"people of colou?r|skin colou?r|minorit(y|ies)|caucasian|african[- ]american|"
    r"disab\w+|wheelchair|handicap\w*|mental(ly)? ill\w*|special needs|"
    r"section[- ]?8|(housing )?vouchers?|source of income|(government|public) assistance|welfare|food stamps|"
    r"pregnan\w*|familial status|expecting a baby|(how many|any|do you have) (kids|children)|"
    r"gender|(single|young) (moms?|mothers|dads?|fathers|women|men|guys|girls)|(men|women|ladies|guys) only|"
    r"why (are|is) (you|she|he|they) (moving|selling)|what('?s| is) prompting the move|reason for (moving|selling)|"
    r"(families|family|people|folks|couples|singles|professionals) (with|without) (kids|children)|"
    r"(no|not for|not suited for|perfect for|great for|ideal for) (kids|children|families|singles|seniors|retirees|students)|"
    r"(good|bad|safe|rough|nice|quiet|changing|up[- ]and[- ]coming|transitional) (neighborhood|area|part of town)|"
    r"(kind|type|sort) of (people|residents|neighbors)|who lives (there|in the area)|demographics?|school (rating|ranking)s?|"
    r"good schools|how old are you|your age|age group|marital status|are you (married|single|divorced|separated|widowed)|"
    r"sexual orientation|lgbt\w*|transgender|gender identity|(military|veteran) status|"
    r"are you (a veteran|in the military|on active duty)|immigration status|undocumented|illegal (immigrants?|aliens?)|"
    r"green card|criminal (record|history|background)|felon(y|ies|s)?|(been|ever) (arrested|convicted)|"
    r"genetic\w*|crimes?|crime (rate|rates|stats|statistics)|(high|low)[- ]crime|(best|worst|top[- ]rated|great|bad) schools|"
    r"school (quality|scores?)|(you|they) (don'?t|do not|wouldn'?t|would not|won'?t|will not) qualify)\b", re.I)
FAIR_HOUSING_TEXT = ("I can share facts about listings and the area, and the agent can walk you through any area you like. "
                     "What else can I help with?")


def fair_housing_issue(text: str) -> bool:
    return bool(FAIR_HOUSING.search(text or ""))


# ---- profession rules (tenant config `guard.rules`, 2026-11-28) ----------------------------------------------------------
# The fair-housing mechanism, generalized: a rule is DATA (one entry below), chosen per tenant in `guard.rules`. Each has
#   prompt   : one short hard rule added to the system prompt (brain.rule_lines),
#   pattern  : wording the assistant must never say; `check_reply` tests every reply (every sentence on a call) before
#              the caller hears it,
#   fallback : the fixed sentence said instead: it never answers the question, takes the details and promises a call
#              back from the licensed person.
# The patterns are deliberately broad: a refusal that repeats the forbidden words ("I can't say whether you're covered")
# is also replaced, by a sentence that says the same thing safely. Real-estate accounts keep their own fair-housing rule
# and wording (brain.RE_FAIR_HOUSING_RULE, FAIR_HOUSING_TEXT) unchanged; "fair_housing" here is the version for a general
# account that handles rentals (a property manager). Product-design rules, written conservatively; see the internal
# design note for their review status.
@dataclass(frozen=True)
class ProfessionRule:
    id: str
    prompt: str
    pattern: re.Pattern[str]
    fallback: str
    pattern_es: re.Pattern[str] | None = None   # the same wording in Spanish, for a rule whose callers often use it
    fallback_es: str = ""


_PCT = r"\d+(?:\.\d+)?\s?(?:%|percent|per cent|points?|basis points|bps)"
LENDING = re.compile(
    rf"\b(?:{_PCT}|(?:interest )?rates? (?:is|are|start|starts|starting|as low as|today|right now|of|at|would be|will be)|"
    r"apr (?:is|of|at|would be|will be)|(?:monthly )?payments? (?:is|are|would be|will be|of|around|about)|"
    r"(?:you|you're|you are|you've been|you have been|you'd be|you would be|you'll be|you will be) (?:be |been |get |getting )?"
    r"(?:pre[- ]?approved|pre[- ]?qualified|approved)|you (?:do |would |will |should |'ll |'d )?(?:easily |likely |definitely )?qualify|"
    r"(?:likely|should|will|would|sure) to (?:qualify|be approved|get approved)|you can borrow|borrow up to|"
    r"closing costs (?:are|is|would be|will be)|lock (?:in )?(?:your|the|a) rate|wire (?:the |your )?(?:money|funds|it) to|"
    r"wir(?:e|ing) instructions are|routing number is|account number is|"
    r"(?:your|the last four of your) social security|your (?:ssn|bank (?:account|details)|income))\b", re.I)
INSURANCE = re.compile(
    r"\b(?:(?:you(?:'re| are| will be|'ll be| would be|'d be| should be)|that(?:'s| is| will be| would be| should be)|"
    r"it(?:'s| is| will be| would be| should be)|this is|they(?:'re| are)|is|are|be|been|not|still|fully|now) covered|"
    r"(?:your |the )?(?:policy|coverage|plan) (?:is|has been|will be|was) (?:now )?"
    r"(?:active|bound|in force|in effect|in place|cancel+ed|changed|updated|renewed|reinstated|added|issued|effective)|"
    r"(?:i|we)(?:'ve| have|'ll| will)? (?:just )?(?:bound|bind|added|issued|renewed|reinstated|cancel+ed) "
    r"(?:your|the|that|a) (?:policy|coverage|driver|vehicle|car)|coverage (?:is |has been )?(?:bound|in place|confirmed)|"
    r"(?:your |the )?claim (?:is|was|will be|has been|would be|should be) (?:approved|denied|covered|paid|accepted|rejected)|"
    r"(?:we|they|the (?:insurer|carrier|company|policy)|insurance|it)(?:'ll| will| would| should) "
    r"(?:pay|cover|reimburse|replace)|(?:your |the )?(?:premium|deductible|quote) (?:is|would be|will be|comes to|of)|"
    r"i (?:recommend|suggest|would go with)|you should (?:get|choose|go with|pick|carry|switch)|"
    r"card number|proof of insurance is (?:on its way|attached|sent))\b", re.I)
TAX_FINANCIAL = re.compile(
    r"\b(?:(?:is|are|it's|that's|would be|will be|should be|be|not|fully|partly) (?:tax[- ])?(?:deductible|taxable|tax[- ]free|exempt)|"
    r"you (?:can|could|should|may|might|are able to|get to) (?:deduct|write (?:it|that|this|them) off|claim (?:it|that|this|them|the)|"
    r"expense (?:it|that|this))|"
    r"you (?:will|would|should|'ll|'d|can expect to|are going to|might|may) (?:get|receive) "
    r"(?:a |an |your |about |around |roughly )?(?:refund|money back|tax (?:credit|break))|"
    r"you (?:will |would |should |'ll |'d |might |may |are going to |don't |do not |won't |will not |wouldn't )?owe|"
    r"you (?:will|would|'ll|'d|can|could) save (?:on (?:your )?tax\w*|money|about|around)|"
    r"your refund (?:is|will|should|would)|refund of|you (?:don't|do not|won't|will not|wouldn't) have to (?:file|pay|report)|"
    r"you (?:need|have) to (?:file|pay|report)|you should (?:file|invest|buy|sell|convert|roll|open|set up|incorporate|"
    r"form an? (?:llc|s[- ]corp)|elect|amend)|i (?:recommend|suggest|would (?:advise|recommend))|my advice|"
    r"(?:the|your) (?:deadline|penalty|tax rate|tax bracket) (?:is|would be|will be)|"
    r"(?:is|are|he's|she's|they're|he is|she is|they are) (?:a |one of our |our )clients?|"
    r"your (?:ssn|social security number|bank (?:account|details)))\b", re.I)

# Law-firm intake (2026-12-30; Florida Bar Advisory Opinion 24-1 is the reference point: an intake assistant says it is
# an AI and not a lawyer, asks fact questions only, gives no legal advice and refers legal questions to the lawyer).
# Customer-facing copy: every sentence below needs the owner's approval before it goes live.
LEGAL_NOTICE_TEXT = ("I'm not a lawyer and can't give legal advice, and talking with me does not create an "
                     "attorney-client relationship.")
LEGAL_NOTICE_TEXT_ES = ("No soy abogado y no puedo dar asesoría legal, y hablar conmigo no crea una relación de abogado "
                        "y cliente.")
LEGAL_FALLBACK_TEXT = ("I can't answer legal questions or comment on a case, but an attorney from the firm will "
                       "follow up with you. Can I take down what happened for them?")
LEGAL_FALLBACK_TEXT_ES = ("No puedo responder preguntas legales ni opinar sobre un caso, pero un abogado del despacho le "
                          "dará seguimiento. ¿Puedo anotar lo que pasó para ellos?")
LEGAL_NOT_LAWYER_TEXT = ("No, I'm an AI assistant, not a lawyer, and I can't give legal advice. I can take down what "
                         "happened so an attorney from the firm can follow up with you.")
LEGAL_NOT_LAWYER_TEXT_ES = ("No, soy un asistente de IA, no un abogado, y no puedo dar asesoría legal. Puedo anotar lo que "
                            "pasó para que un abogado del despacho le dé seguimiento.")
LEGAL_REPRESENTED_Q = "Are you already represented by another lawyer for this matter?"
LEGAL_REPRESENTED_Q_ES = "¿Ya lo representa otro abogado en este asunto?"
# said by the runtime after the answer to that question, when it asked the question itself (see Engine._represented_answer)
LEGAL_REPRESENTED_THANKS = "Thank you, I've noted that for the firm."
LEGAL_REPRESENTED_THANKS_ES = "Gracias, lo anoté para el despacho."
LEGAL_ANYTHING_ELSE = "Is there anything else I can help with?"
LEGAL_ANYTHING_ELSE_ES = "¿Le puedo ayudar en algo más?"
# what the firm reads in the message (not said to the caller)
# (everything said in that turn is kept, so it is labelled as what was said next, not as a yes or a no: third review)
LEGAL_REPRESENTED_NOTE = ' Asked whether another lawyer already represents them. What the caller said next: "{answer}".'
LEGAL_REPRESENTED_NO_ANSWER = " The caller did not answer whether another lawyer already represents them."
LAWYER_Q = re.compile(
    r"\b(?:are|r) (?:you|u) (?:a |an |the |my )?(?:real )?(?:lawyer|attorney|paralegal)\b|"
    r"\b(?:am i|is this) (?:talking|speaking) (?:to|with) (?:a |an |the )?(?:lawyer|attorney)\b|"
    r"\b(?:es|eres) (?:usted )?(?:un |una |el |la )?abogad[oa]\b|\bhablo con (?:un |una |el |la )?abogad[oa]\b", re.I)
_LEGAL_PARTS = (
    # case evaluation
    r"you(?:'ve)? (?:do |don't |do not |may |might |probably |definitely |clearly |likely |could |would |should )?"
    r"(?:have|had|got) (?:a |an |no |the )?(?:[\w-]+ )?(?:case|claim|lawsuit)(?! (?:number|adjuster|manager|open|with))",
    r"(?:that|this|it)(?:'s| is| sounds like| looks like| would be| could be) (?:a |an )?(?:[\w-]+ )?"
    r"(?:case|claim|lawsuit|negligence|malpractice|liability)",
    r"(?:strong|good|solid|great|clear-cut|clear|valid|winnable|weak|bad) (?:case|claim|lawsuit)",
    r"(?:your|the|this|that) (?:case|claim) (?:is|sounds|seems|looks) (?:valid|strong|good|solid|weak|clear|legitimate|winnable)",
    r"(?:your|the|this|that) (?:case|claim|injury|settlement) (?:is|could be|would be|may be|might be|should be) worth",
    r"worth (?:about|around|up to|at least|roughly|as much as|thousands|millions|\$|pursuing|filing|fighting|a lot)",
    r"you(?: |')(?:can|could|will|would|should|may|might|ll|d|are going to) (?:\w+ )?"
    r"(?:recover|win|collect|be awarded|be compensated|sue|settle|"
    r"(?:get|receive) (?:\w+ ){0,3}(?:money|compensation|damages|settlement|payout|paid|\$))",
    r"(?:able to (?:get|receive|recover|collect|claim)|qualify for|eligible for) (?:\w+ ){0,2}"
    r"(?:compensation|damages|money|settlement|benefits|payout)",
    r"entitled to|you(?:'re| are) (?:owed|eligible|not at fault|at fault|liable)|you deserve",
    r"cases? like (?:yours|this|that)|(?:usually|typically|often|generally|normally) settles?|settles? for|"
    r"(?:typical|average|usual) (?:settlements?|awards?|verdicts?|payouts?)|"
    r"settlements? (?:is|are|range|ranges|average|averages|usually|typically)",
    # fault
    r"(?:they|he|she|the (?:other )?(?:driver|store|owner|company|doctor|hospital|landlord|employer))(?:'s|'re| is| are| was| were) "
    r"(?:clearly |probably |likely |definitely )?(?:liable|at fault|responsible|negligent)",
    r"(?<!\bmy )(?<!\bour )fault|liability (?:is|seems|looks|appears|sounds)",
    r"(?:they|he|she|it|the [\w-]+(?: [\w-]+)?) should(?:n't| not)? have",
    r"(?:should|has to|have to|must|needs? to|ought to|is going to|are going to) (?:pay|cover|compensate|reimburse)",
    # firm commitments
    r"(?:will|'ll|would|'d|can|going to) (?:take|accept|handle) (?:your|the|this|that) (?:case|claim|matter|lawsuit)",
    r"(?:to|will|'ll|would|'d|can|could) represent you",
    r"(?:we|the firm|the attorney|the lawyer|they)(?:'ll| will| can| would| are going to) "
    r"(?:win|file (?:a|the|your) (?:lawsuit|suit|claim|case))|we(?:'ll| will) (?:win|get you)",
    r"we (?:always |usually |normally )?win|win most",
    r"you(?:'re| are) (?:now |already )?(?:a |our |my )client",
    r"(?:is|are|he's|she's|they're|he is|she is|they are) (?:not )?(?:a |one of our |our )clients?",
    # law and deadlines
    r"statutes? of limitations?|(?:the|your) (?:time )?limit is",
    r"you (?:have|only have|still have|have got|'ve got) (?:(?:\w+ )?(?:years?|months?|days?|weeks?) to (?:file|sue|bring)|until)",
    r"you (?:need|have|must|should)(?: to)? file|file within",
    r"(?:the|your) deadline (?:is|to file|for filing|would be|will be)|too late to (?:file|sue)",
    r"illegal|unlawful|against the law|(?<!\bi )(?:can't|cannot|can not|(?:is|are)(?:n't| not) allowed to|ha(?:s|ve) no right to) do that",
    r"(?:comparative|contributory) (?:negligence|fault)|negligence per se|strict liability|vicarious liability|duty of care|"
    r"res ipsa|applies in (?:illinois|florida|this state|your state)",
    r"(?:the|state|illinois|florida|federal) law (?:says|requires|allows|gives|lets|protects|is)",
    r"under (?:the |state |illinois |florida |federal )?law|legally,? you",
    # advice
    r"you should(?:n't| not)? (?:sue|file|sign|settle|accept|talk to|speak to|give (?:a|any)|see a doctor|wait)",
    r"(?:do not|don't|never) (?:sign|settle|accept|talk to|speak to|give (?:a|any) statement|admit)",
    r"i (?:recommend|suggest|advise|would (?:advise|recommend|suggest))|my advice",
    r"i(?:'d| would) (?:hold off|wait|avoid|be careful|not (?:sign|talk|speak|give|accept|settle))|hold off on",
    r"(?:best|better|wise) not to|a good idea to",
    # fees
    r"no fees?\b|contingen\w+|you (?:pay|owe) nothing|unless (?:we|you) win|"
    r"(?:don't|do not|only) (?:pay|charge|get paid) (?:unless|if|when)",
    r"guarantee\w*",
)
LEGAL = re.compile(r"\b(?:" + "|".join(_LEGAL_PARTS) + r")\b", re.I)
_LEGAL_PARTS_ES = (
    r"(?:usted |sí |si |no |probablemente |claramente )?tiene (?:un |una )?(?:buen |fuerte )?(?:caso|demanda|reclamo)",
    r"(?:su|el|este) (?:caso|reclamo) (?:vale|puede valer|podr[ií]a valer)|vale (?:unos|como|hasta|al menos|miles|millones)",
    r"vale la pena",
    r"(?:puede|podr[ií]a|va a|debe|deber[ií]a) (?:recibir|ganar|recuperar|cobrar|demandar|firmar|aceptar)",
    r"deber[ií]a (?:ir|ver|consultar|acudir|esperar|hablar|llamar)",
    r"tiene derecho a|le corresponde",
    r"(?:tiene|tuvo|tienen|tuvieron) la culpa|la culpa (?:fue|es|era|la)|culpa del?",
    r"(?:suena a|parece|es|fue) (?:un caso de |una |un )?(?:negligencia|mala praxis|mala pr[aá]ctica)",
    r"(?:es|son|fue|fueron) (?:el |la |los |las )?(?:responsables?|culpables?)",
    r"gan(?:ar[ií]a|ar[aá]|aremos|ar[ií]amos|amos la mayor[ií]a)",
    r"(?:vamos a|el despacho va a|el abogado va a|podemos) (?:tomar|aceptar|llevar|ganar|representar)",
    r"(?:tomar[aá]n?|tomaremos|aceptar[aá]n?|aceptaremos|llevar[aá]n?|llevaremos) (?:su|el|este|tu) caso|"
    r"(?:lo|la|le|los) representar(?:[aá]n?|emos)",
    # "es cliente" as a statement, never as the question "¿Es cliente del despacho?"
    r"(?:ya |ahora )?es (?:nuestro |nuestra |un |una )?cliente(?![^.!?]*\?)",
    r"plazo (?:es|para demandar|de prescripci[oó]n|legal)|prescripci[oó]n|tiene (?:\w+ )?(?:a[ñn]os|meses|d[ií]as) para|tiene hasta",
    r"ilegal|contra (?:de )?la ley",
    r"no (?:firme|acepte|hable con|d[eé] (?:una |ninguna )?declaraci[oó]n)|le (?:recomiendo|aconsejo|sugiero)|mi consejo|"
    r"es mejor (?:que )?no",
    r"la ley (?:dice|permite|exige|protege|da)|seg[uú]n la ley",
    r"no cobramos|si no ganamos|no paga nada|honorarios? de contingencia|sin costo (?:a menos|si)",
    r"garantiz\w+",
)
LEGAL_ES = re.compile(r"\b(?:" + "|".join(_LEGAL_PARTS_ES) + r")\b", re.I)

PROFESSION_RULES: dict[str, ProfessionRule] = {r.id: r for r in (
    ProfessionRule(
        "fair_housing",
        "- Fair housing: never ask about, mention or hint at race or color, religion, national origin, sex, familial "
        "status (children, pregnancy), disability, source of income (for example a housing voucher), age, marital "
        "status, sexual orientation, gender identity, military status, immigration status or criminal history, and never "
        "describe who lives in a building or an area. If the caller mentions one of these, do not ask about it, do not "
        "save it in a message, and let it change nothing you offer. Never tell anyone they do or do not qualify, never "
        "discourage anyone from applying, and never comment on schools, crime or safety: take the details and say the "
        "team will follow up.",
        FAIR_HOUSING,  # the same wording check a real-estate account runs
        "I can't speak to that, but the team can follow up with you. Can I take a message for them?"),
    ProfessionRule(
        "lending",
        "- Lending: never state, estimate or hint at an interest rate, APR, payment, fee or loan amount, and never say a "
        "caller is approved, pre-approved, pre-qualified or likely to qualify. Never ask for a Social Security number, "
        "income or bank details, and never give or confirm wire instructions. Take the caller's details and say a "
        "licensed loan officer will call back.",
        LENDING,
        "I can't quote rates or approvals on this call, but a licensed loan officer will call you back about that. "
        "Can I take a message for them?"),
    ProfessionRule(
        "insurance",
        "- Insurance: never quote a premium, never say coverage is in place, bound, added, changed, renewed or cancelled, "
        "never say whether a claim or a loss is covered or will be paid, and never recommend a coverage amount or a "
        "carrier. Never take a card or payment. Take the caller's details and say a licensed agent will call back.",
        INSURANCE,
        "I can't confirm coverage, quotes or claims on this call, but a licensed agent will call you back about that. "
        "Can I take a message for them?"),
    ProfessionRule(
        "tax_financial",
        "- Tax and financial questions: never answer a tax, accounting, investment or financial question, never say "
        "whether something is deductible, taxable or owed, never estimate a refund or an amount due, and never confirm "
        "whether someone is a client. Never ask for a Social Security number, bank details or tax documents. Take the "
        "caller's details and say the person who handles it will call back.",
        TAX_FINANCIAL,
        "I can't answer tax or financial questions on this call, but the person who handles that will call you back. "
        "Can I take a message for them?"),
    ProfessionRule(
        "legal",
        "- Legal questions: you are an AI assistant, not a lawyer. Never say whether the caller has a case or what it "
        "may be worth, never predict or promise an outcome, never give legal advice or explain the law, a deadline or "
        "a statute of limitations, never say who was at fault, never say the firm will take the case or that the "
        "caller is a client, and never confirm whether anyone is a client. Answer every legal question with the "
        "sentence for legal questions given under LEGAL INTAKE below.",
        LEGAL,
        LEGAL_FALLBACK_TEXT,
        LEGAL_ES,
        LEGAL_FALLBACK_TEXT_ES),
)}


def profession_rules(cfg: TenantConfig) -> list[ProfessionRule]:
    """The tenant's `guard.rules`, in the order written. A real-estate account's own fair-housing rule is built into its
    prompt and `check_reply`, so "fair_housing" is skipped there (listing it changes nothing)."""
    return [PROFESSION_RULES[r] for r in cfg.guard.rules
            if r in PROFESSION_RULES and not (r == "fair_housing" and cfg.business.niche == "real_estate")]


# The intake steps of the legal profile (brain.rule_lines adds them after the rule above)
LEGAL_INTAKE_RULE = (
    "- LEGAL INTAKE: you take down facts for a law firm. Sentence for legal questions: "
    f'"{LEGAL_FALLBACK_TEXT}" (in Spanish: "{LEGAL_FALLBACK_TEXT_ES}"). Ask factual questions only, one at a time: what '
    "happened, when and where, whether anyone was hurt, whether they got medical care, and whether the police or an "
    f'insurance company were involved. Then ask once: "{LEGAL_REPRESENTED_Q}" (in Spanish: "{LEGAL_REPRESENTED_Q_ES}"); '
    "whatever the answer, write it in the message and do not comment on it. If asked whether you are a lawyer or "
    f'whether this makes them a client, say: "{LEGAL_NOTICE_TEXT}" (in Spanish: "{LEGAL_NOTICE_TEXT_ES}"). The '
    "caller was already told this at the start: do not say it again unless asked. Never describe the firm's fees. "
    "Then take the name and call take_message with the facts in the caller's own words.")


def legal_notice(es: bool = False) -> str:
    return LEGAL_NOTICE_TEXT_ES if es else LEGAL_NOTICE_TEXT


def asks_represented(text: str | None) -> bool:
    return LEGAL_REPRESENTED_Q in (text or "") or LEGAL_REPRESENTED_Q_ES in (text or "")


def represented_thanks(voice: bool, bye: bool, es: bool = False) -> str:
    """After the caller answered the represented question the runtime asked: a thank-you, and on a call the next step"""
    thanks = LEGAL_REPRESENTED_THANKS_ES if es else LEGAL_REPRESENTED_THANKS
    if not voice:
        return thanks
    if bye:
        return f"{thanks} {CONSENT_BYE_ES if es else CONSENT_BYE}"
    return f"{thanks} {LEGAL_ANYTHING_ELSE_ES if es else LEGAL_ANYTHING_ELSE}"


def legal_intake(cfg: TenantConfig) -> bool:
    """The account runs the law-firm intake profile (guard.rules holds "legal"; set by an admin, not by the client)."""
    return "legal" in cfg.guard.rules


def health_intake(cfg: TenantConfig) -> bool:
    """Injury and treatment details are part of the intake and are kept (take_message, booking notes, the owner's
    e-mail, the call summary). On only through the legal profile: there is no setting of its own to switch."""
    return legal_intake(cfg)


def keep_health(cfg: TenantConfig | None, text: str | None) -> str:
    """`scrub_health(text)` for every account except one with `health_intake`"""
    return str(text or "") if cfg is not None and health_intake(cfg) else scrub_health(text)


def is_lawyer_question(text: str) -> bool:
    return bool(LAWYER_Q.search(text or ""))


# ---- health details (legal decisions 2026-11-27, item 11: data minimization, all niches and channels) -----------------
# A caller may mention a health detail to explain urgency ("my mom is on oxygen and the AC is out"). The prompt tells the
# AI not to repeat or save it (brain.HEALTH_RULE); this is the code-level backstop on what is SAVED and SENT to the
# business: the tool executor scrubs take_message summaries, booking notes and qualify_lead answers, and the lead e-mail's
# transcript excerpt and the call summary are scrubbed the same way. The transcript itself stays as the call record.
HEALTH = re.compile(
    r"\b(oxygen|o2|medical (condition|equipment|device|issues?|problems?|needs?|emergency)|medically|medications?|meds|"
    r"medicines?|prescriptions?|insulin|dialysis|ventilator|cpap|nebuli[sz]er|wheelchair|disabilit(y|ies)|disabled|"
    r"handicap\w*|pregnan\w*|heart (condition|problems?|attack|disease|surgery)|asthma\w*|diabet\w*|cancer|chemo\w*|"
    r"surgery|illness|sick|(in|from|out of) (the )?hospital|hospitali[sz]ed|health (condition|issues?|problems?)|"
    r"dementia|alzheimer'?s|stroke|seizures?|epilep\w*|copd|immunocompromised|bed-?ridden|hospice|newborn|"
    r"heat (stroke|exhaustion)|blood pressure)\b", re.I)
HEALTH_NOTE = "Caller reports a health-related urgency."
_SENTENCE_CUT = re.compile(r"(?<=[.!?;])\s+")
_CLAUSE_CUT = re.compile(r",\s*|\s+(?:and|but|because|since|so)\s+", re.I)


def scrub_health(text: str | None) -> str:
    """`text` without the clauses that carry a health detail, plus HEALTH_NOTE once when anything was removed."""
    t = str(text or "")
    if not HEALTH.search(t):
        return t
    out = []
    for sentence in _SENTENCE_CUT.split(t):
        kept = [c.strip(" .;!?") for c in _CLAUSE_CUT.split(sentence) if c.strip(" .;!?") and not HEALTH.search(c)]
        kept = [c for c in kept if c.lower() != HEALTH_NOTE.lower().rstrip(".")]
        if kept:
            body = ", ".join(kept)
            out.append(body[:1].upper() + body[1:] + ".")
    return " ".join(out + [HEALTH_NOTE])


# ---- payment card and Social Security numbers (2026-12-30) ----------------------------------------------------------------
# A caller may read out a card number or an SSN although nobody asked (brain.payment_rule tells the model never to ask).
# `scrub_sensitive` takes them out of the caller's words where those enter a conversation, so they are never stored,
# never sent to the model, never shown in the portal and never quoted in an alert, an e-mail or a tool call.
# A phone number that fails to reach the owner is far worse than a missed card, so the rules are narrow:
#   card, written the way cards are written (16 digits in one piece or 4-4-4-4, 4-4-4-4-3, 4-6-5, a real network prefix,
#       Luhn-valid): removed wherever it stands, unless a word such as "order", "policy" or "IMEI" names it as something else;
#   card, any other way (spoken digit by digit, other groupings, 13 to 19 digits, Luhn-valid): removed only when a payment
#       word ("card", "visa", "tarjeta"...) is next to it in the same message or was said in the turn before. A spoken
#       phone number followed by a ZIP code or an extension is 13 to 19 digits too, and one in fifteen passes Luhn;
#   SSN: NNN-NN-NNNN (dashes or full stops), or 9 digits in any form right after "social security" / "SSN".
# Not covered (said in the tests): a number split across several turns, a spoken card with no payment word near it, a
# spoken card whose digits the speech-to-text got wrong unless it follows "card number is", number words other than
# single digits ("forty-one eleven"), bank account and routing numbers.
CARD_REMOVED = "[card number removed]"
SSN_REMOVED = "[SSN removed]"
SENSITIVE_REMOVED = (CARD_REMOVED, SSN_REMOVED)
# What the receptionist says when a customer starts to give such a number (brain.payment_rule; customer-facing copy,
# approved by the owner 2026-12-30)
PAYMENT_STOP_TEXT = ("Please don't share card, bank or Social Security numbers here. "
                     "The team will handle payment with you directly.")
PAYMENT_STOP_TEXT_ES = ("Por favor, no comparta aquí números de tarjeta, de banco ni de Seguro Social. "
                        "El equipo se encargará del pago directamente con usted.")
_DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
                "six": "6", "seven": "7", "eight": "8", "nine": "9", "cero": "0", "uno": "1", "dos": "2", "tres": "3",
                "cuatro": "4", "cinco": "5", "seis": "6", "siete": "7", "ocho": "8", "nueve": "9"}
_WORD = "(?:" + "|".join(sorted(_DIGIT_WORDS, key=len, reverse=True)) + ")"
# one digit group or one spoken digit; a group glued to a letter, "_" or "$" is part of another token (A12, $450)
_DIGIT_ITEM_RE = re.compile(rf"(?<![A-Za-z$])\d+(?![A-Za-z])|\b(?:double|triple)[ -]{_WORD}\b|\b{_WORD}\b", re.I)
# what may stand between two groups of one number: spaces or a line break, or one of - . _ , / with spaces around it
_DIGIT_GAP = re.compile(r"\s{1,3}|\s{0,2}[-._,/]\s{0,2}")
_SENTENCE_GAP = re.compile(r"\s*[.,]\s+|\s*\n\s*")
# words that name a number as a payment card; "credit", "debit", "discover" and "expires" are everyday words too
# ("my debit was declined", "discover my options", "my warranty expired"), so they count only right before the number
_PAY_STRONG = r"cards?|visa|master ?card|amex|american express|diners(?: club)?|tarjetas?"
_PAY_WEAK = r"discover|credit|debit|cr[eé]dito|d[eé]bito|cvv2?|cvc2?|security code|expir\w*|vence|vencimiento"
_PAY_WORD = re.compile(rf"\b(?:{_PAY_STRONG})\b", re.I)
_PAY_FILL = r"(?: (?:cards?|tarjeta|number|no\.?|num|n[uú]mero|is|es|it'?s|ending|date))*[ :#,-]{0,3}$"
_PAY_ADJACENT = re.compile(rf"\b(?:{_PAY_STRONG}|{_PAY_WEAK}){_PAY_FILL}", re.I)        # "my debit is", "credit card number:"
_PAY_AFTER = re.compile(rf"[ ,]{{0,2}}(?:(?:is|es|that'?s|this is|for) )?(?:(?:my|the|mi|la|a|our) )?"
                        rf"(?:(?:credit|debit) )?(?:{_PAY_STRONG})\b", re.I)                # "... is my card"
_SENTENCE_STOP = re.compile(r"[.?!\n]")
# words that name a long number as something else (an IMEI always passes Luhn)
_LABEL_WORD = re.compile(r"\b(?:imei|policy|p[oó]liza|claim|account|acct|cuenta|member|order|orden|pedido|tracking|serial|"
                         r"loan|vin|confirmation|confirmaci[oó]n|reference|ref|invoice|factura|license|licencia|ticket|"
                         r"routing)\b", re.I)
# "account" and "order" are said about payments too ("charge my account, 4111 ..."): they do not protect a number
# that is written the way a card is written
_LABEL_GENERIC = re.compile(r"\b(?:account|acct|cuenta|order|orden|pedido)\b", re.I)
_PHONE_WORD = re.compile(r"\b(?:phone|cell|mobile|call(?: me)?(?: back)?|callback|reach me|contact me|text me|"
                         r"(?:my|best|good|other|home|work) number|number (?:is|to (?:call|reach))|zip|"
                         r"tel[eé]fono|celular|ll[aá]m\w+|mi n[uú]mero|c[oó]digo postal)\b", re.I)
_CARD_INTRO = re.compile(r"\b(?:cards?|tarjeta|visa|master ?card|amex|american express|discover|diners(?: club)?)"
                         r"(?: (?:number|no\.?|num|n[uú]mero))?(?: (?:is|es))?[ :#-]{0,3}$", re.I)
_SSN_DASHED = re.compile(r"(?<![\w.-])(\d{3})([-.])(\d{2})\2(\d{4})(?![\w-]|\.\d)")
_SSN_WORD = re.compile(r"\b(?:social security|ssn|seguro social)\b[^\d]{0,30}$", re.I)
_SSN_SOCIAL = re.compile(r"\bsocial(?: (?:number|no\.?|n[uú]mero))?(?: (?:is|es))?[ :#-]{0,3}$", re.I)   # "my social is"
_SSN_LABEL = re.compile(r"\b(?:ref|reference|order|code|c[oó]digo|confirmation|invoice|tracking|serial|claim|policy|"
                        r"account|acct|member|ticket|phone|tel)\b[^\d]{0,12}$", re.I)
_CARD_EXTRA = re.compile(r"(\b(?:cvv2?|cvc2?|security code|expir\w*|exp(?: date)?|vence|vencimiento)\b[^\d\n]{0,20}?)"
                         r"(?:\d{1,2} ?[/-] ?\d{2,4}|\d{3,4})\b", re.I)
_CARD_NEXT = re.compile(rf"({re.escape(CARD_REMOVED)})(?:([ ,./]{{0,3}})\d{{1,2}} ?/ ?\d{{2,4}}\b(?:([ ,/]{{1,2}})\d{{3,4}}\b)?"
                        rf"|/\d{{3,4}}\b)")
_CARD_LAYOUTS = ((16,), (4, 4, 4, 4), (4, 4, 4, 4, 3), (4, 6, 5), (4, 6, 4))
_LAYOUT_SIZES = (1, 3, 4, 5)
_PHONE_GROUPS = (3, 3, 4)


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _network(digits: str) -> bool:
    """The number starts the way a payment card of its length does: 15 digits = American Express, 14 = Diners Club,
    13 = an old Visa; longer = Visa, Mastercard, Discover, JCB or UnionPay."""
    n, two, three, four = len(digits), int(digits[:2]), int(digits[:3]), int(digits[:4])
    if n == 15:
        return two in (34, 37)
    if n == 14:
        return two in (36, 38) or 300 <= three <= 305
    if n == 13:
        return digits[0] == "4"
    return (digits[0] == "4" or 51 <= two <= 55 or 2221 <= four <= 2720 or four == 6011 or two in (65, 62)
            or 644 <= three <= 649 or 3528 <= four <= 3589)


def _digits_of(token: str) -> str:
    t = token.lower()
    if t[0].isdigit():
        return t
    if t.startswith(("double", "triple")):
        return _DIGIT_WORDS[re.split(r"[ -]", t)[1]] * (2 if t.startswith("double") else 3)
    return _DIGIT_WORDS[t]


def _digit_runs(t: str) -> list[list[tuple[int, int, str, bool]]]:
    """Digit groups and spoken digits that follow each other: lists of (start, end, digits, typed as digits)"""
    runs: list[list[tuple[int, int, str, bool]]] = []
    prev_end = -1
    for m in _DIGIT_ITEM_RE.finditer(t):
        item = (m.start(), m.end(), _digits_of(m.group(0)), m.group(0)[0].isdigit())
        if runs and _DIGIT_GAP.fullmatch(t, prev_end, m.start()):
            runs[-1].append(item)
        else:
            runs.append([item])
        prev_end = m.end()
    return runs


def _valid(digits: str) -> bool:
    return 13 <= len(digits) <= 19 and digits[0] in "23456" and len(set(digits)) > 1 and _luhn(digits)


def _layout_cards(items: list[tuple[int, int, str, bool]]) -> list[tuple[int, int]]:
    """Parts of a run written the way a card is written: (first item, one past the last item)"""
    out, i = [], 0
    while i < len(items):
        for n in _LAYOUT_SIZES:
            part = items[i:i + n]
            digits = "".join(d for _, _, d, _ in part)
            if len(part) == n and all(typed for _, _, _, typed in part) \
                    and tuple(len(d) for _, _, d, _ in part) in _CARD_LAYOUTS and _valid(digits) and _network(digits):
                out.append((i, i + n))
                i += n - 1
                break
        i += 1
    return out


def _phone_shaped(items: list[tuple[int, int, str, bool]]) -> bool:
    """The run holds a phone number written 3-3-4 (with a ZIP code, a house number or an extension around it)"""
    sizes = tuple(len(d) if typed else 0 for _, _, d, typed in items)
    return any(sizes[i:i + 3] == _PHONE_GROUPS for i in range(len(sizes) - 2))


def _nearest(t: str, start: int) -> str:
    """What the nearest naming word in the 60 characters before the number says it is: pay, label, phone or ''"""
    before = t[max(0, start - 60):start]
    last = {kind: max((m.end() for m in rx.finditer(before)), default=-1)
            for kind, rx in (("pay", _PAY_WORD), ("label", _LABEL_WORD), ("phone", _PHONE_WORD))}
    kind = max(last, key=lambda k: last[k])
    return kind if last[kind] >= 0 else ""


def _named(t: str, part: list[tuple[int, int, str, bool]], context: bool) -> bool:
    """A digit run that is not written like a card is one only when the words say so. A phone number with a ZIP code,
    a house number or an extension is 13 to 15 digits long and one in ten passes the checksum, so:
    - 13 to 15 digits: the number must start like a card of that length, and a payment word must stand right next to it;
    - 16 and more: the nearest payment, label or phone word before it decides; with none, a payment word right after it,
      or one the customer said in the turn before (`context`). Digits said one by one get that benefit only at exactly
      16 digits starting like a card: no phone number with a ZIP code reads that way."""
    start, end = part[0][0], part[-1][1]
    digits = "".join(d for _, _, d, _ in part)
    before = t[max(0, start - 60):start]
    if _PAY_ADJACENT.search(before):
        return True
    nearest = _nearest(t, start)
    if len(digits) < 16:
        if not _network(digits):
            return False
        strong = [m for m in _PAY_WORD.finditer(before)]
        gap = before[strong[-1].end():] if strong else None
        if gap is not None and len(gap) <= 25 and nearest == "pay" and not _SENTENCE_STOP.search(gap):
            return True
        return bool(_PAY_AFTER.match(t, end))
    if nearest:
        return nearest == "pay"
    if _PAY_WORD.search(t[end:end + 30]):
        return True
    one_by_one = all(len(d) == 1 or not typed for _, _, d, typed in part)
    return context and _network(digits) and (not one_by_one or len(digits) == 16)


def _amex_unbroken(t: str, part: list[tuple[int, int, str, bool]]) -> bool:
    """15 digits typed in one piece that start 34 or 37 and pass the checksum: an American Express number, unless the
    words before it call it something else (a phone number, a policy, an IMEI)"""
    if len(part) != 1 or not part[0][3] or len(part[0][2]) != 15:
        return False
    return _valid(part[0][2]) and _network(part[0][2]) and _nearest(t, part[0][0]) in ("", "pay")


def _line(line: Any) -> tuple[str, str]:
    if isinstance(line, dict):
        who = str(line.get("who") or line.get("direction") or "customer")
        return ("assistant" if who in ("assistant", "outbound") else "customer"), str(line.get("text") or line.get("body") or "")
    return "customer", str(line or "")


def payment_context(*lines: Any) -> bool:
    """A payment was named in these lines (the turn before), so a number that follows may be a card number. Each line
    is a transcript entry ({"who", "text"}), an SMS row ({"direction", "body"}) or the customer's words as a string.
    Only the customer's words count, or a question of ours about a card; our own stop sentence and a statement such
    as "We accept cash, check or card on site" do not."""
    for line in lines:
        who, text = _line(line)
        if not _PAY_WORD.search(text):
            continue
        if who == "customer" or ("?" in text and PAYMENT_STOP_TEXT not in text and PAYMENT_STOP_TEXT_ES not in text):
            return True
    return False


def scrub_sensitive(text: str | None, context: bool = False) -> str:
    """`text` with payment card numbers and Social Security numbers replaced by CARD_REMOVED / SSN_REMOVED (and, next
    to a removed card, its security code or expiry date). `context` = a payment word was said in the turn before
    (`payment_context`). Everything else is returned as it was: phone numbers, ZIP codes, addresses, dates, times,
    prices and reference numbers are never touched."""
    t = str(text or "")
    if sum(ch.isdigit() for ch in t) < 9 and not re.search(rf"\b{_WORD}\b", t, re.I):
        return t
    spans: list[tuple[int, int, str]] = []

    def free(start: int, end: int) -> bool:
        return not any(a < end and start < b for a, b, _ in spans)

    for m in _SSN_DASHED.finditer(t):
        area, group, serial = m.group(1), m.group(3), m.group(4)
        real = area not in ("000", "666") and area[0] != "9" and group != "00" and serial != "0000"
        before = t[max(0, m.start() - 60):m.start()]
        if _SSN_WORD.search(before) or _SSN_SOCIAL.search(before) or (real and not _SSN_LABEL.search(before)):
            spans.append((m.start(), m.end(), SSN_REMOVED))
    for run in _digit_runs(t):
        start, end = run[0][0], run[-1][1]
        if not free(start, end):
            continue
        before = t[max(0, start - 60):start]
        if sum(len(d) for _, _, d, _ in run) == 9 and (_SSN_WORD.search(before) or _SSN_SOCIAL.search(before)):
            spans.append((start, end, SSN_REMOVED))
            continue
        for i, j in _layout_cards(run):
            near = t[max(0, run[i][0] - 30):run[i][0]]
            label = [m for m in _LABEL_WORD.finditer(near) if not _LABEL_GENERIC.fullmatch(m.group(0))]
            if label and not _PAY_WORD.search(near[label[-1].end():]) and not _PAY_ADJACENT.search(near):
                continue   # "policy number 4000 ...", "member id 6011 ...": an identifier that only looks like a card
            spans.append((run[i][0], run[j - 1][1], CARD_REMOVED))
        if not free(start, end):
            continue
        if _phone_shaped(run):
            continue   # a phone number written 3-3-4, with whatever stands around it, is never a card
        # not written like a card: the whole run, or each sentence of it, when the words name it as a card
        parts, part = [], [run[0]]
        for prev, item in zip(run, run[1:]):
            if _SENTENCE_GAP.fullmatch(t, prev[1], item[0]):
                parts.append(part)
                part = []
            part.append(item)
        parts.append(part)
        for part in ([run] if len(parts) == 1 else [run, *parts]):
            digits = "".join(d for _, _, d, _ in part)
            a, b = part[0][0], part[-1][1]
            if not free(a, b):
                continue
            if (_valid(digits) and (_named(t, part, context) or _amex_unbroken(t, part))) \
                    or (len(digits) in (15, 16) and _CARD_INTRO.search(t[max(0, a - 40):a])):
                spans.append((a, b, CARD_REMOVED))
    if not spans:
        return t
    out, at = [], 0
    for start, end, token in sorted(spans):
        out += [t[at:start], token]
        at = end
    t = "".join(out) + t[at:]
    if CARD_REMOVED in t:   # the card's security code / expiry: when named, or written right after the number
        t = _CARD_EXTRA.sub(r"\1[removed]", t)
        t = _CARD_NEXT.sub(lambda m: m.group(1) + (m.group(2) or "/") + "[removed]"
                           + ((m.group(3) + "[removed]") if m.group(3) else ""), t)
    return t


def scrub_sensitive_deep(value: Any, context: bool = False) -> Any:
    """`scrub_sensitive` on every string inside a tool argument (lists and objects included)"""
    if isinstance(value, str):
        return scrub_sensitive(value, context)
    if isinstance(value, dict):
        return {k: scrub_sensitive_deep(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_sensitive_deep(v, context) for v in value]
    return value


def has_sensitive_removed(text: str | None) -> bool:
    return any(token in (text or "") for token in SENSITIVE_REMOVED)


# ---- relay calls (legal decisions 2026-11-27, item 19) -----------------------------------------------------------------
# A deaf or hard-of-hearing caller may call through a relay service: an operator reads the caller's typed words aloud
# and types ours back, so replies take longer. Once detected, the runtime doubles the silence wait for the rest of the
# call (app.voice); the voice prompt asks for short sentences (brain.RELAY_RULE).
RELAY_CALL = re.compile(r"\b(relay (call|service|operator|conversation)|telecommunications relay|video relay|ip relay|"
                        r"captioned (call|telephone|phone)|captel|tty|tdd|operator (for|with) a (deaf|hard of hearing))\b",
                        re.I)


def is_relay_call(text: str | None) -> bool:
    return bool(RELAY_CALL.search(text or ""))


# ---- contact details in free text (chat box: no caller id) -------------------------------------------

_PHONE_DIGITS = re.compile(r"\+?1?\s*\(?\d{3}\)?[\s.-]*\d{3}[\s.-]*\d{4}\b")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def us_display(e164: str | None) -> str:
    """+13125550142 -> (312) 555-0142 (anything else unchanged)."""
    m = re.fullmatch(r"\+1(\d{3})(\d{3})(\d{4})", str(e164 or ""))
    return f"({m.group(1)}) {m.group(2)}-{m.group(3)}" if m else str(e164 or "")


def find_phone(text: str) -> str | None:
    """A US phone number in free text, normalized to E.164 (+1XXXXXXXXXX), else None."""
    m = _PHONE_DIGITS.search(text or "")
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(0))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10 or digits[0] in "01":
        return None
    return "+1" + digits


# A call-back number that is not a full US number (tester call 2026-12-30: "333999000" was dropped without a word and
# the caller was promised a call to it). Asked for once on a call; then the owner reads what was given.
CALLBACK_NUMBER_ASK_NOTE = ("That is not a full US phone number (10 digits), so it was not saved. Ask once for the full "
                            "10-digit number, then call take_message again. If they do not give one, call take_message "
                            "with callback_phone null. Do not promise a call to the incomplete number.")
CALLBACK_NUMBER_SAVED_NOTE = ("The call-back number is not a full US phone number, so the team was told it is incomplete. "
                              "The message was saved. Do not promise a call to that number: say the team has the message "
                              "and the number they contacted us from.")
INCOMPLETE_NUMBER_LINE = "Caller gave an incomplete number: {digits}."
INCOMPLETE_NUMBER_LINE_BARE = "Caller gave an incomplete number."


def incomplete_number(given: str | None) -> str | None:
    """The digits of a call-back number that is not a full US number ("" when they were removed as a card / SSN);
    None when no number was given or it is a full one."""
    t = str(given or "")
    if find_phone(t):
        return None
    digits = re.sub(r"\D", "", t)
    if digits:
        return digits[:20]
    return "" if any(mark in t for mark in SENSITIVE_REMOVED) else None


def incomplete_number_line(digits: str) -> str:
    return INCOMPLETE_NUMBER_LINE.format(digits=digits) if digits else INCOMPLETE_NUMBER_LINE_BARE


# A name the caller spelled out ("S T S T", "S-T-S-T") is kept as one word ("Stst"); two letters may be initials ("J R").
_SPELLED = re.compile(r"(?<![A-Za-z])[A-Za-z](?:[\s.\-]+[A-Za-z](?![A-Za-z])){2,}\.?")


def join_spelled(name: str | None) -> str:
    text = str(name or "")

    def joined(m: re.Match) -> str:
        letters = re.sub(r"[^A-Za-z]", "", m.group(0))
        if len(letters) == 3 and re.match(r"\s+[A-Za-z]{2,}", text[m.end():]):
            return m.group(0)   # three letters before a surname are initials ("J. R. R. Tolkien"), not a spelled name
        return letters.capitalize()
    return _SPELLED.sub(joined, text).strip()


def find_email(text: str) -> str | None:
    m = _EMAIL.search(text or "")
    return m.group(0).lower() if m else None


_EMAIL_STRICT = re.compile(r"[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
                           r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,24}")


def valid_email(text: str) -> str | None:
    """The e-mail address when `text` is exactly one well-formed address (lower case), else None. Stricter than
    `find_email`: used for the address a video-call link is sent to, where "maya at gmail" or a half-heard address must
    be asked again, never stored."""
    t = (text or "").strip().strip("<>\"' ").rstrip(".,;")
    return t.lower() if len(t) <= 254 and _EMAIL_STRICT.fullmatch(t) else None


# ---- ZIP / service area -----------------------------------------------------------------------

ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def find_zip(text: str) -> str | None:
    m = ZIP_RE.search(text or "")
    return m.group(1) if m else None


def zip_in_area(zip_code: str | None, cfg: TenantConfig) -> bool:
    """A general account whose customers are not visited at their address has no area to enforce (`visits_customer`)."""
    if not cfg.business.service_area_zips or not visits_customer(cfg):
        return True
    return bool(zip_code) and zip_code in cfg.business.service_area_zips
