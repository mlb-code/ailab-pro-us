"""The receptionist's voice (2026-12-31).

The owner may pick one of the voices in `voices.json` (copied from config/voices.json by tools/sync_config.py). The tenant
config stores only the short key (`voice.voice_key`); the ElevenLabs id lives in the catalogue alone, so an owner can never
write a voice id and swapping a voice is a one-line change there. No key, or a key the catalogue does not have = the default.

A tenant set up by hand with its own `voice.tts_voice` (another Polly voice, or an ElevenLabs id) keeps it. The old model
default `Polly.Joanna-Neural` is written into every stored config, so it does not count as a choice: those tenants get the
default catalogue voice.

`<Say>` (the call notice before the relay, the non-streaming fallback, the on-call alert calls) has no ElevenLabs voices: it
speaks in the Polly voice of the same gender (`say` / `say_es`).
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

LEGACY_DEFAULT = "Polly.Joanna-Neural"     # the model default until 2026-12-31: not an owner's choice
LEGACY_DEFAULT_ES = "Polly.Lupe-Neural"
# Spanish turns are spoken by the chosen voice too (the v4 voices are multilingual). False = Polly for Spanish again
# (the tenant's `voice.tts_voice_es`), should the live test sound wrong.
SPANISH_SAME_VOICE = True


@lru_cache(maxsize=1)
def catalogue() -> dict:
    data = json.loads((Path(__file__).resolve().parent / "voices.json").read_text())
    data["by_key"] = {v["key"]: v for v in data["voices"]}
    return data


def keys() -> list[str]:
    return [v["key"] for v in catalogue()["voices"]]


def chosen(voice) -> dict | None:
    """The catalogue voice of this tenant (`voice` = TenantConfig.voice), or None for a tenant with its own `tts_voice`."""
    cat = catalogue()
    key = getattr(voice, "voice_key", None)
    if key in cat["by_key"]:
        return cat["by_key"][key]
    if not key and voice.tts_voice != LEGACY_DEFAULT:
        return None
    return cat["by_key"][cat["default"]]


def relay(voice, lang: str | None = None) -> tuple[str, str]:
    """(ttsProvider, voice) for ConversationRelay; `lang` "es" = the Spanish turns."""
    v = chosen(voice)
    if v and (lang != "es" or SPANISH_SAME_VOICE):
        return "ElevenLabs", f"{v['id']}-{catalogue()['model']}"
    raw = voice.tts_voice_es if lang == "es" else voice.tts_voice
    if raw.startswith("Polly."):
        return "Amazon", raw.removeprefix("Polly.")
    return "ElevenLabs", raw


def say(voice, lang: str | None = None) -> str:
    """A valid <Say> voice: the tenant's own Polly voice, else the Polly voice of the chosen voice's gender."""
    es = lang == "es"
    v = chosen(voice)
    if v:
        return v["say_es"] if es else v["say"]
    raw = voice.tts_voice_es if es else voice.tts_voice
    return raw if raw.startswith("Polly.") else (LEGACY_DEFAULT_ES if es else LEGACY_DEFAULT)
