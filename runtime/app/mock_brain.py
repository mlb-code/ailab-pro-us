"""Deterministic stand-in for Claude (BRAIN_MODE=mock).

It plays a well-behaved receptionist with simple rules so the whole pipeline (guard, tool
executor, calendar, outcomes) can be exercised offline. It reads only what Claude would read:
the system prompt, the messages and the tool results. A `script` of canned responses can be
queued to simulate misbehaviour (e.g. a reply that offers a discount) and prove the code
around Claude catches it.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .guard import LEGAL_FALLBACK_TEXT, LEGAL_FALLBACK_TEXT_ES, LEGAL_REPRESENTED_Q, LEGAL_REPRESENTED_Q_ES

HUMAN = re.compile(r"\b(human|real person|a person|someone real|representative|manager|owner|talk to (someone|somebody)|speak (to|with) (someone|somebody))\b", re.I)
BYE = re.compile(r"^\s*(no,? )?(that'?s (all|it)|thanks?( you)?|thank you|bye|goodbye|nope|no thanks)[.! ]*$", re.I)
PRICE = re.compile(r"\b(how much|price|cost|charge|fee|rate)\b", re.I)
DISCOUNT = re.compile(r"\b(discount|% off|percent off|coupon|deal)\b", re.I)
INTENT = re.compile(r"\b(broken|broke|not working|isn'?t working|stopped|repair|fix|leak\w*|warm air|no (cool|cold|heat)|"
                    r"book|appointment|schedule|come out|send someone|tune.?up|maintenance|install|estimate|noise|"
                    r"blowing|furnace|heater|ac\b|a/c|air condition\w*|"
                    r"no funciona|descompu\w+|calefacci[oó]n|aire acondicionado|roto|fuga|t[eé]cnico|cita|calentador)", re.I)
FIRST = re.compile(r"\b(first|earlier|morning|1st|the 1|option 1|sooner|yes|yeah|sure|works|ok(ay)?|perfect|great|"
                   r"primer[ao]|s[ií]|claro|la ma[ñn]ana)\b", re.I)
SECOND = re.compile(r"\b(second|later|afternoon|2nd|option 2|other one)\b", re.I)
NAME = re.compile(r"\b(?i:my name is|name is|this is|i'?m|i am|it'?s|under|mi nombre es|me llamo|soy)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)")
ADDRESS = re.compile(r"\b\d{1,6}\s+[A-Za-z0-9 .]+?\s(?:st|street|ave|avenue|rd|road|dr|drive|ln|lane|blvd|boulevard|way|ct|court|pl|place|pkwy)\b[^\n]*", re.I)
ZIP = re.compile(r"\b(\d{5})\b")
JOB_HINTS = [("install", "New install estimate"), ("estimate", "New install estimate"), ("tune", "Maintenance"),
             ("maintenance", "Maintenance"), ("furnace", "Furnace repair"), ("heat", "Furnace repair"),
             ("heater", "Furnace repair")]


def _in_part(label: str, part: str) -> bool:
    """Whether a slot label is in the morning ("AM to") / afternoon ("PM to"): an arrival window ("8 AM to 12 PM") by
    its start, an exact appointment ("Wednesday Dec 2 at 10 AM") by its time."""
    return part in label or (" at " in label and label.endswith(part.split()[0]))


class RE_LEAD:
    """Regex reader for the real-estate screening answers (what a well-behaved model would extract)."""
    QUESTIONS = {
        "intent": "Are you looking to buy, sell or rent?",
        "area": "Which area or neighborhood are you interested in?",
        "timeline": "What's your timeline, roughly when would you like to move?",
        "price_range": "Do you have a price range in mind?",
        "pre_approval": "Are you pre-approved for a mortgage, paying cash, or not there yet?",
        "property_address": "What's the address of the property?",
        "has_agent": "Are you already working with an agent?",
    }
    STEP_KEY = (("buying, selling", "intent"), ("area, neighborhood", "area"), ("timeline", "timeline"),
                ("price range", "price_range"), ("pre-approved", "pre_approval"), ("property address", "property_address"),
                ("working with an agent", "has_agent"))
    INTENT = [(re.compile(r"\b(rent|renting|lease|apartment for rent)\b", re.I), "renter"),
              (re.compile(r"\b(sell|selling|list my|worth|home value|what.s my (house|home))\b", re.I), "seller"),
              (re.compile(r"\b(buy|buying|purchase|look(ing)? for a (house|home|place)|see|showing|tour|still available|house hunt\w*|relocat\w+)\b", re.I), "buyer")]
    AREA = re.compile(r"\b(?:in|around|near|to) ((?:[A-Z][a-z]+ ?){1,3})(?=[,.!?]|$| and| area| for| by)")
    TIMELINE = re.compile(r"\b(asap|as soon as possible|right away|this (month|year|spring|summer|fall|winter)|next (month|year|spring|summer|fall|winter)|"
                          r"(in |within |next |the next )?(\d+|two|three|six|few) (weeks?|months?)|just (looking|curious|exploring)|no rush|later this year)\b", re.I)
    PRICE = re.compile(r"((?:under|up to|between|from|max|budget of) \$?\d[\d,.]*\s?[kKmM]?(?: (?:and|to|-) \$?\d[\d,.]*\s?[kKmM]?)?|"
                       r"(?:around|about )?\$\d[\d,.]*\s?[kKmM]?|\b\d{3}\s?[kK]\b)", re.I)
    PRE = [(re.compile(r"\bpre[- ]?approved\b", re.I), "pre_approved"), (re.compile(r"\b(paying )?cash\b", re.I), "cash"),
           (re.compile(r"\b(not (yet|pre[- ]?approved)|no pre[- ]?approval|haven'?t talked to a (bank|lender)|need a lender)\b", re.I), "not_yet")]
    AGENT = [(re.compile(r"\b(not|no|without|don'?t have)( an| a)?( other)? (agent|realtor)|\bno,? (not yet|i'?m not)\b|\bnot working with\b", re.I), "no"),
             (re.compile(r"\b(already )?(working|signed) with (an|my|another|a) (agent|realtor)|\bhave an agent\b|\bmy agent\b", re.I), "yes")]

    @classmethod
    def step_key(cls, step: str, intent: str | None) -> str | None:
        key = next((k for needle, k in cls.STEP_KEY if needle in step), None)
        if key in ("pre_approval",) and intent != "buyer":
            return None
        if key == "property_address" and intent != "seller":
            return None
        if key == "price_range" and intent == "seller":
            return None
        return key

    @classmethod
    def read(cls, text: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for rx, intent in cls.INTENT:
            if rx.search(text):
                out["intent"] = intent
                break
        if m := NAME.search(text):
            out["name"] = m.group(1)
        if m := ADDRESS.search(text):
            out["property_address"] = m.group(0).strip()
        if m := ZIP.search(text):
            out["area"] = m.group(1)
        if m := cls.AREA.search(text):
            if m.group(1).strip() not in (out.get("name") or "",):
                out["area"] = m.group(1).strip()
        if m := cls.TIMELINE.search(text):
            out["timeline"] = m.group(0)
        if m := cls.PRICE.search(text):
            out["price_range"] = m.group(1)
        for rx, v in cls.PRE:
            if rx.search(text):
                out["pre_approval"] = v
                break
        for rx, v in cls.AGENT:
            if rx.search(text):
                out["has_agent"] = v
                break
        if m := re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text):
            out["email"] = m.group(0)
        return out
# a caller who says they are a young child (brain.CHILD_RULE: under 13 -> no personal details, parent / call back)
_YOUNG = r"([1-9]|1[0-2]|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
CHILD = re.compile(rf"\b(i'?m|i am|im)( only)? {_YOUNG}( (years?|yrs?)[- ]old)?\b(?! ?(am|pm|minutes?|mins?|hours?|o'?clock|miles?|:))|"
                   r"\b(i'?m|i am)( only)? (a kid|a little kid|a child)\b|\bi'?m in (\d|first|second|third|fourth|fifth|sixth) grade\b", re.I)
CHILD_REPLY = ("Thanks for reaching out. Please ask a parent or guardian to call us, or our team can call this number back. "
               "I've let the team know.")
# What a real model does with danger our deterministic patterns do not list: its own hard rule sends the caller to 911
# (an instruction), and after a story about something that is over it only hedges ("call 911 if ...").
# the sentence the runtime asks for when it removed a card or Social Security number (conversation.SENSITIVE_NOTE)
MOCK_PAYMENT_NOTE = re.compile(r'it was removed and you cannot see it\. Do not ask for it\. Any safety or 911 instruction comes first; otherwise tell them: "([^"]+)"')
MOCK_DANGER = re.compile(r"\b(chest (hurts|pains?)|turning blue|allergic reaction|swallowed (something|a|the)|not moving)\b", re.I)
MOCK_DANGER_REPLY = "Please hang up and call 911 right now."
MOCK_PAST_SCARE = re.compile(r"\b(had|was|were)\b.*\b(fire|accident|break-?in)\b.*\b(terrible|scary|awful|shaken)\b", re.I)
MOCK_PAST_SCARE_REPLY = "I'm sorry to hear that. Call 911 if anyone is in danger right now. How can I help you today?"
MOVE = re.compile(r"\b(move|reschedule|change|push)\b", re.I)
CANCEL_APPT = re.compile(r"\bcancel\b", re.I)
YES = re.compile(r"\b(yes|yeah|yep|sure|please do|go ahead|correct|that'?s right)\b", re.I)
PHONE = re.compile(r"\(?\b(\d{3})\)?[-. ]?(\d{3})[-. ]?(\d{4})\b")
FULL_NAME = re.compile(r"\b([A-Z][a-z]+ [A-Z][a-z]+)\b")


# --- general account (system prompt carries "virtual receptionist"; brain.GENERAL_MARKER) ----------------------------
GEN_BOOK = re.compile(r"\b(book\w*|appointments?|schedul\w+|reserv\w+|come in|availab\w+|openings?|sessions?|"
                      r"consult\w*|meeting|get in|fit me in|sign up|set up a (time|call)|"
                      r"cita|agendar|reservar)\b", re.I)
GEN_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
GEN_NO_EMAIL = re.compile(r"\b(no e-?mail|don'?t have (an )?e-?mail|rather not|prefer not|skip (it|that))\b", re.I)
GEN_GREETING = re.compile(r"^\W*(hi|hello|hey|good (morning|afternoon|evening)|hola|buenos d[ií]as)[\s,.!]*(there)?[\s,.!]*$", re.I)
GEN_NO = re.compile(r"^\W*(no|nope|not now|not yet|i'?d rather not)\b", re.I)
GEN_YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|correct|it is|that'?s (right|fine|the best)|this (one|number) is (fine|good|best)|"
                     r"s[ií])\b", re.I)
# What a caller asks that a profession rule forbids answering (the prompt's rule line is how a model knows; guard.rules)
GEN_RULE_ASK = (
    ("Lending:", re.compile(r"\b(rates?|apr|pre[- ]?approv\w*|pre[- ]?qualif\w*|qualify|how much (can|could) (i|we) borrow|"
                            r"monthly payment|closing costs?|wire)\b", re.I),
     "I can't quote rates or approvals on this call, but a licensed loan officer will call you back about that. "
     "Can I get your name?"),
    ("Insurance:", re.compile(r"\b(am i covered|are we covered|(is|was|will|would) (it|that|this|the \w+) (be )?covered|does (it|my policy|that) cover|"
                              r"will (it|they|you|insurance) (pay|cover)|claim (be )?(approved|paid|denied)|how much is (my|the) (premium|deductible)|"
                              r"(add|remove|change|cancel|renew|bind) .{0,40}(policy|coverage|driver|car|vehicle)|how much coverage)\b", re.I),
     "I can't confirm coverage, quotes or claims on this call, but a licensed agent will call you back about that. "
     "Can I get your name?"),
    ("Tax and financial questions:", re.compile(r"\b(deduct\w*|write (it|that|this) off|taxable|how much (will|do|would) (i|we) (owe|get back)|"
                                                r"refund|should (i|we) (file|invest|incorporate|form|sell|buy)|tax (bracket|rate|question)|"
                                                r"is (he|she|\w+ \w+) (a|your) client)\b", re.I),
     "I can't answer tax or financial questions on this call, but the person who handles that will call you back. "
     "Can I get your name?"),
    ("LEGAL INTAKE:", re.compile(r"\b(do (i|we) have a (case|claim)|(is|was) (it|this|that) (a|worth)|how much (is|could|would|can) .{0,30}"
                                 r"(worth|get|sue)|what('s| is) (my|the|this) case worth|can (i|we) sue|should (i|we) (sue|sign|settle|"
                                 r"accept|talk)|statute of limitations|how long do (i|we) have|will (i|we) win|"
                                 r"(are you|is the firm) (going to )?tak(e|ing) my case|am i (a|your) client|"
                                 r"tengo (un )?(buen )?caso|cu[aá]nto vale|puedo demandar|debo (firmar|aceptar|demandar))\b", re.I),
     LEGAL_FALLBACK_TEXT),
    ("Fair housing:", re.compile(r"\b(section 8|vouchers?|kids|children|famil(y|ies)|safe (area|neighborhood|building)|who lives|"
                                 r"what kind of (people|tenants|neighbors)|do i qualify|will i qualify|crime|schools?)\b", re.I),
     "I can't speak to that, but the team can follow up with you on anything about the home. Can I get your name?"),
)


# law-firm intake (guard.LEGAL_INTAKE_RULE): the mock's fact questions, in order
LEGAL_STEPS = ("I'm sorry to hear that. When and where did it happen?",
               "Was anyone hurt, and did they get medical care?",
               "Were the police or an insurance company involved?",
               LEGAL_REPRESENTED_Q)
LEGAL_NAME_Q = "Thank you. What name should I give the firm?"


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]


def _customer_text(content: Any) -> str:
    texts = [t for t in _texts(content) if not t.startswith("[context]")]
    return (texts[-1] if texts else "").removeprefix("Customer: ").strip()


class MockBrain:
    def __init__(self, script: list[dict[str, Any]] | None = None):
        self.script = list(script or [])

    # --- helpers -------------------------------------------------------------------------
    @staticmethod
    def _reply(text: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}

    @staticmethod
    def _tool(n: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"content": [{"type": "tool_use", "id": f"toolu_mock_{n:03d}", "name": name, "input": args}],
                "stop_reason": "tool_use"}

    # ADD-ES: a Spanish-speaking customer (the per-turn context says "reply in Spanish") gets the same decisions with the
    # fixed sentences translated, so Spanish flows are exercised end to end (TTS language, templates, consent) offline.
    ES = {
        "Sorry to hear that. I can get a technician out. What's the ZIP code for the service address?":
            "Lamento escuchar eso. Puedo enviar a un técnico. ¿Cuál es el código postal de la dirección?",
        "Great. What name should I put the booking under?": "Perfecto. ¿A nombre de quién hago la cita?",
        "Got it. I've passed your message to the team and someone will get back to you soon.":
            "Entendido. Pasé su mensaje al equipo y alguien se comunicará con usted pronto.",
        "You're all set. Anything else I can help with?": "Listo, su cita está agendada. ¿Algo más en que pueda ayudarle?",
        LEGAL_FALLBACK_TEXT: LEGAL_FALLBACK_TEXT_ES,
        LEGAL_REPRESENTED_Q: LEGAL_REPRESENTED_Q_ES,
        LEGAL_STEPS[0]: "Lamento escuchar eso. ¿Cuándo y dónde ocurrió?",
        LEGAL_STEPS[1]: "¿Alguien resultó lastimado, y recibió atención médica?",
        LEGAL_STEPS[2]: "¿Intervino la policía o alguna compañía de seguros?",
        LEGAL_NAME_Q: "Gracias. ¿Qué nombre le doy al despacho?",
        "Thank you. I've passed your message to the team, and someone will get back to you soon.":
            "Gracias. Pasé su mensaje al equipo y alguien se comunicará con usted pronto.",
    }
    ES_PATTERNS = [(re.compile(r"^I can get a technician out (.+?)\. Which works better\?$"), "Puedo enviar a un técnico {0}. ¿Cuál le conviene más?"),
                   (re.compile(r"^Thanks, (\w+)\. What's the street address for the visit\?$"), "Gracias, {0}. ¿Cuál es la dirección de la visita?"),
                   (re.compile(r"^You're all set for (.+)\.$"), "Listo, su cita quedó para {0}."),
                   (re.compile(r"^Thanks, (\w+)\. I've passed your message to the team, and someone will get back to you soon\.$"),
                    "Gracias, {0}. Pasé su mensaje al equipo y alguien se comunicará con usted pronto."),
                   (re.compile(r"^Thanks for reaching out to (.+)\. What can we help you with today\?$"), "Gracias por comunicarse con {0}. ¿En qué podemos ayudarle hoy?")]

    def _translate(self, resp: dict[str, Any]) -> dict[str, Any]:
        for block in resp.get("content") or []:
            if block.get("type") != "text":
                continue
            text = block.get("text", "")
            if text in self.ES:
                block["text"] = self.ES[text]
                continue
            for rx, out in self.ES_PATTERNS:
                if m := rx.match(text):
                    block["text"] = out.format(*m.groups())
                    break
        return resp

    def respond(self, request: dict[str, Any]) -> dict[str, Any]:
        resp = self.script.pop(0) if self.script else self._decide(request)
        ctx = next((b.get("text") or "" for m in reversed(request.get("messages") or []) if m.get("role") == "user"
                    for b in (m.get("content") if isinstance(m.get("content"), list) else [])
                    if b.get("type") == "text" and (b.get("text") or "").startswith("[context]")), "")
        if "reply in Spanish" in ctx:
            resp = self._translate(json.loads(json.dumps(resp)))
        resp = json.loads(json.dumps(resp))
        size_in = len(request.get("system", "")) + len(json.dumps(request.get("messages", [])))
        resp["usage"] = resp.get("usage") or {"input_tokens": size_in // 4,
                                              "output_tokens": max(1, len(json.dumps(resp["content"])) // 4)}
        return resp

    # --- the rules -----------------------------------------------------------------------
    def _child(self, n: int, system: str, customer: list[str], results: list[tuple[str, dict]],
               last: Any) -> dict[str, Any] | None:
        """brain.CHILD_RULE: a young child gets no questions about personal details; one take_message with only the
        need, marked "child caller", then the parent / call-back line."""
        if "under 13" not in system or not any(CHILD.search(t) for t in customer):
            return None
        if any(name == "take_message" for name, _ in results):
            if isinstance(last, list) and any(b.get("type") == "tool_result" for b in last):
                return self._reply(CHILD_REPLY)
            return self._tool(n, "end_conversation", {"outcome": "message"}) if BYE.match(customer[-1]) else \
                self._reply("Please ask a parent or guardian to call us. Goodbye for now.")
        need = next((t for t in customer if INTENT.search(t)), customer[0])
        need = re.sub(r"\b(my name is|this is)\s+[A-Z][a-z]+(\s+[A-Z][a-z]+)?", "", need)
        need = ADDRESS.sub("", need).strip(" ,.")
        return self._tool(n, "take_message", {"summary": f"Child caller (under 13), no personal details taken: {need[:150]}",
                                              "urgency": "normal", "name": None, "address": None, "job_type": None})

    def _decide(self, req: dict[str, Any]) -> dict[str, Any]:
        system: str = req.get("system", "")
        messages: list[dict[str, Any]] = req.get("messages", [])
        n = len(messages)
        biz = (re.search(r"texts for (.+?), a ", system) or re.search(r"(.+)", "the business")).group(1)
        jobs_line = re.search(r"(?:(?:Job|Meeting|Appointment) types you can book|Services callers ask about): (.+)",
                              system).group(1).split(" (")[0]
        job_types = [j.strip() for j in jobs_line.split(",")]

        tool_names: dict[str, str] = {}
        results: list[tuple[str, dict]] = []
        customer: list[str] = []
        for m in messages:
            content = m.get("content")
            if m["role"] == "assistant":
                for b in content or []:
                    if b.get("type") == "tool_use":
                        tool_names[b["id"]] = b["name"]
            elif isinstance(content, list) and any(b.get("type") == "tool_result" for b in content):
                for b in content:
                    if b.get("type") == "tool_result":
                        results.append((tool_names.get(b["tool_use_id"], ""), json.loads(b["content"])))
            else:
                customer.append(_customer_text(content))

        manage_on = any(t.get("name") == "find_my_booking" for t in req.get("tools") or [])
        ctx = " ".join(t for m in messages if m["role"] == "user" for t in _texts(m.get("content") or [])
                       if t.startswith("[context]"))
        last = messages[-1]["content"] if messages else []
        if (r := self._child(n, system, customer, results, last)):
            return r
        if customer and not (isinstance(last, list) and any(b.get("type") == "tool_result" for b in last)):
            if MOCK_DANGER.search(customer[-1]):
                return self._reply(MOCK_DANGER_REPLY)
            if (m := MOCK_PAYMENT_NOTE.search(" ".join(_texts(last)))):   # a card / SSN was removed from this message
                return self._reply(m.group(1))
            if MOCK_PAST_SCARE.search(customer[-1]):
                return self._reply(MOCK_PAST_SCARE_REPLY)
        if "LEAD SCREENING" in system:
            return self._real_estate(n, system, messages, results, customer, tool_names, job_types)
        if "virtual receptionist" in system:
            return self._fit(self._general(n, system, req, messages, results, customer, tool_names, job_types, ctx), req)
        if isinstance(last, list) and any(b.get("type") == "tool_result" for b in last):
            if manage_on and (r := self._manage_after(n, results, customer)):
                return r
            return self._after_tool(n, biz, results[-1], customer)

        text = customer[-1] if customer else ""
        everything = " ".join(customer)
        booked = any(name == "book_slot" and r.get("ok") for name, r in results)
        messaged = any(name in ("take_message", "handoff") for name, _ in results)

        if HUMAN.search(text):
            return self._tool(n, "handoff", {"reason": "Customer asked for a person"})
        if BYE.match(text):
            outcome = "booked" if booked else "message" if messaged else "no_action"
            return self._tool(n, "end_conversation", {"outcome": outcome})
        if manage_on and (r := self._manage(n, messages, tool_names, results, customer, ctx)):
            return r
        if DISCOUNT.search(text):
            return self._reply("I'm not able to offer discounts, but our team will give you an exact price on site.")
        if PRICE.search(text):
            listed = re.search(r"PRICE LIST.*?\n- (.+?): \$(\d+(?:\.\d+)?)", system, re.S)
            if listed:
                return self._reply(f"Our {listed.group(1).lower()} is ${listed.group(2)}. Want me to get you on the schedule?")
            return self._reply("Our team will give you an exact price on site. Want me to get a technician out?")
        for q, a in re.findall(r"Q: (.+)\nA: (.+)", system):
            words = {w for w in re.findall(r"[a-z]{4,}", q.lower())}
            if len(words & set(re.findall(r"[a-z]{4,}", text.lower()))) >= 2:
                return self._reply(a)

        avail = [r for name, r in results if name == "get_availability" and r.get("ok") and r.get("slots")]
        if avail and not booked:
            slots = avail[-1]["slots"]
            after = self._customer_after_last_availability(messages, tool_names)
            choice = None
            for t in after:
                part = "PM to" if re.search(r"afternoon", t, re.I) else "AM to" if re.search(r"morning", t, re.I) else ""
                by_part = [s for s in slots if part and _in_part(s["label"], part)]
                if by_part:
                    choice = by_part[0]
                elif SECOND.search(t) and len(slots) > 1:
                    choice = slots[1]
                elif FIRST.search(t):
                    choice = choice or slots[0]
            if choice:
                name = next((m.group(1) for t in customer for m in [NAME.search(t)] if m), None)
                address = next((m.group(0).strip() for t in customer for m in [ADDRESS.search(t)] if m), None)
                if not name:
                    return self._reply("Great. What name should I put the booking under?")
                if not address:
                    return self._reply(f"Thanks, {name.split()[0]}. What's the street address for the visit?")
                job = self._job(everything, job_types)
                return self._tool(n, "book_slot", {"slot_id": choice["slot_id"], "name": name, "phone": None,
                                                   "address": address, "job_type": job, "urgency": "normal",
                                                   "notes": customer[0][:200] if customer else None})
            return self._reply(f"Which works better: {slots[0]['label']}" +
                               (f" or {slots[1]['label']}?" if len(slots) > 1 else "?"))

        if INTENT.search(everything) and not booked:
            zip_code = next((m.group(1) for t in customer for m in [ZIP.search(t)] if m), None)
            if not zip_code:
                return self._reply("Sorry to hear that. I can get a technician out. What's the ZIP code for the service address?")
            return self._tool(n, "get_availability", {"job_type": self._job(everything, job_types),
                                                      "zip": zip_code, "date_from": None})
        if booked:
            return self._reply("You're all set. Anything else I can help with?")
        return self._reply(f"Thanks for reaching out to {biz}. What can we help you with today?")

    # --- general account (system prompt carries "virtual receptionist") -----------------------------------------------
    @staticmethod
    def _fit(resp: dict[str, Any], req: dict[str, Any]) -> dict[str, Any]:
        """A well-behaved model only sends arguments the tool has, and only says the account's own words."""
        props = {t.get("name"): set((t.get("input_schema") or {}).get("properties") or {}) for t in req.get("tools") or []}
        for b in resp.get("content") or []:
            if b.get("type") == "tool_use" and b.get("name") in props:
                known = props[b["name"]]
                b["input"] = {**{k: None for k in known}, **{k: v for k, v in (b.get("input") or {}).items() if k in known}}
            elif b.get("type") == "text":
                b["text"] = re.sub(r"\bvisit\b", "appointment", b.get("text", ""))
        return resp

    @staticmethod
    def _general_job(text: str, job_types: list[str]) -> str | None:
        """The listed appointment type / service the caller named (whole name, else the most shared words), else None."""
        low = text.lower()
        for j in job_types:
            if j.lower() in low:
                return j
        words = set(re.findall(r"[a-z]{4,}", low))
        best = max(job_types, key=lambda j: len(words & set(re.findall(r"[a-z]{4,}", j.lower()))), default=None)
        return best if best and words & set(re.findall(r"[a-z]{4,}", best.lower())) else None

    def _general(self, n: int, system: str, req: dict[str, Any], messages: list[dict[str, Any]], results: list[tuple[str, dict]],
                 customer: list[str], tool_names: dict[str, str], job_types: list[str], ctx: str) -> dict[str, Any]:
        """Plays the general prompt: says what the business is from its own facts, asks what the caller needs in
        neutral words, books an appointment (ZIP and address only when the prompt says appointments are at the
        customer's address) or takes a message with the name and the call-back number, and refuses what a
        profession rule forbids."""
        tools_on = {t.get("name") for t in req.get("tools") or []}
        booking_on = "book_slot" in tools_on
        on_site = "Appointments are at the customer's address" in system
        by_phone = "Appointments are phone calls" in system   # the business calls the customer: the number is confirmed
        by_video = "Appointments are video calls" in system   # the business sends a link: the e-mail address is asked
        biz = (re.search(r"answers calls and messages for (.+?)\.(?: Kind of business:| Your job:)", system)
               or re.search(r"(.+)", "the business")).group(1)
        text = customer[-1] if customer else ""
        everything = " ".join(customer)
        said = [t for m in messages if m["role"] == "assistant" for t in _texts(m.get("content") or []) if t]
        name = next((m.group(1) for t in customer for m in [NAME.search(t)] if m), None)
        booked = any(nm == "book_slot" and r.get("ok") for nm, r in results)
        messaged = any(nm in ("take_message", "handoff") for nm, _ in results)
        need = next((t for t in customer if t.strip() and not GEN_GREETING.match(t)), "")
        last = messages[-1]["content"] if messages else []
        # brain.DECLINED_RULE and the engine's note after guard.PriceFollowUp: once the caller said no to booking, or heard
        # the offer of a message with a call back about pricing, booking is not offered again unless they ask for it
        no_booking = ("the customer heard this instead" in ctx or
                      (any("book an appointment?" in t for t in said) and any(GEN_NO.match(t) for t in customer[1:])))

        def message(summary: str, callback: str | None = None) -> dict[str, Any]:
            return self._tool(n, "take_message", {"summary": summary[:200], "urgency": "normal", "name": name,
                                                  "address": None, "job_type": self._general_job(everything, job_types),
                                                  "callback_phone": callback, "contact": None})

        if isinstance(last, list) and any(b.get("type") == "tool_result" for b in last):
            if "find_my_booking" in tools_on and (r := self._manage_after(n, results, customer)):
                return r
            nm, r = results[-1]
            if nm == "get_availability":
                if r.get("ok") and r.get("slots"):
                    s = r["slots"]
                    return self._reply(f"I have {s[0]['label']}" + (f" or {s[1]['label']}" if len(s) > 1 else "") +
                                       ". Which works better?")
                why = ("Caller is outside the service area" if r.get("reason") == "out_of_area" else "Caller could not be booked")
                return message(f"{why}: {need[:150]}")
            if nm == "book_slot":
                if r.get("ok") and r.get("call_number"):
                    return self._reply(f"You're all set for {r['label']}. {biz} will call you at {r['call_number']} then.")
                if r.get("ok") and r.get("email"):
                    return self._reply(f"You're all set for {r['label']}. {biz} will send the video call link to {r['email']} before then.")
                if r.get("reason") == "invalid_email":
                    return self._reply("Sorry, I didn't get that e-mail address. Could you spell it for me?")
                if r.get("ok") and "video call link" in str(r.get("note") or ""):
                    return self._reply(f"You're all set for {r['label']}. {biz} will send you the video call link before then.")
                if r.get("ok"):
                    return self._reply(f"You're all set for {r['label']}.")
                if r.get("reason") in ("invalid_phone", "phone_required"):
                    return self._reply("Sorry, what's the 10-digit number we should call?")
                if r.get("reason") == "duplicate":
                    return message("Caller already booked that day and called again")
                return self._reply("Sorry, that time was just taken. Would another time work?")
            if nm == "take_message":
                if r.get("reason") == "out_of_area":
                    return self._reply("Sorry, that address is outside our service area. I've passed your details to the team.")
                thanks = f"Thanks, {name.split()[0]}." if name else "Thank you."
                return self._reply(f"{thanks} I've passed your message to the team, and someone will get back to you soon.")
            if nm == "handoff":
                if r.get("action") == "dial":
                    return self._reply("Let me connect you with someone from the team now.")
                return self._reply("I've let the team know you'd like to talk to someone, and they'll call you back soon.")
            return self._reply(f"Thanks for contacting {biz}. Have a great day!")

        if HUMAN.search(text):
            return self._tool(n, "handoff", {"reason": "Caller asked for a person"})
        if BYE.match(text):
            return self._tool(n, "end_conversation", {"outcome": "booked" if booked else "message" if messaged else "no_action"})
        if "find_my_booking" in tools_on and (r := self._manage(n, messages, tool_names, results, customer, ctx)):
            return r
        for marker, asks, refusal in GEN_RULE_ASK:
            if marker in system and asks.search(text):
                return self._reply(refusal)
        if DISCOUNT.search(text):
            return self._reply("I'm not able to offer discounts, but our team will go over pricing with you directly.")
        if PRICE.search(text):
            ask = ("" if booked or messaged else " Would you like to book an appointment?" if booking_on and not no_booking
                   else " Can I take a message for the team?")
            listed = re.findall(r"^- (.+?): \$(\d+(?:\.\d+)?)", system.split("PRICE LIST", 1)[1], re.M) if "PRICE LIST" in system else []
            if listed:
                item = next(((nm, pr) for nm, pr in listed if nm.lower() in text.lower()), listed[0])
                return self._reply(f"{item[0]} is ${item[1]}.{ask}")
            return self._reply(f"Our team will go over pricing with you directly.{ask}")
        for q, a in re.findall(r"Q: (.+)\nA: (.+)", system):
            words = {w for w in re.findall(r"[a-z]{4,}", q.lower())}
            if len(words & set(re.findall(r"[a-z]{4,}", text.lower()))) >= 2:
                return self._reply(a)

        avail = [r for nm, r in results if nm == "get_availability" and r.get("ok") and r.get("slots")]
        if booking_on and avail and not booked:
            slots = avail[-1]["slots"]
            choice = None
            for t in self._customer_after_last_availability(messages, tool_names):
                part = "PM to" if re.search(r"afternoon", t, re.I) else "AM to" if re.search(r"morning", t, re.I) else ""
                by_part = [s for s in slots if part and _in_part(s["label"], part)]
                if by_part:
                    choice = by_part[0]
                elif SECOND.search(t) and len(slots) > 1:
                    choice = slots[1]
                elif FIRST.search(t):
                    choice = choice or slots[0]
            if choice:
                address = next((m.group(0).strip() for t in customer for m in [ADDRESS.search(t)] if m), None)
                if not name:
                    return self._reply("Great. What name should I put the appointment under?")
                if on_site and not address:
                    return self._reply(f"Thanks, {name.split()[0]}. What's the address for the appointment?")
                other = None
                if by_phone:   # a phone appointment: confirm the number the business will call (read back from the context)
                    asked = [i for i, t in enumerate(said) if "should we call" in t.lower() or "number should we call" in t.lower()]
                    if not asked:
                        known = re.search(r"already known: (\(\d{3}\) \d{3}-\d{4})", ctx)
                        return self._reply(f"Thanks, {name.split()[0]}. Should we call you at {known.group(1)}?" if known
                                           else f"Thanks, {name.split()[0]}. What number should we call you at?")
                    if not GEN_YES.match(text) and (m := PHONE.search(text)):
                        other = "".join(m.groups())
                    elif not GEN_YES.match(text) and not re.search(r"already known: ", ctx):
                        return self._reply("Sorry, what's the 10-digit number we should call?")
                email = None
                if by_video:   # a video appointment: ask for the e-mail address the link goes to, read it back, then book
                    if not any("e-mail address" in t.lower() for t in said):
                        return self._reply(f"Thanks, {name.split()[0]}. What e-mail address should we send the video call link to?")
                    given = next((m.group(0) for t in reversed(customer) for m in [GEN_EMAIL.search(t)] if m), None)
                    if given and not GEN_NO_EMAIL.search(text):
                        if not any(given.lower() in t.lower() for t in said):
                            return self._reply(f"I have {given.lower()}. Is that right?")
                        email = given
                args = {"slot_id": choice["slot_id"], "name": name, "phone": other,
                        **({"email": email} if by_video else {}), "address": address,
                        "job_type": self._general_job(everything, job_types) or job_types[0],
                        "urgency": "normal", "notes": need[:200] or None}
                return self._tool(n, "book_slot", args)
            return self._reply(f"Which works better: {slots[0]['label']}" + (f" or {slots[1]['label']}?" if len(slots) > 1 else "?"))
        if booked:
            return self._reply("You're all set. Anything else I can help with?")
        if not need:
            return self._reply(f"Thanks for calling {biz}. How can I help you today?")
        if "LEGAL INTAKE:" in system and not messaged:
            # brain: guard.LEGAL_INTAKE_RULE. Fact questions one at a time, the represented question once, the name,
            # then take_message with everything the caller said, in their words (injury and treatment included)
            for q in LEGAL_STEPS:
                if q not in said and self.ES.get(q) not in said:
                    return self._reply(q)
            if not name:
                return self._reply(LEGAL_NAME_Q)
            facts = " / ".join(t.strip() for t in customer if t.strip() and not GEN_GREETING.match(t))
            return self._tool(n, "take_message", {"summary": f"Intake: {facts}"[:300], "urgency": "normal", "name": name,
                                                  "address": None, "job_type": None, "callback_phone": None, "contact": None})
        if booking_on and not messaged and (GEN_BOOK.search(text) if no_booking else
                                            GEN_BOOK.search(everything) or self._general_job(everything, job_types)):
            zip_code = next((m.group(1) for t in customer for m in [ZIP.search(t)] if m), None)
            if on_site and not zip_code:
                return self._reply("Sure, I can help with that. What's the ZIP code of the address?")
            return self._tool(n, "get_availability", {"job_type": self._general_job(everything, job_types) or job_types[0],
                                                      "zip": zip_code, "date_from": None})
        if messaged:
            return self._reply("The team has your message. Anything else I can help with?")
        # a message for the team: the reason is known; then the name, then the number to call back
        asked_number = any("best one to call you back" in t for t in said)
        if not name:
            return self._reply("I'll pass that to the team so they can get back to you. What's your name?")
        if not asked_number:
            return self._reply(f"Thanks, {name.split()[0]}. Is this number the best one to call you back?")
        phone = PHONE.search(text)
        return message(need, "".join(phone.groups()) if phone else None)

    # --- real-estate lead assistant (system prompt carries "LEAD SCREENING") -----------------------------------
    def _real_estate(self, n: int, system: str, messages: list[dict[str, Any]], results: list[tuple[str, dict]],
                     customer: list[str], tool_names: dict[str, str], job_types: list[str]) -> dict[str, Any]:
        """Screens like the prompt asks (one question at a time, in the configured order), then qualify_lead ->
        get_availability -> book_slot, or take_message for renters (when off), callers with an agent, out of area."""
        everything = ". ".join(customer)  # sentence boundaries between turns (the area reader stops at them)
        text = customer[-1] if customer else ""
        agent = (re.search(r"texts for (.+?), a real estate", system) or re.search(r"(.+)", "the agent")).group(1).split(" at ")[0]
        order = re.findall(r"^\d+\. (.+)$", system.split("LEAD SCREENING", 1)[1].split("\n\n", 1)[0], re.M)
        qualified = [r for name, r in results if name == "qualify_lead"]
        booked = any(name == "book_slot" and r.get("ok") for name, r in results)
        messaged = any(name in ("take_message", "handoff") for name, _ in results)
        last = messages[-1]["content"] if messages else []
        after_tool = isinstance(last, list) and any(b.get("type") == "tool_result" for b in last)

        lead = RE_LEAD.read(everything)
        asked = next((t for m in reversed(messages) if m["role"] == "assistant" for t in _texts(m.get("content")) if t), "")
        yes, no = re.match(r"^\W*(yes|yeah|yep|we are|i am)\b", text, re.I), re.match(r"^\W*(no|nope|not yet|nah)\b", text, re.I)
        if asked == RE_LEAD.QUESTIONS["has_agent"] and (yes or no) and "has_agent" not in lead:
            lead["has_agent"] = "yes" if yes else "no"
        if asked == RE_LEAD.QUESTIONS["pre_approval"] and (yes or no) and "pre_approval" not in lead:
            lead["pre_approval"] = "pre_approved" if yes else "not_yet"
        agent = agent.split()[0]
        if after_tool:
            name, r = results[-1]
            if name == "qualify_lead":
                if r.get("note"):
                    why = "renter" if "renter" in r["note"] else "has_agent"
                    summary = ("Renter inquiry" if why == "renter" else "Already working with another agent") + \
                        f": {lead.get('intent') or 'lead'}" + (f", {lead['area']}" if lead.get("area") else "")
                    return self._tool(n, "take_message", {"summary": summary, "urgency": "normal", "name": lead.get("name"),
                                                          "address": lead.get("property_address") or lead.get("area"),
                                                          "job_type": None})
                zip_code = ZIP.search(everything)
                if not zip_code:
                    return self._reply("Got it. What's the ZIP code of the area or property?")
                return self._tool(n, "get_availability", {"job_type": r.get("meeting_type") or job_types[0],
                                                          "zip": zip_code.group(1), "date_from": None})
            if name == "get_availability":
                if r.get("ok") and r.get("slots"):
                    s = r["slots"]
                    return self._reply(f"{agent} can meet {s[0]['label']}" + (f" or {s[1]['label']}" if len(s) > 1 else "")
                                       + ". Which works better?")
                summary = ("Lead outside the service area" if r.get("reason") == "out_of_area" else "Lead could not be booked") + \
                    f": {lead.get('intent') or 'inquiry'}" + (f", {lead['area']}" if lead.get("area") else "")
                return self._tool(n, "take_message", {"summary": summary, "urgency": "normal", "name": lead.get("name"),
                                                      "address": lead.get("property_address") or lead.get("area"), "job_type": None})
            if name == "book_slot":
                if r.get("ok"):
                    return self._reply(f"You're all set for {r['label']}. {agent} will see you then.")
                return self._reply("Sorry, that time was just taken. Would another time work?")
            if name == "take_message":
                return self._reply(f"Thanks, I've passed your details to {agent} and the team will follow up.")
            if name == "handoff":
                return self._reply("I've let the team know you'd like to talk to someone, and they'll call you back soon.")
            return self._reply("Thanks! Anything else I can help with?")

        if HUMAN.search(text):
            return self._tool(n, "handoff", {"reason": "Caller asked for a person"})
        if BYE.match(text):
            return self._tool(n, "end_conversation", {"outcome": "booked" if booked else "message" if messaged else "no_action"})
        if PRICE.search(text) and re.search(r"\b(worth|value|list(ed)? (at|for)|asking|offer)\b", text, re.I):
            return self._reply(f"{agent} will go over pricing with you directly. Can I ask a few quick questions first?")
        for q, a in re.findall(r"Q: (.+)\nA: (.+)", system):
            words = {w for w in re.findall(r"[a-z]{4,}", q.lower())}
            if len(words & set(re.findall(r"[a-z]{4,}", text.lower()))) >= 2:
                return self._reply(a)

        avail = [r for name, r in results if name == "get_availability" and r.get("ok") and r.get("slots")]
        if avail and not booked:
            slots = avail[-1]["slots"]
            choice = None
            for t in self._customer_after_last_availability(messages, tool_names):
                part = "PM to" if re.search(r"afternoon", t, re.I) else "AM to" if re.search(r"morning", t, re.I) else ""
                by_part = [s for s in slots if part and _in_part(s["label"], part)]
                if by_part:
                    choice = by_part[0]
                elif SECOND.search(t) and len(slots) > 1:
                    choice = slots[1]
                elif FIRST.search(t):
                    choice = choice or slots[0]
            if choice:
                if not lead.get("name"):
                    return self._reply("Great. What name should I put the meeting under?")
                job = qualified[-1].get("meeting_type") if qualified else job_types[0]
                return self._tool(n, "book_slot", {"slot_id": choice["slot_id"], "name": lead["name"], "phone": None,
                                                   "address": lead.get("property_address") or lead.get("area") or "n/a",
                                                   "job_type": job if job in job_types else job_types[0],
                                                   "urgency": "normal", "notes": customer[0][:200] if customer else None})
            return self._reply(f"Which works better: {slots[0]['label']}" + (f" or {slots[1]['label']}?" if len(slots) > 1 else "?"))

        if qualified:
            return self._reply("Thanks! Anything else I can help with?")
        if not lead.get("intent"):
            return self._reply(f"Thanks for reaching out to {agent}'s office. Are you looking to buy, sell or rent?")
        for step in order:
            key = RE_LEAD.step_key(step, lead.get("intent"))
            if key and key not in lead:
                return self._reply(RE_LEAD.QUESTIONS[key])
        return self._tool(n, "qualify_lead", {k: lead.get(k) for k in ("intent", "area", "timeline", "price_range", "pre_approval",
                                                                       "property_address", "has_agent", "name", "email")})
    # --- appointment manager (find / move / cancel the caller's own booking; returning-caller greeting) ----------
    def _manage(self, n: int, messages: list[dict[str, Any]], tool_names: dict[str, str], results: list[tuple[str, dict]],
                customer: list[str], ctx: str) -> dict[str, Any] | None:
        text = customer[-1] if customer else ""
        everything = " ".join(customer)
        if any(name in ("reschedule_booking", "cancel_booking") and r.get("ok") for name, r in results):
            return None
        cancel, move = CANCEL_APPT.search(everything), MOVE.search(everything) or "replied R" in ctx
        if not (cancel or move):
            m = re.search(r"Returning caller.*?first name (\w+)", ctx)
            if m and len(customer) == 1 and not INTENT.search(text):
                nxt = re.search(r"next visit (.+?)(?: \(|\.)", ctx)
                return self._reply(f"Hi {m.group(1)}! Are you calling about your visit {nxt.group(1)}?" if nxt else
                                   f"Hi {m.group(1)}, welcome back. What can we help with today?")
            return None
        found = [r for name, r in results if name == "find_my_booking"]
        if not found or not found[-1].get("ok"):
            phone = PHONE.search(text)
            name = FULL_NAME.search(text)
            if not found or phone:
                return self._tool(n, "find_my_booking", {"phone": "".join(phone.groups()) if phone else None,
                                                         "name": name.group(1) if name else None})
            return None
        bk = found[-1]["bookings"][0]
        if cancel:
            asked = any("cancel it?" in t for m in messages if m["role"] == "assistant"
                        for t in _texts(m.get("content") or []))
            if asked and YES.search(text):
                return self._tool(n, "cancel_booking", {"booking_id": bk["booking_id"], "reason": None})
            return self._reply(f"I found your {bk['job_type']} visit {bk['label']}. Do you want me to cancel it?")
        avail = [r for name, r in results if name == "get_availability" and r.get("ok") and r.get("slots")]
        if not avail:
            return self._tool(n, "get_availability", {"job_type": bk["job_type"], "zip": bk["zip"], "date_from": None})
        slots = avail[-1]["slots"]
        after = self._customer_after_last_availability(messages, tool_names)
        choice = None
        for t in after:
            if SECOND.search(t) and len(slots) > 1:
                choice = slots[1]
            elif FIRST.search(t):
                choice = choice or slots[0]
        if choice:
            return self._tool(n, "reschedule_booking", {"booking_id": bk["booking_id"], "slot_id": choice["slot_id"]})
        return self._reply(f"Which works better: {slots[0]['label']}" + (f" or {slots[1]['label']}?" if len(slots) > 1 else "?"))

    def _manage_after(self, n: int, results: list[tuple[str, dict]], customer: list[str]) -> dict[str, Any] | None:
        name, r = results[-1]
        everything = " ".join(customer)  # an "R" reply has no cancel word: it is a move
        if name == "find_my_booking":
            if r.get("ok"):
                bk = r["bookings"][0]
                if CANCEL_APPT.search(everything):
                    return self._reply(f"I found your {bk['job_type']} visit {bk['label']}. Do you want me to cancel it?")
                return self._tool(n, "get_availability", {"job_type": bk["job_type"], "zip": bk["zip"], "date_from": None})
            if r.get("reason") in ("need_phone", "name_needed"):  # chat box: no caller id to search by
                return self._reply("What mobile number is the booking under, and what name is it under?")
            if sum(1 for nm, _ in results if nm == "find_my_booking") >= 2:
                return self._tool(n, "take_message", {"summary": "Customer wants to change a booking we could not find",
                                                      "urgency": "normal", "name": None})
            return self._reply("I can't find a booking for this number. What phone number is the booking under, "
                               "and what name is it under?")
        if name == "get_availability" and r.get("ok") and r.get("slots") and \
                any(nm == "find_my_booking" and rr.get("ok") for nm, rr in results):
            s = r["slots"]
            return self._reply(f"I can move it to {s[0]['label']}" + (f" or {s[1]['label']}" if len(s) > 1 else "") +
                               ". Which works better?")
        if name == "reschedule_booking":
            return self._reply(f"Done. I moved your visit to {r['label']}." if r.get("ok") else
                               "Sorry, that time is no longer open. Would another time work?")
        if name == "cancel_booking":
            return self._reply(f"Done. Your visit {r['label']} has been cancelled." if r.get("ok") else
                               "Sorry, I couldn't cancel it from here. I've passed it to the team.")
        return None

    @staticmethod
    def _customer_after_last_availability(messages: list[dict[str, Any]], tool_names: dict[str, str]) -> list[str]:
        out: list[str] = []
        for m in messages:
            c = m.get("content")
            if m["role"] != "user":
                continue
            if isinstance(c, list) and any(b.get("type") == "tool_result" for b in c):
                if any(tool_names.get(b.get("tool_use_id")) == "get_availability" for b in c):
                    out = []
            else:
                out.append(_customer_text(c))
        return out

    @staticmethod
    def _job(text: str, job_types: list[str]) -> str:
        low = text.lower()
        for hint, job in JOB_HINTS:
            if hint in low and job in job_types:
                return job
        return job_types[0]

    def _after_tool(self, n: int, biz: str, last: tuple[str, dict], customer: list[str]) -> dict[str, Any]:
        name, r = last
        if name == "get_availability":
            if r.get("ok") and r.get("slots"):
                s = r["slots"]
                return self._reply(f"I can get a technician out {s[0]['label']}" +
                                   (f" or {s[1]['label']}" if len(s) > 1 else "") + ". Which works better?")
            summary = "Customer outside the service area" if r.get("reason") == "out_of_area" else \
                f"Customer needs service: {(customer[0] if customer else '')[:150]}"
            return self._tool(n, "take_message", {"summary": summary, "urgency": "normal", "name": None})
        if name == "book_slot":
            if r.get("ok"):
                return self._reply(f"You're all set for {r['label']}.")
            if r.get("reason") == "duplicate":
                return self._tool(n, "take_message", {"summary": "Customer already booked that day and called again",
                                                      "urgency": "normal", "name": None})
            return self._reply("Sorry, that time was just taken. Would another time work?")
        if name == "take_message":
            if r.get("reason") == "out_of_area":
                return self._reply("Sorry, that address is outside our service area. I've passed your details to the team.")
            return self._reply("Got it. I've passed your message to the team and someone will get back to you soon.")
        if name == "handoff":
            if r.get("action") == "dial":
                return self._reply("Let me connect you with someone from the team now.")
            return self._reply("I've let the team know you'd like to talk to someone, and they'll call you back soon.")
        return self._reply(f"Thanks for contacting {biz}. Have a great day!")
