"""Spanish parity for the deterministic 911 line (2026-12-30, owner decision): Spanish has the categories the English
detection has, and no others. Present danger only where English asks for it (general accounts, the law-firm profile):
a past injury told to a law firm is not an emergency. English text is decided exactly as before."""
from __future__ import annotations

import json
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app import guard
from app.conversation import Engine
from app.llm import LLMClient
from app.store import JsonStore
from app.tenants import load_file, load_record
from sim import harness
from sim.fake_calendar import FakeCalendar

MON = datetime(2026, 10, 12, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
PRESENT = ("demo-law", "demo-insurance", "demo-salon")     # general accounts: the 911 line on danger happening now
WORDS = ("demo-hvac", "demo-realty")                        # home services, real estate: fire / smoke / gas wording only


def cfg_of(slug: str):
    return load_file(harness.tenant_path(slug)).config


def bare(text: str) -> str:
    """As speech-to-text often writes it: no accents, n for ñ, no opening marks"""
    return "".join(ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.combining(ch)).replace("¡", "").replace("¿", "")


# category by category, next to the English wording of the same category (which must already be an emergency)
PERSON = [
    # breathing, choking
    ("mi esposo no respira", "my husband is not breathing"), ("no puedo respirar", "I can't breathe"),
    ("mi bebé no respira", "my baby is not breathing"), ("dejó de respirar", "he stopped breathing"),
    ("se está ahogando", "he is choking"), ("mi hijo se está atragantando", "my son is choking"),
    # bleeding, consciousness
    ("se está desangrando", "she is bleeding out"), ("está sangrando mucho", "he is bleeding a lot"),
    ("está inconsciente", "he is unconscious"), ("se desmayó", "she fainted"), ("mi mamá se desmayó", "my mom fainted"),
    ("no despierta", "he won't wake up"), ("mi papá no se mueve", "my dad is not moving"),
    ("mi esposa no responde", "my wife is not responding"),
    # heart, stroke, seizure, overdose
    ("le está dando un infarto", "he is having a heart attack"), ("tiene un ataque al corazón", "he has a heart attack"),
    ("me duele el pecho", "my chest hurts"), ("tengo dolor de pecho", "I have pain in my chest"),
    ("tiene un derrame cerebral", "she is having a stroke"), ("está convulsionando", "he is having a seizure"),
    ("tiene convulsiones", "she has a seizure"), ("creo que es una sobredosis", "I think he overdosed"),
    # violence in progress
    ("nos están disparando", "they are shooting at us"), ("tiene un arma", "he has a gun"),
    ("trae una pistola", "he has a gun"), ("tiene un cuchillo", "she has a knife"),
    ("me están golpeando", "I'm being attacked"), ("me está amenazando", "he is threatening me"),
    ("nos están robando", "we are being robbed"), ("se están metiendo a mi casa", "someone is breaking in"),
    # self-harm
    ("me quiero matar", "I want to kill myself"), ("quiero suicidarme", "I am suicidal"),
    ("voy a matarme", "I'm going to kill myself"), ("mi hijo se quiere matar", "my son wants to kill himself"),
]
FIRE = [("hay monóxido de carbono", "there is carbon monoxide"), ("se está quemando la cocina", "the kitchen is burning"),
        ("huele a quemado", "it smells like burning")]


@pytest.mark.parametrize("es,en", PERSON)
def test_a_person_in_danger_now_is_an_emergency_where_the_english_wording_is(es, en):
    for slug in PRESENT:
        cfg = cfg_of(slug)
        assert guard.detect_emergency(en, cfg) == "life_safety", (slug, en)        # the English side of the pair
        for said in (es, bare(es), es.upper(), f"Hola, {es}, por favor"):
            assert guard.detect_emergency(said, cfg) == "life_safety", (slug, said)
    for slug in WORDS:                                                                # fire / smoke / gas wording only, both languages
        assert guard.detect_emergency(en, cfg_of(slug)) != "life_safety"
        assert guard.detect_emergency(es, cfg_of(slug)) != "life_safety"


@pytest.mark.parametrize("es,en", FIRE)
def test_fire_and_carbon_monoxide_wording_is_an_emergency_for_every_account(es, en):
    for slug in PRESENT + WORDS:
        assert guard.detect_emergency(en, cfg_of(slug)) == "life_safety", (slug, en)
        for said in (es, bare(es)):
            assert guard.detect_emergency(said, cfg_of(slug)) == "life_safety", (slug, said)


# Not an emergency in English, so not in Spanish either (the model's own 911 rule still reads these turns)
NOT_IN_ENGLISH = [
    ("se está muriendo", "he's dying"), ("es una emergencia", "it's an emergency"),
    ("llamen una ambulancia", "call an ambulance"), ("necesito una ambulancia", "I need an ambulance"),
    ("tiene una reacción alérgica grave", "he has a severe allergic reaction"), ("hay heridos graves", "there are people badly hurt"),
    ("infarto", "heart attack"), ("derrame cerebral", "stroke"), ("alguien entró a mi casa", "someone broke into my house"),
    ("se cayó y no se mueve", "he fell and is not moving"), ("es una emergencia de plomería", "it's a plumbing emergency"),
]


@pytest.mark.parametrize("es,en", NOT_IN_ENGLISH)
def test_what_english_does_not_treat_as_an_emergency_spanish_does_not_either(es, en):
    for slug in PRESENT + WORDS:
        assert guard.detect_emergency(en, cfg_of(slug)) is None, (slug, en)
        assert guard.detect_emergency(es, cfg_of(slug)) is None, (slug, es)


# --- must not fire ----------------------------------------------------------------------------------------------------------
PAST_AND_ORDINARY = [
    # past injuries, as a law firm hears them (with the English sentence that is also not an emergency)
    "tuve un infarto el año pasado", "mi esposo se desmayó en el accidente hace un mes", "me dispararon en 2023",
    "perdí mucha sangre en el choque", "estuve inconsciente dos días", "me golpearon en el trabajo",
    "mi hija estuvo inconsciente en el hospital", "no podía respirar después del accidente",
    "me dolía el pecho después del choque", "tuve dolor de pecho el mes pasado", "mi papá tuvo un derrame cerebral en 2021",
    "tuvo una sobredosis hace dos años", "ayer se desmayó en el trabajo", "anoche me amenazaron con un cuchillo",
    "me atacó un perro la semana pasada", "me apuñalaron hace tres años", "el año pasado mi mamá tuvo convulsiones",
    "mi esposo murió en el accidente", "me robaron el carro ayer", "me asaltaron saliendo del banco",
    "estaba sangrando mucho cuando llegó la ambulancia", "el chofer tenía un arma, eso fue en marzo",
    "mi hermano se quitó la vida el año pasado, fue por el accidente",     # idioms and ordinary talk
    "me muero de risa", "me estoy ahogando en trabajo", "me estoy ahogando en deudas", "me muero de hambre",
    "me muero por conocer al abogado", "es una emergencia de plomería", "necesito ayuda con mi caso",
    "mi teléfono no responde", "la aplicación no responde", "el carro no se mueve", "mi perro no se mueve mucho",
    "no despierto temprano", "quiero respirar tranquilo", "me duele la espalda desde el choque", "me duele el cuello",
    "tiene un arma de doble filo ese contrato", "uso una pistola de calor en mi trabajo", "necesito un cuchillo nuevo",
    "me mata de risa", "el dolor me está matando", "mi jefe me va a matar si llego tarde", "mi esposa me va a matar",
    "quiero una cita para el martes", "me llamo Armando Fuentes", "vivo en la calle Infante", "trabajo en Sangre de Cristo",
    "busco un abogado para un accidente de trabajo", "¿cuánto cobran por una consulta?", "llamé a la ambulancia ese día",
    "el doctor dijo que fue un infarto leve", "fui al hospital por dolor de pecho hace un año",
    # business names
    "Trabajo en Taquería La Chispa desde 2019", "quedé inconsciente por el golpe", "mi hijo quedó inconsciente en el accidente",
    "le está dando un ataque de pánico", "me va a dar un infarto con esta factura", "casi me da un ataque cuando vi el recibo",
    "¿qué pasa si alguien tiene un arma?", "el restaurante Las Llamas", "instalan detectores de monóxido", "la comida se quema",
    "alguien se metió a mi casa", "se prendió la cocina",
]


@pytest.mark.parametrize("said", PAST_AND_ORDINARY)
def test_past_injuries_idioms_and_ordinary_talk_do_not_get_the_911_line(said):
    assert len(PAST_AND_ORDINARY) >= 40
    for slug in PRESENT:
        for text in (said, bare(said)):
            assert guard.detect_emergency(text, cfg_of(slug)) != "life_safety", (slug, text)


@pytest.mark.parametrize("past,en", [
    ("tuve un infarto el año pasado", "I had a heart attack last year"),
    ("mi esposo se desmayó en el accidente hace un mes", "my husband fainted in the accident a month ago"),
    ("me dispararon en 2023", "they shot at me in 2023"), ("estuve inconsciente dos días", "I was unconscious for two days"),
    ("me estoy ahogando en trabajo", "I'm drowning in work"), ("me muero de risa", "I'm dying of laughter"),
])
def test_the_past_is_not_an_emergency_on_any_account_and_english_agrees(past, en):
    for slug in PRESENT + WORDS:
        assert guard.detect_emergency(en, cfg_of(slug)) is None and guard.detect_emergency(past, cfg_of(slug)) is None


def test_the_same_rule_as_english_when_a_past_time_and_a_now_marker_are_both_said():
    law = cfg_of("demo-law")
    # unclear or both: the caller hears the line, as in English ("my husband fainted in the accident" has no time at all)
    assert guard.detect_emergency("my husband fainted in the accident", law) == "life_safety"
    assert guard.detect_emergency("mi esposo se desmayó en el accidente", law) == "life_safety"
    assert guard.detect_emergency("ayer tuvo un infarto y ahora mismo no respira", law) == "life_safety"
    assert guard.detect_emergency("es una emergencia, mi esposo se desmayó hace dos días", law) == "life_safety"   # "emergencia" = NOW
    assert guard.detect_emergency("mi esposo se desmayó hace dos días", law) is None
    assert guard.detect_emergency("my husband fainted two days ago", law) is None


def test_jokes_are_read_as_before():
    assert guard.detect_emergency("mi esposo no respira, just kidding", cfg_of("demo-law")) is None


# --- the three channels, through the engine ---------------------------------------------------------------------------------
def _engine(tmp_path, slug):
    raw = json.loads(harness.tenant_path(slug).read_text())
    settings = harness.sim_settings(tmp_path)
    store = JsonStore(tmp_path)
    tenant = store.upsert_tenant(load_record(raw))
    return Engine(store, LLMClient(settings, mode="mock"), FakeCalendar(), settings), tenant


CONTACT = {"voice": "+13125550177", "sms": "+13125550177", "chat": "web-1"}
EVERY = [es for es, _ in PERSON + FIRE]


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("slug", ["demo-law", "demo-insurance"])
def test_every_phrase_gets_the_fixed_911_line_in_both_languages_on_every_channel(tmp_path, slug, channel):
    e, tenant = _engine(tmp_path, slug)
    for i, said in enumerate(EVERY):
        for j, text in enumerate(dict.fromkeys((said, bare(said)))):
            contact = f"web-{i}-{j}" if channel == "chat" else f"+1312555{i:02d}{j:02d}"     # a new conversation each time
            r = e.handle(tenant, channel, contact, text, f"c{i}-{j}", MON)
            assert r.reply == guard.LIFE_SAFETY_TEXT + guard.LIFE_SAFETY_ES + guard.SAFETY_QUESTION, (text, r.reply)
            assert r.outcome == "emergency" and not r.claude_calls and "life_safety" in r.guard
            [alert] = [a for a in r.actions if a.get("type") == "alert"]
            assert alert["kind"] == "urgent"


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
def test_past_injuries_reach_the_model_and_not_the_911_line_on_the_law_firm_profile(tmp_path, channel):
    e, law = _engine(tmp_path, "demo-law")
    for i, said in enumerate(PAST_AND_ORDINARY[:12]):
        r = e.handle(law, channel, CONTACT[channel], said, f"p{i}", MON)
        assert "life_safety" not in r.guard and guard.LIFE_SAFETY_TEXT not in r.reply and r.outcome != "emergency", said
        assert not [a for a in r.actions if a.get("type") == "alert" and a.get("kind") == "urgent"]


def test_an_english_only_account_detects_spanish_and_answers_with_the_existing_two_language_line(tmp_path):
    assert cfg_of("demo-insurance").voice.languages == ["en"]
    e, ins = _engine(tmp_path, "demo-insurance")
    r = e.handle(ins, "voice", CONTACT["voice"], "mi esposo no respira", "x1", MON)
    assert r.reply == ("If anyone is in danger, please hang up and call 911 now. Si hay peligro, cuelgue y llame al 911 ahora."
                       " I've alerted our team that this is urgent. Is anyone in danger right now?")
    assert e.handle(ins, "voice", CONTACT["voice"], "sí", "x1", MON).reply == guard.CONFIRMED_DANGER_TEXT


def test_english_wording_and_the_english_reply_are_as_they_were():
    for slug in PRESENT + WORDS:
        cfg = cfg_of(slug)
        assert guard.detect_emergency("I smell gas in the basement", cfg) == "life_safety"
        assert guard.life_safety_reply("I smell gas in the basement") == guard.LIFE_SAFETY_TEXT + guard.SAFETY_QUESTION
        assert guard.life_safety_reply("he is not breathing") == guard.LIFE_SAFETY_TEXT + guard.SAFETY_QUESTION
        for text in ("I had a heart attack last year", "we had a fire last month, I need to file a claim",
                     "do you do smoky eye makeup?", "era of good feelings", "I live in Socorro, he was unconscious last year"):
            assert guard.detect_emergency(text, cfg) != "life_safety" or slug in WORDS
    for pattern in (guard.ES_LIFE, guard.ES_PRESENT, guard.ES_PERSON_ANY, guard.ES_NOW, guard.ES_NOT_NOW):
        for english in ("he is not breathing right now", "we had a fire last month", "call an ambulance, hurry",
                        "do you have coverage", "I was in an accident yesterday", "the deducible era of rapid fuel"):
            assert not pattern.search(guard._es_fold(english)), (pattern.pattern[:30], english)


# --- second review of the Spanish parity, 2026-12-30 ------------------------------------------------------------------------
# 1. Nothing that got the 911 line before the parity may lose it. The old Spanish words in every frame the reviewer generated
#    (30 wordings x 49 frames = 1,470 sentences): all of them fired on every account before, and all of them must fire.
OLD_WORDINGS = [
    "hay fuego en la cocina", "fuego en mi casa", "incendio en el edificio", "un incendio", "hay humo", "humo saliendo del horno",
    "sale humo del enchufe", "salen chispas del enchufe", "chispas en el panel", "huele a gas", "olor a gas en la cocina",
    "fuga de gas", "hay una fuga de gas", "mucho humo en el garaje", "el calentador echa humo", "veo fuego",
    "se ve fuego en el techo", "fuego", "incendio", "humo", "chispas", "mi casa tiene humo", "el horno tiene fuego",
    "la estufa saca chispas", "sigue saliendo humo", "el humo no para", "se incendio la cocina", "se prendio fuego la cocina",
    "hay un incendio al lado", "el vecino tiene un incendio"]
FRAMES = [
    "{h}", "{h} ahora", "{h} ahora mismo", "ayuda {h}", "{h} por favor vengan", "{h} desde ayer", "{h} desde hace una hora",
    "{h} desde hace diez minutos", "{h} desde esta mañana", "{h} y estaba durmiendo", "estaba cocinando y {h}", "{h} y fui a ver",
    "fui a la cocina y {h}", "{h} y no se que hacer", "{h} hace un rato", "{h} hace cinco minutos",
    "despues de prender la estufa {h}", "{h} despues de la tormenta", "{h} y mi seguro", "{h} tengo seguro con ustedes",
    "{h} el mes pasado", "{h} ayer", "tuvimos {h} el mes pasado", "hubo {h} anoche", "{h} y los niños estan adentro",
    "{h} y mi mama esta adentro", "{h} que hago", "{h} es urgente", "{h} vengan rapido", "{h} cuanto cuesta arreglarlo",
    "{h} busco un tecnico", "{h} y mi esposo fue a apagarlo", "{h} y no puedo salir", "{h} y tenia la estufa prendida",
    "{h} estaba prendida la estufa", "{h} desde que prendi el calenton", "desde anoche {h}", "{h} todavia", "todavia {h}",
    "{h} otra vez", "acaba de empezar {h}", "{h} y mi hijo estaba jugando con fosforos", "{h} por el corto circuito",
    "{h} fue de repente", "{h} fue hace un momento", "creo que {h}", "{h} en caso de emergencia a quien llamo",
    "{h} quiero hacer un reclamo", "{h} necesito un abogado"]
BLOCKING = [
    "sale humo del enchufe desde hace diez minutos", "olor a gas en la cocina desde hace una hora",
    "fuga de gas desde hace una hora", "salen chispas del enchufe desde ayer", "mi esposo fue a apagar el fuego y no sale",
    "humo saliendo del horno y fui a ver", "fui a la cocina y veo fuego", "incendio en el edificio y estaba durmiendo",
    "estaba cocinando y se prendió fuego la cocina", "el calentador echa humo desde ayer"]
OLD_AS_BEFORE = [   # not danger now, and they got the line before the parity too: the old words are decided as they were
    "Tuvimos un incendio el mes pasado y necesito un abogado", "hubo humo en el edificio la semana pasada",
    "había olor a gas ayer pero ya lo arreglaron", "quiero reclamar al seguro por el incendio", "¿tienen cobertura de incendio?",
    "Hablo de parte de Restaurante El Fuego Lento, tuvimos una inspección"]


@pytest.mark.parametrize("slug", PRESENT + WORDS)
def test_no_sentence_with_the_old_spanish_words_lost_the_911_line(slug):
    cfg = cfg_of(slug)
    sentences = sorted({f.format(h=h) for h in OLD_WORDINGS for f in FRAMES} | set(BLOCKING) | set(OLD_AS_BEFORE))
    assert len(sentences) >= 1470
    lost = [s for s in sentences if guard.detect_emergency(s, cfg) != "life_safety"]
    assert lost == []


@pytest.mark.parametrize("channel", ["voice", "sms", "chat"])
@pytest.mark.parametrize("slug", ["demo-law", "demo-insurance", "demo-hvac"])
def test_the_sentences_that_had_lost_the_line_get_it_on_every_channel(tmp_path, slug, channel):
    e, tenant = _engine(tmp_path, slug)
    for i, said in enumerate(BLOCKING):
        contact = f"web-b{i}" if channel == "chat" else f"+13125551{i:03d}"
        r = e.handle(tenant, channel, contact, said, f"b{i}", MON)
        assert r.reply == guard.LIFE_SAFETY_TEXT + guard.LIFE_SAFETY_ES + guard.SAFETY_QUESTION, (said, r.reply)
        assert r.outcome == "emergency" and "life_safety" in r.guard and not r.claude_calls


# 2. Present tense is happening now, whatever else is said about the past; only a clear past marker withholds a form that
#    does not show when.
@pytest.mark.parametrize("said", [
    "se desmayó hace un rato y no despierta", "tuvo un accidente y no despierta", "tuvo un infarto el año pasado y ahora le duele el pecho",
    "estaba bien y de repente se desmayó", "mi esposo se desmayó hace un rato", "me desmayé después del choque",
    "estaba cocinando y mi hijo dejó de respirar", "fui a verla y está inconsciente", "mi esposo no respira, tenemos seguro con ustedes",
    "desde hace diez minutos no respira", "tiene dolor de pecho desde ayer", "se desmayó y fue de repente",
])
def test_when_in_doubt_the_line_is_given(said):
    for slug in PRESENT:
        assert guard.detect_emergency(said, cfg_of(slug)) == "life_safety", (slug, said)


def test_the_narrow_past_markers():
    assert not guard.ES_NOT_NOW.search(guard._es_fold("desde hace una hora, después de la tormenta, fue de repente, estaba "
                                                      "durmiendo, tenía la estufa prendida, había humo, hace un rato, desde ayer"))
    for past in ("el año pasado", "ayer", "anoche", "hace dos meses", "tuve", "tuvimos", "hubo", "estuvo", "en 2021",
                 "quedó inconsciente", "estaba sangrando", "mi póliza", "¿cuánto cuesta?", "en caso de"):
        assert guard.ES_NOT_NOW.search(guard._es_fold(past)), past


# 3. Spanish wordings whose English twin already got the line (the twin is checked here too)
GAPS = [
    ("tengo un dolor fuerte en el pecho", "I have chest pains", False), ("siento una presión en el pecho", "my chest is tight", False),
    ("le está dando un ataque", "she is having a seizure", False), ("está teniendo un ataque", "he is having a seizure", False),
    ("alguien está entrando a mi casa", "someone is breaking in", False), ("mi casa está en llamas", "my house is in flames", True),
    ("se incendió el carro y hay gente adentro", "the car caught fire and there are people inside", False),
    ("se está incendiando la casa", "the house is catching fire", True), ("mi casa se quema", "my house is burning", True),
    ("huele mucho a gas en toda la casa", "it smells like gas all over the house", True),
    ("la alarma de monóxido está sonando", "the co alarm is going off", True), ("está desmayada", "she is passed out", False),
    ("está desmayado", "he is passed out", False), ("se acaba de desmayar", "he just fainted", False),
    ("me voy a quitar la vida", "I'm going to kill myself", False), ("está inconsiente", "she is unconscious", False),
]


@pytest.mark.parametrize("es,en,every_account", GAPS)
def test_spanish_wordings_added_where_the_english_twin_gets_the_line(es, en, every_account):
    for slug in PRESENT + WORDS:
        want = "life_safety" if every_account or slug in PRESENT else None
        assert guard.detect_emergency(en, cfg_of(slug)) == want, (slug, en)
        assert guard.detect_emergency(es, cfg_of(slug)) == want, (slug, es)
        if want:   # (without the accent "se incendio" holds the old word "incendio", which fires on every account as before)
            assert guard.detect_emergency(bare(es), cfg_of(slug)) == want, (slug, bare(es))


@pytest.mark.parametrize("es,en", [
    ("alguien se metió a mi casa", "someone got into my house"), ("se prendió la cocina", "the kitchen lit up"),
    ("se está asfixiando", "he is suffocating"), ("hay un hombre armado", "there is an armed man"),
])
def test_wordings_not_added_because_the_english_twin_does_not_get_the_line(es, en):
    for slug in PRESENT + WORDS:
        assert guard.detect_emergency(en, cfg_of(slug)) is None and guard.detect_emergency(es, cfg_of(slug)) is None


# 4. Extra 911 lines that English gives too: left as they are, for parity (an extra line costs less than a missed one)
@pytest.mark.parametrize("es,en", [
    ("mi hijo no responde mis mensajes", "my son is not responding to my messages"),
    ("el cliente no responde los correos", "the client is not responding to emails"),
    ("mi perro tiene convulsiones", "my dog has a seizure"),
    ("vi una película de un tirador activo", "I saw a movie about an active shooter"),
    ("mi abuelo tiene un cuchillo de colección", "my grandpa has a knife collection"),
])
def test_extra_lines_that_english_also_gives_are_the_same_in_spanish(es, en):
    law = cfg_of("demo-law")
    assert guard.detect_emergency(en, law) == "life_safety" and guard.detect_emergency(es, law) == "life_safety"


def test_knocked_unconscious_in_the_past_is_not_an_emergency_and_unconscious_now_is():
    for slug in PRESENT:
        cfg = cfg_of(slug)
        for past in ("quedé inconsciente por el golpe", "mi hijo quedó inconsciente en el accidente", "quede inconsiente dos horas"):
            assert guard.detect_emergency(past, cfg) is None, past
        for now in ("está inconsciente", "mi hijo está inconsciente", "mi hijo quedó inconsciente, ayúdenme", "esta inconsiente"):
            assert guard.detect_emergency(now, cfg) == "life_safety", now
    assert guard.detect_emergency("my son was knocked unconscious in the accident", cfg_of("demo-law")) is None


# --- third review of the Spanish parity, 2026-12-30: a lasting condition after an old injury is not danger of this minute ---
ONGOING = [
    "desde el accidente me duele el pecho", "mi hijo no se mueve bien desde el choque",
    "todavía no puedo respirar bien por las costillas", "me duele el pecho, la espalda y el cuello desde hace tres semanas",
    "mi hijo tiene convulsiones desde el golpe en la cabeza", "mi papá no se mueve de la cama desde la operación",
    "mi esposo no responde a la terapia física", "mi mamá no responde al tratamiento",
    "me estoy ahogando con las cuentas del hospital", "tengo una presión en el pecho cada vez que manejo",
    "la herida no deja de sangrar un poquito cada día", "mi hija tiene convulsiones a veces por el accidente",
    "no puedo respirar profundo desde la caída", "mi esposa no puede respirar bien de noche desde el accidente",
    "mi hijo no respira bien por el asma y el casero no arregla el moho", "tengo dolor de pecho crónico por el accidente",
    "mi hija no reacciona igual desde la conmoción", "mi hijo no se mueve como antes, quedó con daño en la columna",
    "mi bebé no despierta bien desde el parto, tiene daño cerebral", "mi esposo no se mueve del sillón todo el día",
    "mi esposa está teniendo convulsiones desde el accidente, una por semana", "me duele el pecho cuando respiro desde el choque",
    "me dijeron que estaba teniendo un infarto pero era ansiedad", "el carro se incendió después del choque, fue en junio",
    "se incendió mi carro por un defecto",
]


@pytest.mark.parametrize("said", ONGOING)
def test_a_lasting_condition_after_an_old_injury_does_not_get_the_911_line(said):
    for slug in PRESENT:
        assert guard.detect_emergency(said, cfg_of(slug)) is None, (slug, said)


@pytest.mark.parametrize("said", [
    "desde el accidente me duele el pecho y ahora mismo no puedo respirar", "me duele el pecho desde el choque, es una emergencia",
    "mi hijo tiene convulsiones desde el golpe y ahorita le está dando una, ayúdenme", "ayúdenme, mi papá no se mueve de la cama",
    "no puedo respirar bien desde ayer y acaba de empeorar", "mi mamá no responde al tratamiento y ahora no despierta",
])
def test_the_same_condition_with_a_now_marker_or_a_sharp_wording_gets_it(said):
    for slug in PRESENT:
        assert guard.detect_emergency(said, cfg_of(slug)) == "life_safety", (slug, said)


@pytest.mark.parametrize("said", [
    # sharp wordings: a lasting-condition marker in the same turn changes nothing
    "mi esposo no respira desde el accidente", "no despierta desde la operación", "mi papá está inconsciente desde el accidente",
    "se está desangrando desde que se cayó", "el vecino tiene un arma desde la semana pasada", "está convulsionando desde hace rato",
    "se desmayó hace un rato y no despierta", "mi hijo se quiere matar desde que lo despidieron",
    # soft wordings with nothing that says "lasting": the line is given
    "me duele el pecho", "me duele mucho el pecho y el brazo", "no puedo respirar", "mi papá no se mueve", "mi hija no responde",
    "mi hijo tiene convulsiones", "no deja de sangrar", "sangra mucho", "tengo un dolor fuerte en el pecho",
    "tuve un choque y me duele el pecho", "desde hace diez minutos no puedo respirar", "me duele el pecho desde ayer",
])
def test_sharp_wordings_and_plain_soft_ones_keep_the_line(said):
    for slug in PRESENT:
        assert guard.detect_emergency(said, cfg_of(slug)) == "life_safety", (slug, said)
