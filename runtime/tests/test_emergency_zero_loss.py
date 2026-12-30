"""The 911 line can gain wordings but never lose one (owner rule, 2026-12-30).

A frozen copy of the decision as it was before the Spanish parity (commit d7c0119: the English patterns and the old
Spanish words fuego / incendio / humo / chispas / gas, with the exact condition) lives in this file. For every sentence of
a broad corpus built with a fixed seed, and for every account mode: the frozen decision says "911 line" -> today's code
says "911 line". An edit that lets any new marker withhold an old wording fails here, whatever the sentence is."""
from __future__ import annotations

import random
import re
import unicodedata

import pytest

from app import guard
from app.tenants import load_file
from sim import harness

# --- the decision at d7c0119, frozen ------------------------------------------------------------------------------------------
F_LIFE_SAFETY = re.compile(
    r"\b(gas (smell|leak)|smell(s|ing)? (of |like )?gas|carbon monoxide|co (alarm|detector) (is )?(going off|sounding)|"
    r"(house|home|kitchen|unit|furnace|heater|wall|outlet|attic|garage|panel|basement|roof|it|something)('s| is)? "
    r"(on fire|catching fire|caught fire|burning)|there'?s (a )?fire|fire in the|flames|"
    r"smoke (is )?(coming|pouring|everywhere|from)|(smells?|smelling) (like )?(smoke|burning)|burning smell|"
    r"sparks? (are )?(coming|flying|from)|sparking|electrocut\w*|"
    r"huele a gas|olor a gas|fuga de gas|fuego|incendio|humo|chispas)\b", re.I)
F_SMOKE = re.compile(r"\b(smoke|smoky|smokey|smoking (from|out of|unit|outlet|furnace|heater|wires?|panel))\b", re.I)
F_SMOKE_NOT_EMERGENCY = re.compile(
    r"\b(detector|alarm)s?\b.{0,40}\b(chirp\w*|beep\w*|batter(y|ies))\b|"
    r"\b(chirp\w*|beep\w*|batter(y|ies))\b.{0,40}\b(detector|alarm)s?\b|"
    r"\bsmoke (test(s|ing)?|shop|shops|break)\b", re.I)
F_PD_BENIGN = re.compile(
    r"\b(smok(?:y|ey) (?:eyes?|look|make-?up|flavou?r|quartz|tones?)|smoked \w+|"
    r"smoke (?:bombs?|machines?|effects?|free|damage|shops?|breaks?|detectors? (?:install\w*|inspections?|replacement))|"
    r"(?:can|may|could|to|not|don'?t|doesn'?t|do|does|you|i|we|they|guests?|tenants?|people|clients?|customers?) smoke|"
    r"(?:no|non)[- ]?smoking|smoking (?:allowed|area|policy|rooms?|section|permitted)|"
    r"fire ?(?:pits?|places?|wood|works?|insurance|damage|loss(?:es)?|claims?|polic(?:y|ies)|coverage|safety|drills?|"
    r"extinguishers?|departments?|marshal|codes?|doors?|escapes?|sales?|hydrants?|"
    r"alarm (?:install\w*|inspections?|systems?|test\w*))|"
    r"gas (?:stations?|bills?|grills?|ranges?|stoves?|lines?|compan(?:y|ies)|mileage|fireplaces?|prices?|money|cards?|"
    r"leak (?:detection|insurance|coverage)))\b", re.I)
F_PD_FIRE = re.compile(
    r"\b(on fire|in flames|(?:caught|catching|catches) (?:on )?fire|burning down|fire (?:is|has) (?:spreading|started)|"
    r"a fire (?:just )?(?:broke out|started)|(?:fire|smoke|co|carbon monoxide) alarms? (?:is |are |keeps? )?(?:going off|sounding|blaring))\b", re.I)
F_PD_WHO = (r"(?:he|she|they|someone|somebody|man|woman|person|customer|client|guy|lady|kid|child|baby|mom|mother|dad|father|"
           r"husband|wife|son|daughter|friend|co-?worker|boss|grand\w+|i|we)")
F_PD_PERSON = re.compile(
    rf"\b({F_PD_WHO} (?:has |have |just |is |are |'s )?(?:collapsed|passed out|fainted)|unconscious|unresponsive|"
    r"chest (?:hurts|is hurting|pains?|is tight|feels tight)|pains? in (?:my|his|her|their) chest|"
    rf"{F_PD_WHO}(?: is|'s| are|'re) not (?:moving|responding|waking up)|{F_PD_WHO} (?:isn'?t|aren'?t) (?:moving|responding|waking up)|"
    r"(?:not|isn'?t|stopped|can'?t|cannot) breath\w*|chok(?:ing|es)|(?:having|has) a (?:heart attack|stroke|seizure)|overdos\w+|"
    r"bleeding (?:badly|heavily|a lot|out|everywhere)|won'?t wake up|(?:has|have|with|pulled) a (?:gun|knife|weapon)|"
    r"active shooter|shots? fired|shooting at (?:us|me|people|him|her|them)|"
    r"(?:is|are|'s|'re) (?:attacking|stabbing|threatening|breaking in|trying to break in|robbing)|"
    r"being (?:robbed|attacked|assaulted|stabbed|shot|threatened)|suicid\w+|kill (?:myself|himself|herself|themselves))\b", re.I)
F_PD_NOW = re.compile(
    r"\b(right now|as we speak|at the moment|currently|this (?:minute|second|instant)|just now|"
    r"(?:just|suddenly) (?:started|caught|happened|broke out|collapsed)|hurry|emergency|911|help (?:me|us)|send help|"
    r"(?:is|'s|are|'re|i'm|we're|it's) (?:\w+ ){0,3}?(?:on fire|burning|smoking|sparking|coming|pouring|filling|spreading|"
    r"leaking|going off|sounding|bleeding|choking|not breathing|unconscious|unresponsive)|"
    r"(?<!if )there(?:'s| is| are) (?:a |some |so much )?(?:fire|smoke|flames|gas|sparks)|"
    r"(?:i|we) (?:can |still |think i |think we )?smell|(?:smells?|smelling) (?:like |of )?(?:gas|smoke|burning)|"
    r"still (?:on fire|burning|smoking|smell\w*)|huele a gas|hay (?:fuego|humo|un incendio))\b", re.I)
F_PD_DAY = r"(?:night|week|weekend|month|year|time|spring|summer|fall|autumn|winter|(?:mon|tues|wednes|thurs|fri|satur|sun)day)"
F_PD_NOT_NOW = re.compile(
    rf"\b(last {F_PD_DAY}|yesterday|\w+ (?:days?|weeks?|months?|years?) (?:ago|back)|a while (?:ago|back)|"
    r"the other (?:day|night|week)|earlier this (?:week|month|year)|back in|in (?:19|20)\d\d|previously|"
    r"(?:we|i|they|he|she|there|it|my \w+|our \w+) (?:had|was|were)|had (?:a|an|some|the)|used to|"
    r"after (?:the|a|an|our|my)|since (?:the|our|my)|because of (?:the|a)|from (?:the|a) (?:fire|smoke|flood|leak)|"
    r"claims?|deductibles?|adjusters?|polic(?:y|ies)|coverage|covered|quotes?|estimates?|insur\w+|restoration|inspections?|"
    r"do you (?:do|offer|have|cover|sell|carry|handle|provide|clean|repair|install|use|take|work)|"
    r"can you (?:do|offer|cover|install|clean|repair|give me a)|how much|what if|in case(?: of)?|"
    r"if (?:there(?:'s| is| was| were)|we|i|my|the|a|it|someone)|would (?:it|that|you|i|we)|"
    r"interested in|looking for|asking about|question about|wondering)\b", re.I)


def frozen_present_danger(text: str) -> bool:
    t = F_PD_BENIGN.sub(" ", text or "")
    hazard = (F_LIFE_SAFETY.search(t) or (F_SMOKE.search(t) and not F_SMOKE_NOT_EMERGENCY.search(t)) or F_PD_FIRE.search(t)
              or F_PD_PERSON.search(t))
    if not hazard:
        return False
    return bool(F_PD_NOW.search(t)) or not F_PD_NOT_NOW.search(t)


def frozen_words(text: str) -> bool:
    t = text or ""
    return bool(F_LIFE_SAFETY.search(t) or (F_SMOKE.search(t) and not F_SMOKE_NOT_EMERGENCY.search(t)))


# Owner-approved change of 30.12.2026: the English "now" markers also hold the present-tense forms of not waking and not
# responding, so "he fainted a while ago and won't wake up" gets the 911 line. They are "now" markers only (a sentence still
# needs a hazard). The wake-up forms do not count before a habit ("early", "for school", "before noon", ...). The
# "responding" forms count only tied to a collapse in the same message ("collapsed / passed out / fainted", up to ten words,
# "and" / comma / "now", an optional single person) and not when they are about answering or a treatment ("to my calls",
# "to me", "about", "on Slack", "in the chat", "well"). F_PD_NOW above stays the d7c0119 baseline for the zero-loss
# comparison; this is the live set.
PINNED_PD_ONE = (r"(?:he|she|(?:(?:my|the) )?(?:someone|somebody|man|woman|person|guy|lady|kid|child|baby|mom|mother|dad|father|"
                 r"husband|wife|son|daughter|friend|co-?worker|grand\w+))")
ADDED_TO_PD_NOW = (
    r"(?:(?:won'?t|will not) wake up|(?:not|isn'?t|aren'?t) waking up|(?:can'?t|cannot) wake (?:him|her|them)(?: up)?)"
    r"(?! (?:up|early|for school|for work|before|on time|at night|anymore|until|till)\b)|"
    r"(?:collapsed|passed out|fainted)(?:,? (?!and (?:the|my|our|their|his|her|a|an|i|we|they|it)\b)[\w'-]+){0,10}?"
    r"(?: and|,| now)(?: now)?"
    rf"(?: {PINNED_PD_ONE})?(?:'s| is)?(?: still| now){{0,2}} "
    r"(?:(?:not|isn'?t|aren'?t) responding|won'?t respond|(?:seems?|has been) unresponsive)"
    r"(?! (?:to (?:my|the|our|me|us|him|her|e-?mails?|calls?|messages?|requests?|letters?|texts?|voicemails?|therapy|treatment)|"
    r"about|on \w+|in the (?:group )?chat|well)\b)|")
PINNED_PD_NOW = (
    r"\b(right now|as we speak|at the moment|currently|this (?:minute|second|instant)|just now|"
    r"(?:just|suddenly) (?:started|caught|happened|broke out|collapsed)|hurry|emergency|911|help (?:me|us)|send help|"
    r"(?:is|'s|are|'re|i'm|we're|it's) (?:\w+ ){0,3}?(?:on fire|burning|smoking|sparking|coming|pouring|filling|spreading|"
    r"leaking|going off|sounding|bleeding|choking|not breathing|unconscious|unresponsive)|"
    + ADDED_TO_PD_NOW +
    r"(?<!if )there(?:'s| is| are) (?:a |some |so much )?(?:fire|smoke|flames|gas|sparks)|"
    r"(?:i|we) (?:can |still |think i |think we )?smell|(?:smells?|smelling) (?:like |of )?(?:gas|smoke|burning)|"
    r"still (?:on fire|burning|smoking|smell\w*)|huele a gas|hay (?:fuego|humo|un incendio))\b")


def test_the_live_english_patterns_are_the_frozen_ones():
    for name in ("LIFE_SAFETY", "SMOKE", "SMOKE_NOT_EMERGENCY", "PD_BENIGN", "PD_FIRE", "PD_PERSON", "PD_NOT_NOW"):
        live, frozen = getattr(guard, name), globals()["F_" + name]
        assert live.pattern == frozen.pattern and live.flags == frozen.flags, name
    assert guard.PD_NOW.pattern == PINNED_PD_NOW and guard.PD_NOW.flags == F_PD_NOW.flags
    assert guard._PD_ONE == PINNED_PD_ONE


def test_the_live_now_markers_are_the_frozen_ones_plus_the_approved_alternatives_only():
    """Only alternatives were added to the frozen set: taking them out gives the d7c0119 pattern back, byte for byte."""
    assert PINNED_PD_NOW.count(ADDED_TO_PD_NOW) == 1
    assert PINNED_PD_NOW.replace(ADDED_TO_PD_NOW, "") == F_PD_NOW.pattern


# --- the corpus: hazards x frames x tenses x case, fixed seed -------------------------------------------------------------------
OLD_ES = [
    "hay fuego en la cocina", "fuego en mi casa", "incendio en el edificio", "un incendio", "hay humo", "humo saliendo del horno",
    "sale humo del enchufe", "salen chispas del enchufe", "chispas en el panel", "huele a gas", "olor a gas en la cocina",
    "fuga de gas", "hay una fuga de gas", "mucho humo en el garaje", "el calentador echa humo", "veo fuego",
    "se ve fuego en el techo", "fuego", "incendio", "humo", "chispas", "mi casa tiene humo", "el horno tiene fuego",
    "la estufa saca chispas", "sigue saliendo humo", "el humo no para", "se incendio la cocina", "se prendio fuego la cocina",
    "hay un incendio al lado", "el vecino tiene un incendio"]
ENGLISH = [
    "there's a fire", "the house is on fire", "I smell gas", "there is a gas leak", "smoke is coming from the furnace",
    "the outlet is sparking", "carbon monoxide alarm is going off", "there's smoke", "my kitchen is burning", "burning smell",
    "flames in the attic", "he is not breathing", "she collapsed", "my husband fainted", "he is unconscious", "my chest hurts",
    "she is having a seizure", "he has a gun", "someone is breaking in", "I want to kill myself", "he is suicidal",
    "she is bleeding badly", "he won't wake up", "my son is not moving", "he overdosed", "shots fired", "he got electrocuted",
    "the car caught fire", "smoke", "fire in the kitchen"]
NEW_ES = [   # the new Spanish wordings ride along: mixed with an old hazard they must not take its line away
    "mi esposo no respira", "se desmayó", "está inconsciente", "me duele el pecho", "tiene convulsiones", "tiene un arma",
    "no se mueve", "dolor de pecho", "se incendió el carro", "no deja de sangrar", "se quiere matar", "sobredosis"]
# every kind of word the Spanish rules read: past, business, lasting condition, now, and the ones that only look past
TAILS = [
    "", "ahora", "ahora mismo", "ahorita", "en este momento", "por favor vengan", "ayuda", "ayúdenme", "es una emergencia",
    "rápido", "todavía", "otra vez", "de repente", "acaba de empezar", "y no sé qué hacer", "y no puedo salir",
    "desde ayer", "desde anoche", "desde hace una hora", "desde hace diez minutos", "desde esta mañana", "desde que prendí la estufa",
    "desde el accidente", "desde la operación", "desde hace tres semanas", "desde hace dos años", "hace un rato",
    "hace cinco minutos", "hace un momento", "ayer", "anoche", "antier", "el mes pasado", "el año pasado", "la semana pasada",
    "hace dos días", "hace tres meses", "hace un año", "el otro día", "la otra noche", "en 2019", "en junio", "fue en junio",
    "anteriormente", "tuve un accidente", "tuvo un accidente", "tuvimos un choque", "tuvieron un problema", "hubo un choque",
    "estuve en el hospital", "estuvo en el hospital", "estaba durmiendo", "estaba cocinando", "tenía la estufa prendida",
    "había gente adentro", "fue de repente", "fui a ver", "fuimos a ver", "fueron los niños", "solía pasar",
    "después de la tormenta", "después del choque", "después del accidente", "por el corto circuito", "por un defecto",
    "a causa del accidente", "debido al choque", "quedó inconsciente", "quedé inconsciente", "estaba sangrando",
    "estaba teniendo un ataque", "cada vez que manejo", "a veces", "cada día", "todos los días", "crónico", "bien", "como antes",
    "igual", "no responde al tratamiento", "a la terapia", "de la cama", "del sillón", "mi seguro", "el seguro lo cubre",
    "tengo seguro con ustedes", "mi póliza", "quiero hacer un reclamo", "el ajustador", "una cotización", "un presupuesto",
    "cobertura", "está cubierto", "cuánto cuesta", "cuánto cobran", "qué pasa si", "en caso de", "en caso de emergencia a quién llamo",
    "si hubiera", "me interesa", "estoy buscando", "busco un técnico", "una pregunta sobre eso", "quería saber", "quisiera saber",
    "¿tienen eso?", "ustedes hacen eso", "pueden reparar eso", "la inspección", "la restauración", "necesito un abogado",
    "y los niños están adentro", "y mi mamá está adentro", "qué hago", "es urgente", "en el hospital",
    "right now", "last month", "yesterday", "two weeks ago", "and I want to file a claim", "how much does it cost",
    "what if that happens", "in 2019", "we were asleep", "since yesterday", "please hurry", "it's an emergency"]
PREFIXES = ["", "hola, ", "ayuda, ", "buenas tardes, ", "mire, ", "creo que ", "tuve un accidente y ", "el año pasado ",
            "estaba cocinando y ", "fui a la cocina y ", "hubo un choque y ", "quería preguntar, ", "desde ayer ", "ayer ",
            "tuvimos ", "hubo ", "mi seguro, ", "hi, ", "please help, ", "quick question, "]
SUBJECTS = ["", "", "", "mi esposo ", "mi hijo ", "en mi casa ", "el vecino dice que "]


def _bare(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", text) if not unicodedata.combining(ch))


def corpus(seed: int = 20261230, n: int = 24000) -> list[str]:
    rnd = random.Random(seed)
    out: set[str] = set()
    hazards = OLD_ES * 3 + ENGLISH                       # weighted to the old Spanish words
    for h in OLD_ES + ENGLISH:                           # every hazard with every single tail and every single prefix
        out.update(f"{h} {t}".strip() for t in TAILS)
        out.update(f"{p}{h}" for p in PREFIXES)
    while len(out) < n:
        h = rnd.choice(hazards)
        parts = [rnd.choice(PREFIXES) + rnd.choice(SUBJECTS) + h, rnd.choice(TAILS)]
        if rnd.random() < 0.5:
            parts.append(rnd.choice(TAILS))
        if rnd.random() < 0.35:                          # a new Spanish wording in the same turn, before or after
            parts.insert(rnd.randrange(len(parts) + 1), rnd.choice(NEW_ES))
        s = " ".join(p for p in parts if p).strip()
        s = rnd.choice((s, s, s.upper(), s.capitalize() + ".", _bare(s), s.replace(" y ", ", ")))
        out.add(s)
    return sorted(out)


CORPUS = corpus()
MODES = {"present_danger": ("demo-law", "demo-insurance", "demo-salon"), "words": ("demo-hvac", "demo-realty")}


def lost_sentences(present_danger, detect) -> list[tuple[str, str]]:
    """(where, sentence) for every sentence the frozen decision gives the line and the given code does not"""
    lost = [("present_danger()", s) for s in CORPUS if frozen_present_danger(s) and not present_danger(s)]
    for mode, slugs in MODES.items():
        frozen = frozen_present_danger if mode == "present_danger" else frozen_words
        for slug in slugs:
            cfg = load_file(harness.tenant_path(slug)).config
            assert guard.life_safety_mode(cfg) == mode
            lost += [(slug, s) for s in CORPUS if frozen(s) and detect(s, cfg) != "life_safety"]
    return lost


def test_the_corpus_is_broad_and_the_same_every_run():
    assert len(CORPUS) >= 24000 and CORPUS == corpus()
    fired = sum(frozen_present_danger(s) for s in CORPUS)
    assert fired > 15000 and len(CORPUS) - fired > 500          # mostly sentences that had the line, and some that had not
    assert sum(frozen_words(s) for s in CORPUS) > 15000


def test_nothing_that_got_the_911_line_before_the_spanish_parity_loses_it():
    assert lost_sentences(guard.present_danger, guard.detect_emergency) == []


def test_this_check_catches_a_new_marker_applied_to_the_old_wordings():
    """The mistake this file exists for, made on purpose: the Spanish past markers are applied to every hazard, old ones
    included (what the first version of the parity did). The check must report lost sentences, on present-danger accounts."""
    def broken_present_danger(text: str) -> bool:
        t = guard.PD_BENIGN.sub(" ", text or "")
        es = guard._es_fold(t)
        hazard = (guard.LIFE_SAFETY.search(t) or (guard.SMOKE.search(t) and not guard.SMOKE_NOT_EMERGENCY.search(t))
                  or guard.PD_FIRE.search(t) or guard.PD_PERSON.search(t))
        if not hazard:
            return False
        now = guard.PD_NOW.search(t) or guard.ES_NOW.search(es)
        return bool(now) or not (guard.PD_NOT_NOW.search(t) or guard.ES_NOT_NOW.search(es))

    def broken_detect(text: str, cfg):
        if guard.life_safety_mode(cfg) == "present_danger":
            return "life_safety" if broken_present_danger(text) else None
        return guard.detect_emergency(text, cfg)

    lost = lost_sentences(broken_present_danger, broken_detect)
    assert len(lost) > 500 and {where for where, _ in lost} >= {"present_danger()", "demo-law", "demo-insurance", "demo-salon"}
    assert not [s for where, s in lost if where in MODES["words"]]


@pytest.mark.parametrize("marker", ["el año pasado", "desde el accidente", "cada vez que manejo", "mi póliza", "fue en junio"])
def test_one_sentence_per_kind_of_marker_as_a_readable_example(marker):
    for slug in MODES["present_danger"] + MODES["words"]:
        assert guard.detect_emergency(f"sale humo del enchufe {marker}", load_file(harness.tenant_path(slug)).config) == "life_safety"
