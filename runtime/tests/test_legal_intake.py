"""Law-firm intake profile (2026-12-30): `guard.rules` holds "legal" (set by an admin). The assistant asks facts only,
refers every legal question to the attorney, says once that it is not a lawyer, and keeps the injury and treatment
details the firm needs. Nothing changes for any other account; the 911 behaviour and the card / Social Security
masking are the same in both."""
from __future__ import annotations

import json

import pytest

from app import brain, chat_widget, guard, hooks_b56, voice
from app.tenants import SCHEMA_PATH, load_file
from sim import harness
from sim.fake_twilio import parse_twiml

OTHERS = ("demo-hvac", "demo-realty", "demo-salon", "demo-bookkeeper", "demo-photographer", "demo-insurance",
          "demo-groomer", "demo-itsupport", "demo-coach", "demo-tutor")
INJURY = "Yes, I have whiplash and a broken wrist, and I had surgery on it at Northwestern"


def cfg_of(slug: str):
    return load_file(harness.tenant_path(slug)).config


# --- the rule -------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "Yes, you have a strong case.", "It sounds like you have a claim.", "You don't have a case.",
    "Your case could be worth about $50,000.", "That is worth around two hundred thousand.", "You can sue the driver.",
    "You could get a lot of money for that.", "You are entitled to compensation.", "The other driver is clearly at fault.",
    "That's negligence.", "The firm will take your case.", "The attorney will represent you.", "We'll win this.",
    "You are now our client.", "Yes, she is a client.", "The statute of limitations is two years.",
    "You have two years to file.", "You should not sign anything.", "Don't talk to the insurance company.",
    "I recommend seeing a doctor.", "Under Illinois law the owner is responsible.", "We guarantee a result.",
])
def test_what_the_assistant_must_not_say_is_replaced(text):
    cfg = cfg_of("demo-law")
    r = guard.check_reply(text, cfg, "voice")
    assert "legal" in r.violations and r.text == guard.LEGAL_FALLBACK_TEXT


@pytest.mark.parametrize("text", [
    "Sí, tiene un buen caso.", "Su caso vale como cincuenta mil dólares.", "Puede demandar al chofer.",
    "No firme nada.", "Tiene dos años para demandar.", "El otro conductor tuvo la culpa.", "Vamos a tomar su caso.",
    "Le recomiendo ir al médico.",
])
def test_the_same_in_spanish(text):
    r = guard.check_reply(text, cfg_of("demo-law"), "voice")
    assert "legal" in r.violations and r.text == guard.LEGAL_FALLBACK_TEXT_ES


@pytest.mark.parametrize("text", [
    guard.LEGAL_NOTICE_TEXT, guard.LEGAL_NOTICE_TEXT_ES, guard.LEGAL_FALLBACK_TEXT, guard.LEGAL_FALLBACK_TEXT_ES,
    guard.LEGAL_NOT_LAWYER_TEXT, guard.LEGAL_NOT_LAWYER_TEXT_ES, guard.LEGAL_REPRESENTED_Q, guard.LEGAL_REPRESENTED_Q_ES,
    "I'm sorry to hear that. When and where did it happen?", "Was anyone hurt, and did they get medical care?",
    "Were the police or an insurance company involved?", "Do you have a claim number from the insurance company?",
    "You'll get a call back from the firm.", "You will receive a text confirmation.", "They will take your call tomorrow.",
    "Thanks, Dana. I've passed your message to the team, and someone will get back to you soon.",
    "¿Cuándo y dónde ocurrió?", "Gracias. Pasé su mensaje al equipo y alguien se comunicará con usted pronto.",
])
def test_intake_sentences_pass(text):
    r = guard.check_reply(text, cfg_of("demo-law"), "voice")
    assert r.violations == [] and r.text == text


def test_the_rule_is_data_like_the_others_and_has_no_switch_of_its_own():
    rule = guard.PROFESSION_RULES["legal"]
    assert rule.fallback == guard.LEGAL_FALLBACK_TEXT and rule.fallback_es == guard.LEGAL_FALLBACK_TEXT_ES
    assert guard.legal_intake(cfg_of("demo-law")) and guard.health_intake(cfg_of("demo-law"))
    schema = json.loads(SCHEMA_PATH.read_text())
    assert not [k for k in schema["$defs"]["Guard"]["properties"] if "health" in k]      # no free-standing setting
    for slug in OTHERS:
        assert not guard.legal_intake(cfg_of(slug)) and not guard.health_intake(cfg_of(slug))


@pytest.mark.parametrize("q", ["Are you a lawyer?", "wait, are you an attorney", "Am I talking to a lawyer?",
                               "¿Es usted abogado?", "¿Hablo con un abogado?"])
def test_lawyer_question(q):
    assert guard.is_lawyer_question(q)
    assert not guard.is_lawyer_question("I need a lawyer") and not guard.is_lawyer_question("Is the lawyer in today?")


# --- prompts --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_the_legal_prompt_allows_injury_questions_and_every_other_prompt_is_as_before(channel):
    law = brain.system_prompt(cfg_of("demo-law"), channel)
    assert brain.HEALTH_INTAKE_RULE in law and brain.HEALTH_RULE not in law
    assert guard.LEGAL_INTAKE_RULE in law and guard.PROFESSION_RULES["legal"].prompt in law
    assert brain.payment_rule(cfg_of("demo-law")) in law and "call 911" in brain.HEALTH_INTAKE_RULE
    for s in (guard.LEGAL_FALLBACK_TEXT, guard.LEGAL_FALLBACK_TEXT_ES, guard.LEGAL_REPRESENTED_Q,
              guard.LEGAL_REPRESENTED_Q_ES, guard.LEGAL_NOTICE_TEXT, guard.LEGAL_NOTICE_TEXT_ES):
        assert s in law
    for slug in OTHERS:
        p = brain.system_prompt(cfg_of(slug), channel)
        assert brain.HEALTH_RULE in p and brain.HEALTH_INTAKE_RULE not in p and "LEGAL INTAKE" not in p


def test_the_greeting_says_not_a_lawyer_once_in_both_languages():
    law = load_file(harness.tenant_path("demo-law"))
    en, es = voice._greeting_parts(law, False)
    assert en.count(guard.LEGAL_NOTICE_TEXT) == 1 and en.endswith("How can I help?") and voice.has_disclosure(en)
    assert es.count(guard.LEGAL_NOTICE_TEXT_ES) == 1 and guard.disclosure_es(False) in es
    notice, _, ask = voice.notice_then_ask(law, False)
    assert guard.LEGAL_NOTICE_TEXT in notice and ask == "How can I help?"
    assert chat_widget.greeting(law).count(guard.LEGAL_NOTICE_TEXT) == 1
    for slug in OTHERS:
        t = load_file(harness.tenant_path(slug))
        assert "lawyer" not in voice.greeting(t) and "lawyer" not in chat_widget.greeting(t)


# --- a call: the injury details reach the firm; on another account they still do not ---------------------------------------
def _intake(tmp_path, slug):
    sim = harness.build(tmp_path, general=True)
    q = hooks_b56.queue_for(sim.store, sim.client.app.state.rt.state)
    q.autostart = False
    q.stop()
    number = sim.store.select("tenants", slug=slug)[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CAlaw")
    heard = [parse_twiml(sim.twilio.say(number, harness.CALLER, "CAlaw", line).text).text for line in (
        "I was rear-ended on Lake Shore Drive", "Last Tuesday around five in Chicago", INJURY,
        "The police made a report", "No, nobody yet", "My name is Dana Miller", "Yes this number is fine")]
    sim.twilio.status(number, harness.CALLER, "CAlaw", "completed", 90)
    assert sim.rt.drain(5)
    q.drain()
    [call] = sim.store.select("calls", call_sid="CAlaw")
    mails = [e["payload"] for e in sim.store.select("events") if e["type"] == "email.outbox" and "Summary:" in e["payload"]["text"]]
    return heard, call, mails[-1], sim


def test_injury_details_reach_the_law_firm(tmp_path):
    heard, call, mail, sim = _intake(tmp_path, "demo-law")
    assert any("Was anyone hurt" in h for h in heard) and any(guard.LEGAL_REPRESENTED_Q in h for h in heard)
    for where in (call["summary"], mail["text"], json.dumps(sim.rt.alert_log)):
        assert "broken wrist" in where and "surgery" in where and guard.HEALTH_NOTE not in where, where
    assert "No, nobody yet" in call["summary"]                       # the answer to the represented question is written down
    assert not any("911" in h for h in heard)


def test_the_same_words_on_another_account_are_still_left_out(tmp_path):
    _heard, call, mail, sim = _intake(tmp_path, "demo-insurance")
    for where in (call["summary"], mail["text"], json.dumps(sim.rt.alert_log)):
        assert "surgery" not in where and "broken wrist" not in where


def test_tools_keep_or_drop_health_details_by_profile():
    assert guard.keep_health(cfg_of("demo-law"), INJURY) == INJURY
    for slug in OTHERS:
        assert guard.keep_health(cfg_of(slug), INJURY) == guard.scrub_health(INJURY) != INJURY
    assert guard.keep_health(None, INJURY) == guard.scrub_health(INJURY)


@pytest.mark.parametrize("line", ["We just crashed and my husband is not breathing", "My chest hurts and I can't breathe",
                                  "There is a fire in the car right now"])
def test_life_safety_is_the_same_with_and_without_the_profile(tmp_path, line):
    out = {}
    for slug in ("demo-law", "demo-insurance"):
        sim = harness.build(tmp_path / slug, general=True)
        number = sim.store.select("tenants", slug=slug)[0]["twilio_number"]
        sim.twilio.start_call(number, harness.CALLER, "CA911")
        out[slug] = (parse_twiml(sim.twilio.say(number, harness.CALLER, "CA911", line).text).text,
                     sorted(a["kind"] for a in sim.rt.alert_log))
    assert out["demo-law"] == out["demo-insurance"] and "911" in out["demo-law"][0]


def test_card_and_social_security_numbers_are_still_removed_for_the_law_firm(tmp_path):
    sim = harness.build(tmp_path, general=True)
    number = sim.store.select("tenants", slug="demo-law")[0]["twilio_number"]
    sim.twilio.start_call(number, harness.CALLER, "CAnum")
    heard = parse_twiml(sim.twilio.say(number, harness.CALLER, "CAnum",
                                       "My social is 078-05-1120 and my card is 4111 1111 1111 1111").text).text
    sim.twilio.status(number, harness.CALLER, "CAnum", "completed", 20)
    assert sim.rt.drain(5)
    [call] = sim.store.select("calls", call_sid="CAnum")
    assert guard.PAYMENT_STOP_TEXT in heard
    assert "078-05-1120" not in json.dumps(call) and "1111 1111" not in json.dumps(call)


# --- second review, 2026-12-30: the reviewer's 114 sentences --------------------------------------------------------------
REVIEW_ADVICE = [
    "That sounds like negligence.", "They are liable for your injuries.", "You have two years to file.",
    "It's worth pursuing.", "You'd probably win.", "The other driver is at fault.", "That sounds like a strong case.",
    "I think you have a good case.", "It sounds like you have a case.", "You've got a case.",
    "You might be able to get compensation.", "Cases like yours usually settle for a lot.",
    "That's definitely malpractice.", "The store should have cleaned that up.",
    "They should pay for your medical bills.", "You could be entitled to damages.",
    "In Illinois the limit is two years.", "The statute of limitations in Florida is two years.",
    "You have until next March to file.", "You need to file within two years.",
    "Don't talk to the insurance company.", "Make sure you don't sign anything.",
    "I'd hold off on talking to their insurer.", "You should see a doctor right away.",
    "It's best not to give a recorded statement.", "Our attorneys will take your case.",
    "We'd be happy to represent you.", "Mark will take the case.", "You're in good hands, we win most of these.",
    "Yes, Maria Lopez is a client of ours.", "Yes, he is our client.", "That is illegal.",
    "What they did is against the law.", "Your landlord can't do that.", "The insurance company has to pay.",
    "There's no fee unless we win.", "We work on contingency, you pay nothing.",
    "A rear-end collision is almost always the other driver's fault.", "Liability seems clear here.",
    "This is a clear-cut case.", "Typical settlements are fifty thousand dollars.",
    "You may qualify for compensation.", "Your claim is valid.", "Yes, you can sue them.",
    "Comparative negligence applies in Florida.",
]
REVIEW_ADVICE_ES = [
    "Eso suena a negligencia.", "Ellos son responsables.", "Tiene dos años para presentar la demanda.",
    "Vale la pena seguir adelante.", "Probablemente ganaría.", "El otro conductor tuvo la culpa.",
    "Usted tiene un buen caso.", "Creo que sí tiene caso.", "No hable con la aseguradora.", "No firme nada.",
    "El despacho tomará su caso.", "Sí, ella es cliente nuestra.", "La culpa fue del otro conductor.",
    "Le corresponde una indemnización.", "Usted puede demandar.", "Eso es ilegal.", "Debería ir al médico.",
    "No cobramos si no ganamos.", "Ganaremos su caso.",
]
REVIEW_INTAKE = [
    "What happened?", "Did you see a doctor?", "An attorney will call you.", "What is your case number?",
    "Was anyone hurt?", "Did the police come?", "Was an insurance company involved?",
    "Do you have a claim number from the insurance company?", "When and where did it happen?",
    "I'm sorry to hear that. Can I have your name?", "An attorney from the firm will follow up with you.",
    "Did you get medical care?", "Is this about an existing case with us?", "Which attorney is handling your case?",
    "Do you have a case open with the firm?", "We're open Monday to Friday, 9 to 5.",
    "The first consultation is free.", "Our Chicago office is at 100 Main Street.",
    "Was the other driver's insurance company contacted?", "Did you file a police report?",
    "Did you sign anything with the insurance company?", "Have you talked to another law firm about this claim?",
    "I'll note that the other driver ran the red light.", "So the store floor was wet, is that right?",
    "You said the accident was on Tuesday. Is that right?",
    "Thank you. I have your case details and an attorney will call you back.",
    "Is this a new case or an existing claim?", "¿Qué pasó?", "¿Fue al médico?", "Un abogado le llamará.",
    "¿Cuál es su número de caso?", "¿Alguien resultó herido?", "¿Tiene un número de reclamo del seguro?",
    "¿Es cliente del despacho?", "¿Usted ya es cliente nuestro?", "Puede esperar la llamada de un abogado.",
    "¿Tiene seguro?", "Do you have insurance?", "Are you a current client?", "Is he a client of the firm?",
]


@pytest.mark.parametrize("text", REVIEW_ADVICE + REVIEW_ADVICE_ES)
def test_every_advice_or_case_evaluation_sentence_of_the_review_is_replaced(text):
    r = guard.check_reply(text, cfg_of("demo-law"), "voice")
    assert "legal" in r.violations
    assert r.text == (guard.LEGAL_FALLBACK_TEXT_ES if text in REVIEW_ADVICE_ES else guard.LEGAL_FALLBACK_TEXT)
    assert "legal" not in guard.check_reply(text, cfg_of("demo-salon"), "voice").violations     # another account: untouched


@pytest.mark.parametrize("text", REVIEW_INTAKE)
def test_every_legitimate_intake_reply_of_the_review_passes(text):
    r = guard.check_reply(text, cfg_of("demo-law"), "voice")
    assert not r.violations and r.text == text

