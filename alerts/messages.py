"""The alert message system (spec Phase 3): Claude writes, code checks.

How one alert message is made:

1. Code turns the recent NowCast values into a short trend phrase with no
   digits and no number words (`trend_phrase`).
2. Claude gets ONLY four facts: the place label, the level, the kind of
   message and that trend phrase (`build_user_prompt`). Never anything about
   a subscriber.
3. Claude is asked for JSON {"en": "...", "es": "..."}: two short, calm
   sentences per language (the spec allows one or two) that use placeholders
   instead of numbers and times. The prompt asks for English sentences of
   about twelve words or fewer, and for a long official level name, such as
   Unhealthy for Sensitive Groups, in a sentence of its own, so the text can
   stay at grade 8. Code does not count sentences; the checks below decide.
4. Code checks the reply (`check`). Every check runs and every reason is kept:
     1. valid JSON with non-empty "en" and "es" texts;
     2. no digits and no numbers or times in words, only the allowed
        placeholders, {place} in both languages, {chance} in both for
        forecasts (plus the placeholder-use rules, the project's dash rule
        and a no-markdown-or-HTML rule, listed under `check`);
     3. 45 words or fewer per language, counted after filling the placeholders;
     4. English Flesch-Kincaid grade 8 or lower (textstat, the unrounded
        score), on Claude's sentences after filling (never on EPA's text);
     5. no banned words (medical, alarming, blaming) in either language;
     6. the right level: each language of an alert names its level's color
        and no higher level, and an improving note does not say the air is
        getting worse or name a level above the episode's;
     7. the right language: the Spanish text is Spanish (not a copy of the
        English and without English words) in the usted form, and the
        English text has no Spanish words.
5. If any check fails, or there is no API key, or the call fails, the fixed
   template for the case is used in both languages (`templates.fallback`).
   With one `CallGuard` shared by the hourly run, the run's client makes no
   retries, and after one failed call, once the run's calls have taken 5
   minutes in all, or once the run reaches its own time limit (the guard's
   deadline, 11 minutes after the hourly run started), the rest of the run
   uses the templates without calling (reason "api_skipped:...").
6. Code fills the placeholders. A forecast that says "in {hours} hours" first
   becomes "in the next {hours} hours" (`_as_window`). `email_render` shows the
   filled sentences word for word and adds everything else in the email.
7. Every attempt is passed to `log(row)` with the alert_messages columns.

The anthropic SDK, textstat and NLTK are imported only inside the functions
that use them, so importing this module stays light.

Two facts about the pinned libraries shape this module:

* anthropic 2.x sends API version 2026-10-21, where a Messages request that
  sets temperature, top_p or top_k is rejected (Claude Haiku 5.5 also rejects
  any non-default temperature). So no temperature is sent. Instead the
  request asks for low effort and uses structured outputs, which make the
  reply a JSON object with exactly the "en" and "es" keys.
* textstat 0.7.13 counts English syllables with the CMU Pronouncing
  Dictionary from NLTK and downloads it on first use if it is missing. The
  checks never download anything: without the dictionary the readability
  check cannot run, so the message fails it (reason "fk_unavailable") and the
  template is used. `ensure_cmudict()` installs the dictionary on purpose; it
  is called before a real API call and by the message test.
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional, Sequence
from zoneinfo import ZoneInfo

from . import config as C
from . import templates

__all__ = [
    "SYSTEM_PROMPT", "OUTPUT_SCHEMA", "BANNED_WORDS", "PLACEHOLDERS_BY_KIND", "LOG_COLUMNS",
    "MAX_WORDS", "FK_MAX", "MAX_TOKENS", "EFFORT", "LLM_TIMEOUT_S", "GUARD_BUDGET_S",
    "LEVEL_WORDS", "PURPLE_NAME", "RED_NAME", "WORSENING_WORDS", "NUMBER_WORDS", "ENGLISH_WORDS", "SPANISH_WORDS",
    "TU_FORMS",
    "build_user_prompt", "trend_word", "trend_phrase", "values_for", "check", "generate",
    "has_digits", "bad_placeholders", "markup_chars", "MARKUP_CHARS", "banned_words", "word_count", "fill_known",
    "number_words", "dash_chars", "level_problems", "worsening_words", "english_words", "spanish_words",
    "tu_forms",
    "fk_grade", "cmudict_available", "ensure_cmudict", "make_client", "CallGuard", "ReadabilityUnavailable",
]

# ── Settings ─────────────────────────────────────────────────────────────────
LEVELS_IN = ("orange", "red", "purple", "improving")   # what callers may pass as `level`
KINDS = templates.KINDS                                  # forecast, sensor_first, improving
MAX_WORDS = 45                 # per language, after filling the placeholders
FK_MAX = 8.0                   # English Flesch-Kincaid grade (textstat's unrounded score)
MAX_TOKENS = 1024              # Haiku 5.5 thinks by default and thinking counts toward this cap;
                               # the JSON itself is about 150 tokens
EFFORT = "low"                 # little thinking for a short, simple reply. Not a temperature:
                               # this API version takes none, so wording can vary between calls
LLM_TIMEOUT_S = 20.0           # per request. Without a CallGuard the SDK's default retries (2) apply;
                               # the client a CallGuard builds makes no retries
GUARD_BUDGET_S = 300.0         # a CallGuard's total call time for one run (5 minutes); after that the
                               # run's other messages use the template without calling

# The placeholders a message of each kind may use. Code has a value for each
# of them (`values_for` plus the place label), so a filled message never shows
# a brace. Any other placeholder fails the check.
PLACEHOLDERS_BY_KIND = {
    "forecast": ("place", "chance", "hours"),
    "sensor_first": ("place",),
    "improving": ("place", "since_time"),
}
_ALLOWED_TOKENS = tuple("{%s}" % name for name in templates.PLACEHOLDERS)

# Structured outputs: the reply is a JSON object with exactly these two strings.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"en": {"type": "string"}, "es": {"type": "string"}},
    "required": ["en", "es"],
    "additionalProperties": False,
}

# The alert_messages columns that `log(row)` receives (id and created_at are
# added by the database).
LOG_COLUMNS = ("zip", "level", "kind", "model", "inputs", "raw_output", "passed",
               "reasons", "used", "en", "es", "alert_id")

# Trend thresholds, in µg/m³ of NowCast per hour.
TREND_FAST = 5.0
TREND_SLOW = 1.0
LIKELY_PROB = 0.7              # forecast phrase says "is likely to reach" at or above this

# ── Banned words ─────────────────────────────────────────────────────────────
# Whole words or phrases, in any letter case, with or without accents
# (`banned_words`). Every word is looked for in both languages' texts
# ("doctor" and "hospital" are Spanish too). The spec asks for medical words,
# "dangerous", "toxic" and similar words. The medical list has the medical
# words in English and Spanish with the plurals and verb forms a reply would
# use (asthmatics, coughed, toser, tosió, enfermarse), and the usual phrases
# for breathing problems in both languages. The alarming and blaming lists
# have similar words in both languages with their common forms.
BANNED_WORDS = {
    "medical": (
        "asthma", "asthmas", "asthmatic", "asthmatics", "disease", "diseases", "diseased",
        "symptom", "symptoms", "symptomatic", "doctor", "doctors",
        "hospital", "hospitals", "hospitalized", "hospitalised", "hospitalization", "hospitalisation",
        "lung", "lungs", "heart", "hearts", "medicine", "medicines", "medical",
        "medication", "medications", "inhaler", "inhalers", "emergency", "emergencies",
        "cough", "coughs", "coughed", "coughing",
        "breathing problem", "breathing problems", "respiratory problem", "respiratory problems",
        "trouble breathing", "difficulty breathing", "breathing difficulty", "breathing difficulties",
        "shortness of breath",
        "illness", "illnesses", "ill", "sick", "sicker", "sickest", "sickness", "sicknesses",
        "asma", "asmas", "asmático", "asmática", "asmáticos", "asmáticas",
        "enfermedad", "enfermedades", "síntoma", "síntomas",
        "médico", "médicos", "médica", "médicas", "doctora", "doctoras", "doctores",
        "hospitales", "hospitalizado", "hospitalizada", "hospitalizados", "hospitalizadas",
        "hospitalización", "hospitalizaciones",
        "pulmón", "pulmones", "pulmonar", "pulmonares",
        "corazón", "corazones", "medicina", "medicinas", "medicamento", "medicamentos",
        "inhalador", "inhaladores", "emergencia", "emergencias",
        "tos", "toses", "toser", "tose", "tosen", "tosa", "tosan", "tosiendo", "tosió",
        "problema respiratorio", "problemas respiratorios", "problema para respirar",
        "problemas para respirar", "problema de respiración", "problemas de respiración",
        "dificultad para respirar", "dificultades para respirar",
        "dificultad respiratoria", "dificultades respiratorias",
        "enfermo", "enferma", "enfermos", "enfermas", "enfermar", "enfermarse", "enferman",
        "enfermaron", "enfermando",              # "enfermó" is "enfermo" once accents are ignored
        "enferme", "enfermen", "enfermará", "enfermarán", "enfermado",
        "enfermarlo", "enfermarla", "enfermarlos", "enfermarlas",
        "tosido", "tosía", "tosían", "sintomático", "sintomática", "sintomáticos", "sintomáticas",
        "medically", "pulmonary", "sicken", "sickens", "sickened",
        "hospitalize", "hospitalise", "hospitalizations", "hospitalisations",
        "wheeze", "wheezes", "wheezed", "wheezing", "sibilancia", "sibilancias",
    ),
    "alarming": (
        "danger", "dangers", "dangerous", "dangerously", "toxic", "toxicity", "toxin", "toxins",
        "deadly", "lethal", "fatal", "death", "deaths",
        "poison", "poisons", "poisoned", "poisoning", "poisonous", "hazard", "hazards", "hazardous",
        "panic", "panics", "panicked", "panicking",
        "peligro", "peligros", "peligroso", "peligrosa", "peligrosos", "peligrosas", "peligrosamente",
        "tóxico", "tóxica", "tóxicos", "tóxicas", "toxicidad", "toxina", "toxinas",
        "mortal", "mortales", "letal", "letales", "fatales", "muerte", "muertes", "morir",
        "veneno", "venenos", "venenoso", "venenosa", "venenosos", "venenosas", "pánico",
    ),
    "blaming": (
        "dirty", "filthy", "polluted neighborhood", "polluted neighborhoods", "polluted neighbourhood",
        "bad neighborhood", "bad neighborhoods", "bad neighbourhood", "ghetto", "ghettos",
        "slum", "slums", "blame", "blamed", "blames", "blaming", "fault", "faults",
        "sucio", "sucia", "sucios", "sucias", "barrio malo", "barrios malos", "mal barrio",
        "culpa", "culpas", "culpar", "culpable", "culpables",
    ),
}

# ── Words for the level, number and language checks ─────────────────────────
# Whole words or phrases in any letter case, looked for in the reply with the
# placeholders taken out (they are never filled first, so a place name such
# as Red Bird can never count). Accents are ignored, except for the tú forms
# (see TU_FORMS).

# The color words of each level, per language. An alert names its own color
# and no higher one; naming a lower one, as in "from orange to red", is fine.
# "Anaranjado" is everyday Spanish for orange too, so it names orange as well.
LEVEL_WORDS = {
    "orange": {"en": ("orange",), "es": ("naranja", "naranjas", "anaranjado", "anaranjada", "anaranjados",
                                         "anaranjadas")},
    "red": {"en": ("red",), "es": ("rojo", "roja", "rojos", "rojas")},
    "purple": {"en": ("purple",), "es": ("morado", "morada", "morados", "moradas", "púrpura")},
}
# Purple's official name: below purple, using it names a higher level too.
PURPLE_NAME = {"en": ("very unhealthy",), "es": ("muy insalubre",)}
# Red's official name. Orange's name starts with it ("Unhealthy for Sensitive
# Groups", "Insalubre para grupos sensibles"), so at orange the word names red
# only when it stands alone: not followed by "for sensitive groups" ("para
# grupos sensibles") or a close wording, and not part of purple's name.
RED_NAME = {"en": "unhealthy", "es": "insalubre"}

# Words that say the air is getting worse: an improving note must not use them.
WORSENING_WORDS = {
    "en": ("worse", "worsen", "worsens", "worsened", "worsening", "rising", "rises", "climbing", "climbs",
           "getting bad"),
    "es": ("empeora", "empeoran", "empeorar", "empeorando", "empeoró", "peor", "subiendo", "sube", "suben"),
}

# Numbers and times in words. The model knows no number or time, so any of
# these is made up (code puts the real ones into the placeholders). "One" and
# "un", "una", "uno" are left out: they are also articles and pronouns. An
# English number such as twenty-four is caught by its parts; the Spanish
# veinticuatro is one word, so the Spanish twenties and hundreds are listed.
# "Tarde" alone is left out ("más tarde" is "later"); "de la tarde" is listed
# because "las {since_time} de la tarde" would print "las 4 p. m. de la tarde".
# The days of the week are listed too: the model is never told the date.
NUMBER_WORDS = {
    "en": (
        "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
        "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
        "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
        "hundred", "hundreds", "thousand", "thousands", "half", "dozen", "dozens", "couple",
        "noon", "midday", "midnight", "tonight", "tomorrow", "yesterday", "morning", "afternoon",
        "evening", "night", "overnight",
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "weekend",
    ),
    "es": (
        "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce",
        "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve",
        "veinte", "veintiuno", "veintiuna", "veintiún", "veintidós", "veintitrés", "veinticuatro",
        "veinticinco", "veintiséis", "veintisiete", "veintiocho", "veintinueve",
        "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa",
        "cien", "ciento", "cientos", "doscientos", "doscientas", "trescientos", "trescientas",
        "cuatrocientos", "cuatrocientas", "quinientos", "quinientas", "seiscientos", "seiscientas",
        "setecientos", "setecientas", "ochocientos", "ochocientas", "novecientos", "novecientas",
        "mil", "miles", "media hora", "docena", "docenas", "un par",
        "mediodía", "medianoche", "mañana", "ayer", "anoche", "noche", "noches", "madrugada",
        "esta tarde", "por la tarde", "en la tarde", "de la tarde",
        "lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo", "fin de semana",
    ),
}

# English function words: a Spanish text that has one is (at least partly) English.
ENGLISH_WORDS = ("the", "is", "are", "and", "near", "now", "air", "may", "will", "chance", "shows", "has",
                 "have", "your")
# Spanish-only words: an English text that has one is (at least partly) Spanish.
SPANISH_WORDS = ("el", "la", "los", "las", "está", "aire", "que", "del", "probabilidad", "usted", "cerca")
# Tú forms: the Spanish text speaks to the reader as usted. Matched with their
# accents ("estás" is a tú form, "estas" means "these"), plus the plain
# spellings "cuidate", "quedate" and "protegete". Only forms that cannot be
# usted: "tengas" and "podrías" are tú, "tenga" and "podría" are usted.
TU_FORMS = ("tú", "tu", "tus", "te", "ti", "contigo", "puedes", "tienes", "estás", "eres", "quieres",
            "debes", "sabes", "vas", "necesitas", "ten", "revisa", "cuídate", "cuidate", "quédate", "quedate",
            "tuyo", "tuya", "tuyos", "tuyas", "tengas", "puedas", "estés", "seas", "quieras", "debas",
            "sepas", "vayas", "hagas", "podrías", "deberías", "haz", "mantente", "protégete", "protegete",
            "cuidarte", "protegerte")

# ── The prompt ───────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
You write the first sentences of an air quality email from Shared Skies Alerts, a free alert service for Dallas County, Texas. Code adds everything after your sentences (EPA's advice, a sensor note and the footer), so write only those sentences.

Each request gives you four facts:
- place: the area the email is about.
- level: orange (Unhealthy for Sensitive Groups), red (Unhealthy), purple (Very Unhealthy), or improving.
- kind: forecast (the air may reach the level in the next few hours), sensor_first (a nearby sensor already shows the level), or improving (the air has gone back below orange).
- trend: a short note about recent readings, written by code.

Reply with JSON only, in exactly this form, with nothing before or after it:
{"en": "English text", "es": "Spanish text"}

Rules:
- Write two short, calm sentences in each language. Both languages say the same thing.
- English: plain, everyday words that a sixth grader can read. Keep each English sentence to about twelve words or fewer.
- Spanish: everyday Mexican Spanish. Speak to the reader as usted, never tú.
- Never write a digit. Do not write numbers, times or dates in words either, such as two, noon, tonight or tomorrow (in Spanish, dos, mediodía, esta noche or mañana). Code fills in these placeholders, so type them exactly as shown:
  {place} is the place name, such as West Dallas, or ZIP and the code (in Spanish, el código postal and the code).
  {chance} is a percent with its percent sign, such as 40%.
  {hours} is a number of hours, such as 3.
  {since_time} is a clock time with AM or PM, such as 4 PM (in Spanish, 4 p. m.).
- Use only the placeholders listed in the request, and no other curly braces.
- Always use {place} in both languages and never write the place name yourself. Do not put words like ZIP or código postal next to {place}. In Spanish, write "para {place}" or "en {place}", not "de {place}", and never put el, la, los, las, al or del right before {place}.
- In a forecast, use {chance} in both languages, and {hours} for how many hours ahead. Do not add % or the word percent after {chance}.
- Do not add AM, PM or o'clock after {since_time}. In Spanish, write "las {since_time}", for example "desde las {since_time}".
- Name the level by its color in both languages, and never name a higher level (red is higher than orange, and purple is higher than red). If you also use its official name (Unhealthy for Sensitive Groups, Unhealthy or Very Unhealthy), put the name in its own short sentence, for example "Orange means Unhealthy for Sensitive Groups." In Spanish: naranja (Insalubre para grupos sensibles), rojo (Insalubre), morado (Muy insalubre), for example "El nivel naranja significa Insalubre para grupos sensibles."
- Do not give health advice and do not tell people how to protect themselves. Code adds EPA's steps.
- Do not use medical words, such as asthma, doctor, hospital, lungs, heart, symptoms, cough, sick or emergency, in either language.
- Do not use alarming words, such as dangerous, toxic, deadly, hazardous or panic, in either language.
- Do not blame, judge or label the neighborhood or the people who live there.
- Do not mention AQI numbers.
- Use commas and periods. Do not use dashes.
- Write plain text, with no markdown or HTML."""


_KIND_NOTES = {
    "forecast": "Use {place}, {chance} and {hours} in both languages.",
    "sensor_first": "Use {place} in both languages. Say that a nearby sensor shows the air has reached the level now.",
    "improving": ("Use {place} and {since_time} in both languages. Say that the air is getting better. "
                  "Do not say it is getting worse, and do not name red or purple."),
}


def _validate(level: str, kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; expected one of {KINDS}")
    if level not in LEVELS_IN:
        raise ValueError(f"unknown level {level!r}; expected one of {LEVELS_IN}")
    if level == "improving" and kind != "improving":
        raise ValueError("level 'improving' goes only with kind 'improving'")


def _model_level(level: str, kind: str) -> str:
    """The level Claude is told: improving notes are always level 'improving'."""
    return "improving" if kind == "improving" else level


def build_user_prompt(place_label: str, level: str, kind: str, trend: str) -> str:
    """The user message: the place label, the level, the kind and the trend
    phrase, plus which placeholders this kind of message uses. Nothing else
    (no subscriber data, no numbers from code)."""
    _validate(level, kind)
    if has_digits(trend):
        raise ValueError("the trend phrase must not contain digits")
    allowed = ", ".join("{%s}" % name for name in PLACEHOLDERS_BY_KIND[kind])
    return (
        f"place: {place_label}\n"
        f"level: {_model_level(level, kind)}\n"
        f"kind: {kind}\n"
        f"trend: {trend}\n"
        f"Placeholders for this message: {allowed}. {_KIND_NOTES[kind]}"
    )


# ── Trend phrase (built by code, no digits) ──────────────────────────────────
def trend_word(nowcast_recent: Optional[Sequence[Optional[float]]]) -> Optional[str]:
    """'rising quickly', 'rising', 'steady' or 'falling' from the last few
    hourly NowCast values (oldest first, newest last; None for a missing hour).
    Compares the newest valid value with the oldest one, per hour between them:
    up 5 µg/m³ an hour or more is rising quickly, up 1 or more is rising, down 1
    or more is falling, anything else is steady. None with fewer than two
    valid values."""
    points = []
    for i, v in enumerate(list(nowcast_recent or [])):
        if v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            points.append((i, f))
    if len(points) < 2:
        return None
    (i0, v0), (i1, v1) = points[0], points[-1]
    rate = (v1 - v0) / (i1 - i0)
    if rate >= TREND_FAST:
        return "rising quickly"
    if rate >= TREND_SLOW:
        return "rising"
    if rate <= -TREND_SLOW:
        return "falling"
    return "steady"


_TREND_TEXT = {
    "rising quickly": "particle levels have been rising quickly",
    "rising": "particle levels have been rising",
    "steady": "particle levels have been steady",
    "falling": "particle levels have been falling",
}


def trend_phrase(kind: str, level: str, nowcast_recent: Optional[Sequence[Optional[float]]],
                 prob: Optional[float]) -> str:
    """A short English phrase, without digits or number words, describing the
    recent trend and the situation, for example
    'particle levels have been rising quickly; the air may reach orange in the next few hours'.

    An improving note leaves a rising trend out: the note says the air has got
    better, and the check fails an improving note that says levels are rising."""
    _validate(level, kind)
    if kind == "forecast":
        likely = prob is not None and math.isfinite(float(prob)) and float(prob) >= LIKELY_PROB
        verb = "is likely to reach" if likely else "may reach"
        situation = f"the air {verb} {level} in the next few hours"
    elif kind == "sensor_first":
        situation = f"a nearby sensor shows the air has reached {level}"
    else:
        situation = "the air has gone back below orange and stayed there"
    trend = trend_word(nowcast_recent)
    if kind == "improving" and trend in ("rising", "rising quickly"):
        trend = None
    return f"{_TREND_TEXT[trend]}; {situation}" if trend else situation


# ── Placeholder values (code fills them; the model never writes numbers) ─────
def _local_datetime(value: Any) -> datetime:
    """A datetime, or an ISO string, as local (America/Chicago) wall time.
    Naive values are taken as local already; aware ones are converted."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise TypeError(f"since_local must be a datetime or an ISO string, not {type(value).__name__}")
    if dt.tzinfo is not None:
        dt = dt.astimezone(ZoneInfo(C.LOCAL_TZ))
    return dt


def values_for(kind: str, prob: Optional[float], since_local: Any,
               hours: int = C.HORIZON_H) -> dict:
    """Placeholder values in each language: {"en": {...}, "es": {...}}.
    forecast: chance (templates.format_chance) and hours; improving: since_time
    (templates.format_hour); sensor_first: nothing. The caller adds "place"
    from the ZIP labels. Raises ValueError when a value the case needs is missing."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; expected one of {KINDS}")
    en: dict = {}
    es: dict = {}
    if kind == "forecast":
        if prob is None or not math.isfinite(float(prob)):
            raise ValueError("a forecast message needs the calibrated probability (prob)")
        chance = templates.format_chance(float(prob))
        en.update(chance=chance, hours=str(int(hours)))
        es.update(chance=chance, hours=str(int(hours)))
    elif kind == "improving":
        if since_local is None:
            raise ValueError("an improving note needs since_local (when the air went below orange)")
        t = _local_datetime(since_local)
        en["since_time"] = templates.format_hour(t, "en")
        es["since_time"] = templates.format_hour(t, "es")
    return {"en": en, "es": es}


def fill_known(text: str, values: dict) -> str:
    """Replace the allowed placeholders that have a value and leave everything
    else as written. Used to score a message and to show a failed one; a
    message that passed is filled with `templates.fill`."""
    for name in templates.PLACEHOLDERS:
        if name in values:
            text = text.replace("{%s}" % name, str(values[name]))
    return text


# ── Small checks, also used by the tests of the fixed templates ──────────────
def has_digits(text: str) -> bool:
    """True if the text has any Unicode digit or other numeric character."""
    return any(ch.isnumeric() for ch in text)


# An allowed placeholder, any other {...}, or a lone brace, scanned left to right.
_BRACE_TOKEN = re.compile("|".join([re.escape(t) for t in _ALLOWED_TOKENS] + [r"\{[^{}]*\}", r"[{}]"]))


def bad_placeholders(text: str) -> list[str]:
    """Every use of a curly brace that is not exactly {place}, {chance},
    {hours} or {since_time}, as written, in order, without repeats
    ("{{place}}" gives "{" and "}")."""
    out: list[str] = []
    for m in _BRACE_TOKEN.finditer(text):
        token = m.group(0)
        if token not in _ALLOWED_TOKENS and token not in out:
            out.append(token)
    return out


# Markdown and HTML characters. email_render escapes Claude's text, so markup
# would show in the email exactly as typed, for example **orange** or <b>orange</b>.
MARKUP_CHARS = "*_`#<>[]|"


def markup_chars(text: str) -> list[str]:
    """The markdown or HTML characters (* _ ` # < > [ ] |) in the text, in the
    order they first appear. The allowed placeholders are removed first, so the
    underscore in {since_time} does not count; any other placeholder keeps its
    characters ("{since_hour}" gives "_")."""
    for token in _ALLOWED_TOKENS:
        text = text.replace(token, "")
    out: list[str] = []
    for ch in text:
        if ch in MARKUP_CHARS and ch not in out:
            out.append(ch)
    return out


def word_count(text: str) -> int:
    """Words separated by spaces that contain at least one letter or digit."""
    return sum(1 for token in text.split() if any(ch.isalnum() for ch in token))


def _fold(text: str) -> str:
    """Lower case without accents, for the word lists matched without accents."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _lower(text: str) -> str:
    """Lower case with the accents kept (composed), for TU_FORMS."""
    return unicodedata.normalize("NFC", text.casefold())


def _without_placeholders(text: str) -> str:
    """The text with each allowed placeholder replaced by a space, so a word
    check never sees "chance" in {chance} (and never a filled-in place name)."""
    for token in _ALLOWED_TOKENS:
        text = text.replace(token, " ")
    return text


def _compile_words(words: Sequence[str], fold: bool = True) -> list[tuple[str, re.Pattern]]:
    """(word as listed, pattern) for each word or phrase, without repeats. A
    pattern matches a whole word in text made lower case (and without accents
    when `fold`); the words of a phrase may have any spaces between them."""
    norm = _fold if fold else _lower
    seen: dict[str, str] = {}
    for word in words:
        seen.setdefault(norm(word), word)
    out = []
    for key, word in seen.items():
        body = r"\s+".join(re.escape(part) for part in key.split())
        out.append((word, re.compile(r"(?<!\w)" + body + r"(?!\w)")))
    return out


def _found(compiled: list[tuple[str, re.Pattern]], text: str, fold: bool = True) -> list[str]:
    """The listed words of `compiled` that the text has, in list order."""
    norm = _fold(text) if fold else _lower(text)
    return [word for word, pattern in compiled if pattern.search(norm)]


_BANNED = _compile_words([word for words in BANNED_WORDS.values() for word in words])


def banned_words(text: str) -> list[str]:
    """The banned words found in the text (as listed in BANNED_WORDS), whole
    words only, ignoring case and accents."""
    return _found(_BANNED, text)


_NUMBER = {lang: _compile_words(words) for lang, words in NUMBER_WORDS.items()}


def number_words(text: str, lang: str) -> list[str]:
    """The numbers and times in words (NUMBER_WORDS for `lang`) in the text, as
    listed, whole words only, ignoring case, accents and the placeholders."""
    return _found(_NUMBER[lang], _without_placeholders(text))


_LEVEL_PATTERNS = {name: {lang: _compile_words(words) for lang, words in by_lang.items()}
                   for name, by_lang in LEVEL_WORDS.items()}
_PURPLE_NAME_PATTERNS = {lang: _compile_words(words) for lang, words in PURPLE_NAME.items()}
# Every use of red's name in folded text. Group 1 is set when purple's "very"
# ("muy") comes before it and group 2 when the rest of orange's name follows.
_RED_NAME_USES = {
    "en": re.compile(r"(?<!\w)(very\s+)?unhealthy(?!\w)"
                     r"(\s+(?:(?:levels?|air)\s+)?for\s+(?:people\s+in\s+)?sensitive\s+(?:groups|people)(?!\w))?"),
    "es": re.compile(r"(?<!\w)(muy\s+)?insalubres?(?!\w)"
                     r"(\s+para\s+(?:los\s+|las\s+|la\s+)?(?:grupos\s+sensibles|personas\s+sensibles|gente\s+sensible)"
                     r"(?!\w))?"),
}


def _names_red(text: str, lang: str) -> bool:
    """True when the text uses red's official name on its own: "unhealthy"
    ("insalubre") that is neither the start of orange's name nor the end of
    purple's. Any letter case, accents ignored."""
    return any(m.group(1) is None and m.group(2) is None for m in _RED_NAME_USES[lang].finditer(_fold(text)))


def level_problems(text: str, lang: str, kind: str, level: str) -> list[str]:
    """How one language's text gets the level wrong, as the ends of the
    "level:<lang>:..." reasons, in this order:

    * "missing_<level>" when a forecast or sensor_first text does not name its
      level's color (a purple forecast may say red instead: its fixed
      template is the red forecast);
    * every word of a higher level that the text uses: the higher levels'
      colors, then at orange "unhealthy" or "insalubre" (red's name) used on
      its own (`RED_NAME`), then "very unhealthy" or "muy insalubre"
      (purple's name) when the level is below purple.

    For an improving note `level` is the episode's level. The note need not
    name a color, but must not name one above the episode's; "improving" (the
    episode's level is not known, and Claude is never told it) counts as
    orange. Whole words, any letter case, accents ignored, placeholders
    skipped (a place name such as Red Bird never counts)."""
    _validate(level, kind)
    text = _without_placeholders(text)
    order = templates.LEVELS                         # orange, red, purple: lowest first
    base = level if level in order else "orange"
    out: list[str] = []
    if kind != "improving":
        accepted = (level, "red") if (kind == "forecast" and level == "purple") else (level,)
        if not any(_found(_LEVEL_PATTERNS[name][lang], text) for name in accepted):
            out.append(f"missing_{level}")
    for name in order[order.index(base) + 1:]:
        out.extend(_found(_LEVEL_PATTERNS[name][lang], text))
    if base == "orange" and _names_red(text, lang):
        out.append(RED_NAME[lang])
    if base != "purple":
        out.extend(_found(_PURPLE_NAME_PATTERNS[lang], text))
    return out


_WORSENING = {lang: _compile_words(words) for lang, words in WORSENING_WORDS.items()}


def worsening_words(text: str, lang: str) -> list[str]:
    """The words in the text that say the air is getting worse
    (WORSENING_WORDS for `lang`), as listed; whole words, any letter case,
    accents ignored."""
    return _found(_WORSENING[lang], _without_placeholders(text))


_ENGLISH = _compile_words(ENGLISH_WORDS)
_SPANISH = _compile_words(SPANISH_WORDS)
_TU = _compile_words(TU_FORMS, fold=False)


def english_words(text: str) -> list[str]:
    """The English function words (ENGLISH_WORDS) in a text meant to be
    Spanish; whole words, any letter case, placeholders skipped ("chance" in
    {chance} does not count)."""
    return _found(_ENGLISH, _without_placeholders(text))


def spanish_words(text: str) -> list[str]:
    """The Spanish-only words (SPANISH_WORDS) in a text meant to be English;
    whole words, any letter case, accents ignored."""
    return _found(_SPANISH, _without_placeholders(text))


def tu_forms(text: str) -> list[str]:
    """The tú forms (TU_FORMS) in a Spanish text; whole words, any letter case,
    accents as written ("estas horas" has none, "estás" is one)."""
    return _found(_TU, _without_placeholders(text), fold=False)


def _same_text(a: str, b: str) -> bool:
    """True when two texts are the same once lower case, without the
    placeholders and with the spaces evened out."""
    def norm(t: str) -> str:
        return " ".join(_lower(_without_placeholders(t)).split())
    return norm(a) == norm(b)


# Placeholder-use rules: these would print something like "40%%" or "4 PM PM".
_DOUBLED_AFTER = {
    "chance": re.compile(r"\{chance\}\s*(?:%|percent\b|per\s+cent\b|por\s*ciento\b)", re.I),
    "since_time": re.compile(r"\{since_time\}\s*(?:[ap]\.?\s?m\b\.?|o['\u2019]?clock\b|horas?\b|hrs?\b)", re.I),
}
_DOUBLED_PLACE = re.compile(r"(?:\bzip(?:\s+code)?|c[oó]digo\s+postal)\s*\{place\}", re.I)
# {hours} is a number of hours ("3"), never a clock time: "by {hours} PM" or "a las {hours}" would
# print a time of day that the forecast never gave.
_HOURS_AS_CLOCK = re.compile(
    r"\{hours\}\s*(?:[ap]\.?\s?m\b\.?|o['\u2019]?clock\b)|\ba\s+las\s+\{hours\}", re.I)
# The Spanish place label starts with "el" for every ZIP but West Dallas ("el
# código postal 75216"), so an article or contraction before {place} would
# print "en el el código postal" or "al el código postal". Other words that go
# before a noun, such as un, su or este, would print "su el código postal".
_ARTICLE_BEFORE_PLACE = re.compile(
    r"\b(?:el|la|los|las|al|del|un|una|unos|unas|su|sus|este|esta|estos|estas|ese|esa|esos|esas"
    r"|nuestro|nuestra|nuestros|nuestras)\s+\{place\}", re.I)


def _doubled(text: str) -> list[str]:
    out = [name for name, pattern in _DOUBLED_AFTER.items() if pattern.search(text)]
    if _DOUBLED_PLACE.search(text):
        out.append("place")
    return out


# The project's style rule: no em dashes in user-facing text, and en dashes only
# in numeric ranges. Claude's text has no numbers, so it may have no dash at all:
# no character that Unicode files as a dash (category Pd) other than the hyphens
# used inside words (U+002D, U+2010 and U+2011), no minus sign (U+2212) or
# box-drawing line (U+2500, U+2501), which look like dashes, no run of two or
# more hyphens ("--", typed for an em dash), and no hyphen with a space or the
# end of the text on both sides (" - ", typed for a dash).
_HYPHENS = "-\u2010\u2011"
_DASH_LOOKALIKES = "\u2212\u2500\u2501"
# Reported as em_dash: the em dash, characters drawn like it and "--". Every
# other dash is reported as en_dash.
_EM_DASHES = "\u2014\u2015\u2e3a\u2e3b\ufe58\ufe31\u2500\u2501"
_DASH_SCAN = re.compile(r"[-\u2010\u2011]{2,}|.", re.S)
_SPACED_HYPHEN = re.compile(r"(?:(?<=\s)|^)[-\u2010\u2011](?=\s|$)")


def dash_chars(text: str) -> list[str]:
    """The dashes in the text, in the order they first appear, each once: every
    character of Unicode category Pd except the hyphens U+002D, U+2010 and
    U+2011, the minus sign U+2212, the box-drawing lines U+2500 and U+2501,
    "--" for any run of two or more hyphens, and " - " for one hyphen with a
    space or the end of the text on both sides (a hyphen inside a word, as in
    "short-term", is not a dash)."""
    out: list[str] = []
    spaced = {m.start() for m in _SPACED_HYPHEN.finditer(text)}
    for m in _DASH_SCAN.finditer(text):
        token = m.group(0)
        if len(token) > 1:
            token = "--"
        elif token in _HYPHENS:
            if m.start() not in spaced:
                continue
            token = " - "
        elif not (token in _DASH_LOOKALIKES or unicodedata.category(token) == "Pd"):
            continue
        if token not in out:
            out.append(token)
    return out


# ── Readability (textstat) ───────────────────────────────────────────────────
class ReadabilityUnavailable(RuntimeError):
    """textstat cannot score English without the CMU Pronouncing Dictionary."""


_CMUDICT_OK = False
_CMUDICT_TRIED = False
CMUDICT_DOWNLOAD_TIMEOUT_S = 30.0


def cmudict_available() -> bool:
    """True when NLTK's CMU Pronouncing Dictionary (textstat's syllable
    source for English) is installed. Never downloads anything."""
    global _CMUDICT_OK
    if _CMUDICT_OK:
        return True
    try:
        import nltk
        nltk.data.find("corpora/cmudict")
    except (ImportError, LookupError):
        return False
    _CMUDICT_OK = True
    return True


def ensure_cmudict(force: bool = False) -> bool:
    """Install the CMU Pronouncing Dictionary with NLTK if it is missing. This
    is a network download, done on purpose before real API calls, at most once
    per process unless `force`. True when the dictionary is available."""
    global _CMUDICT_TRIED
    if cmudict_available():
        return True
    if _CMUDICT_TRIED and not force:
        return False
    _CMUDICT_TRIED = True
    import socket
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(CMUDICT_DOWNLOAD_TIMEOUT_S)
    try:
        import nltk
        nltk.download("cmudict", quiet=True, raise_on_error=False)
    except Exception:              # no network, or no NLTK: the check fails closed later
        return False
    finally:
        socket.setdefaulttimeout(old_timeout)
    return cmudict_available()


def fk_grade(text: str) -> float:
    """textstat's Flesch-Kincaid grade of an English text. Raises
    ReadabilityUnavailable instead of letting textstat download its dictionary."""
    if not cmudict_available():
        raise ReadabilityUnavailable(
            "textstat needs the CMU Pronouncing Dictionary: run messages.ensure_cmudict() "
            "or python -m nltk.downloader cmudict")
    import textstat
    return float(textstat.flesch_kincaid_grade(text))


# ── The checks ───────────────────────────────────────────────────────────────
_FENCE = re.compile(r"```[A-Za-z0-9_-]*[ \t]*\n?(.*?)\n?[ \t]*```", re.S)


def _unique_keys(pairs: list) -> dict:
    """json.loads hook: a key given twice makes the reply ambiguous (only the
    last copy would be checked), so it is not accepted."""
    obj: dict = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key {key!r}")
        obj[key] = value
    return obj


def _no_constant(name: str) -> Any:
    """json.loads hook: NaN and Infinity are not JSON."""
    raise ValueError(f"{name} is not valid JSON")


def _parse(raw_text: Optional[str]) -> Optional[dict]:
    """The JSON object in the reply: surrounding whitespace and one surrounding
    markdown code fence may be stripped, nothing else. None if it is not one
    strict JSON object (no repeated keys, no NaN or Infinity)."""
    if raw_text is None:
        return None
    text = raw_text.strip()
    fenced = _FENCE.fullmatch(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        obj = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_constant)
    except (TypeError, ValueError, RecursionError):  # JSONDecodeError is a ValueError;
        return None                                  # very deep nesting raises RecursionError
    return obj if isinstance(obj, dict) else None


def _grade_text(grade: float) -> str:
    """A failing grade for the reason code: one decimal, or more when one
    decimal would read as the limit itself (8.04 is "8.04", not "8.0")."""
    for places in (1, 2, 3, 4):
        text = f"{grade:.{places}f}"
        if float(text) > FK_MAX:
            return text
    return repr(grade)


def check(raw_text: Optional[str], kind: str, values: dict,
          level: Optional[str] = None) -> tuple[bool, list[str], Optional[dict]]:
    """Run every check on Claude's raw reply and collect every reason.

    `values` is {"en": {...}, "es": {...}} including "place" (the label for
    that language). `level` is the alert's level (orange, red or purple; for
    an improving note, the episode's level, or "improving" when it is not
    known). `generate` always passes it. Without it (None) the level rules
    (reasons "level:...") are skipped, for callers that only want the parsed
    text; every other rule still runs. Returns (passed, reasons, parsed) where
    parsed is {"en": text or None, "es": text or None} (stripped, placeholders
    not filled) or None when the reply is not a JSON object.

    The word rules below (number words, level, worsening, language and tú
    forms) match whole words in any letter case, on the reply as written with
    the placeholders taken out, never filled in, so a place name can never
    trigger them.

    Reasons (short codes, in this order):
      1. invalid_json (also for repeated keys, NaN or Infinity), missing_language:<lang>
      2. digits:<lang>, number_word:<lang>:<word> (a number or time in words:
         NUMBER_WORDS), bad_placeholder:<token>, no_value:<token> (an allowed
         placeholder this kind of message has no value for), missing_place:<lang>,
         missing_chance:<lang> (forecasts), doubled:<lang>:<name> (the text
         repeats what the value already says, as in "{chance}%" or "ZIP {place}"),
         hours_as_clock:<lang> ({hours} used as a time of day, as in "by {hours}
         PM" or "a las {hours}": its value is a number of hours),
         article_before_place:es (el, la, los, las, al or del, or another word
         that goes before a noun such as un, su or este, right before {place}:
         the Spanish label already starts with "el"),
         em_dash:<lang> and en_dash:<lang> (the project's style rule for
         user-facing text: no em dashes, en dashes only in numeric ranges, so
         no dash at all here: em_dash for the em dash, characters drawn like
         it and "--"; en_dash for every other dash, a spaced " - " included,
         see `dash_chars`),
         markup:<lang> (markdown or HTML characters, * _ ` # < > [ ] |, outside
         the allowed placeholders: the email would show them as typed)
      3. too_long:<lang>:<words>
      4. fk_grade:<grade> (English; the unrounded grade must be 8 or lower, and
         the code shows it with one decimal, or more when one would read 8.0),
         or fk_unavailable when textstat cannot run
      5. banned:<lang>:<word>
      6. level:<lang>:missing_<level> and level:<lang>:<word> (`level_problems`:
         an alert must name its level's color and no higher level),
         worsening:<lang>:<word> (an improving note must not say the air is
         getting worse: WORSENING_WORDS)
      7. language:es (the Spanish text is the English text again, or has
         English function words: ENGLISH_WORDS), language:en (the English
         text has Spanish-only words: SPANISH_WORDS), tu_form:es (the Spanish
         text uses tú instead of usted: TU_FORMS)
    """
    if level is None:
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}; expected one of {KINDS}")
    else:
        _validate(level, kind)
    obj = _parse(raw_text)
    if obj is None:
        return False, ["invalid_json"], None

    reasons: list[str] = []
    texts: dict[str, str] = {}
    for lang in templates.LANGS:
        v = obj.get(lang)
        if isinstance(v, str) and v.strip():
            texts[lang] = v.strip()
        else:
            reasons.append(f"missing_language:{lang}")
    parsed = {lang: texts.get(lang) for lang in templates.LANGS}

    vals = {lang: dict((values or {}).get(lang) or {}) for lang in templates.LANGS}

    # 2. digits, numbers in words and placeholders
    for lang, text in texts.items():
        if has_digits(text):
            reasons.append(f"digits:{lang}")
    for lang, text in texts.items():
        for word in number_words(text, lang):
            reasons.append(f"number_word:{lang}:{word}")
    for lang, text in texts.items():
        for token in bad_placeholders(text):
            code = f"bad_placeholder:{token}"
            if code not in reasons:
                reasons.append(code)
    for lang, text in texts.items():
        for name in templates.PLACEHOLDERS:
            token = "{%s}" % name
            if token in text and name not in vals[lang]:
                code = f"no_value:{token}"
                if code not in reasons:
                    reasons.append(code)
    for lang, text in texts.items():
        if "{place}" not in text:
            reasons.append(f"missing_place:{lang}")
    if kind == "forecast":
        for lang, text in texts.items():
            if "{chance}" not in text:
                reasons.append(f"missing_chance:{lang}")
    for lang, text in texts.items():
        for name in _doubled(text):
            reasons.append(f"doubled:{lang}:{name}")
    for lang, text in texts.items():
        if _HOURS_AS_CLOCK.search(text):
            reasons.append(f"hours_as_clock:{lang}")
    if "es" in texts and _ARTICLE_BEFORE_PLACE.search(texts["es"]):
        reasons.append("article_before_place:es")
    for lang, text in texts.items():
        dashes = dash_chars(text)
        if any(d == "--" or d in _EM_DASHES for d in dashes):
            reasons.append(f"em_dash:{lang}")
        if any(d != "--" and d not in _EM_DASHES for d in dashes):
            reasons.append(f"en_dash:{lang}")
    for lang, text in texts.items():
        if markup_chars(text):
            reasons.append(f"markup:{lang}")

    # 3. length, after filling
    filled = {lang: fill_known(text, vals[lang]) for lang, text in texts.items()}
    for lang, text in filled.items():
        n = word_count(text)
        if n > MAX_WORDS:
            reasons.append(f"too_long:{lang}:{n}")

    # 4. English reading level, after filling (Claude's sentences only). The
    # unrounded score is compared, so 8.04 fails "grade 8 or lower".
    if "en" in filled:
        try:
            grade = float(fk_grade(filled["en"]))
        except Exception:
            reasons.append("fk_unavailable")
        else:
            if not grade <= FK_MAX:                   # also fails a NaN score
                reasons.append(f"fk_grade:{_grade_text(grade)}")

    # 5. banned words, in what Claude wrote
    for lang, text in texts.items():
        for word in banned_words(text):
            reasons.append(f"banned:{lang}:{word}")

    # 6. the level, and an improving note that says the air is getting worse
    if level is not None:
        for lang, text in texts.items():
            for problem in level_problems(text, lang, kind, level):
                reasons.append(f"level:{lang}:{problem}")
    if kind == "improving":
        for lang, text in texts.items():
            for word in worsening_words(text, lang):
                reasons.append(f"worsening:{lang}:{word}")

    # 7. each text in its own language, and usted in Spanish
    if "es" in texts:
        copied = "en" in texts and _same_text(texts["es"], texts["en"])
        if copied or english_words(texts["es"]):
            reasons.append("language:es")
    if "en" in texts and spanish_words(texts["en"]):
        reasons.append("language:en")
    if "es" in texts and tu_forms(texts["es"]):
        reasons.append("tu_form:es")

    return (not reasons), reasons, parsed


# ── Generating one message ───────────────────────────────────────────────────
def make_client(api_key: Optional[str] = None, max_retries: Optional[int] = None):
    """A real Anthropic client. The SDK is imported here, never at module
    import, so the web service does not load it. `max_retries` goes to the
    SDK when given (the client a CallGuard builds uses 0); None keeps the
    SDK's default of 2 retries."""
    import anthropic
    key = api_key if api_key is not None else C.env("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")
    options: dict = {"api_key": key}
    if max_retries is not None:
        options["max_retries"] = max_retries
    return anthropic.Anthropic(**options)


@dataclass
class CallGuard:
    """Shared by one hourly run: pass the same guard to every `generate` call
    of the run. It keeps a failing, rate-limited or slow API from holding the
    hourly job past its time limit:

    * A failed call costs the run one request (one attempt under the
      LLM_TIMEOUT_S timeout, with no retries and no waiting for a retry-after
      header) instead of slow retries for every ZIP.
    * Once the run's calls have taken `budget_s` seconds in all, the run makes
      no more calls. The call that reaches the budget is still used, so the
      calls of a run take at most the budget plus one call.
    * Once the clock reaches `deadline` (the run's own time limit), the run
      makes no more calls either, however little time its calls have taken.

    tripped: None while calls are allowed. A failed call sets it to the
        exception's class name; a `generate` call that finds the budget used
        up sets it to "time_budget", and one that finds the deadline passed
        sets it to "run_time_limit". From then on every `generate` call with
        this guard makes no request and uses the template, with reason
        "api_skipped:<tripped>". A `generate` call that could not call anyway
        (no client and no ANTHROPIC_API_KEY) leaves the guard as it is and
        gives reason "no_api_key".
    client: the client the run reuses. When `generate` is given no client,
        the first call with this guard builds one without retries
        (make_client(max_retries=0)) and keeps it here for the rest of the run.
    budget_s: once the run's calls have taken this many seconds in all, no
        more calls start (GUARD_BUDGET_S, 5 minutes); None for no limit.
    spent_s: the seconds the run's calls have taken so far, failed calls
        included.
    deadline: a time on the `_clock` clock (time.monotonic) after which no
        call starts; None for none.
    """
    tripped: Optional[str] = None
    client: Any = field(default=None, repr=False)
    budget_s: Optional[float] = GUARD_BUDGET_S
    spent_s: float = 0.0
    deadline: Optional[float] = None


_clock = time.monotonic        # times the calls a CallGuard counts; tests replace it


def _is_sdk_client(client: Any) -> bool:
    """True for a client from the anthropic package (a real call is coming),
    False for a stand-in such as a test fake."""
    return type(client).__module__.split(".", 1)[0] == "anthropic"


def _response_text(resp: Any) -> str:
    """The text blocks of a Messages response, joined (thinking blocks skipped)."""
    parts = []
    for block in getattr(resp, "content", None) or []:
        if isinstance(block, dict):
            if block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        elif getattr(block, "type", None) == "text":
            parts.append(str(getattr(block, "text", "") or ""))
    return "".join(parts)


_ES_DE_EL = re.compile(r"\b([Dd])el? el (?=código postal\b)")
_ES_A_EL = re.compile(r"\b([Aa]) el (?=código postal\b)")


def _tidy(text: str, lang: str) -> str:
    """One line of text; in Spanish, 'de el código postal' becomes 'del código
    postal' and 'a el' becomes 'al' (the Spanish ZIP label starts with 'el')."""
    text = " ".join(text.split())
    if lang == "es":
        text = _ES_DE_EL.sub(lambda m: m.group(1) + "el ", text)
        text = _ES_A_EL.sub(lambda m: m.group(1) + "l ", text)
    return text


# "in {hours} hours", "in about {hours} hours", "in {hours} hours from now"; "en / dentro de / en unas
# {hours} horas", "en {hours} horas más".
_IN_HOURS = {
    "en": (re.compile(r"\b(i)n (?:about |around |roughly )?\{hours\} hours\b(?: from now|['’] time)?",
                      re.IGNORECASE),
           "n the next {hours} hours"),
    "es": (re.compile(r"\b(e|d)(?:n|entro de) (?:unas |cerca de |aproximadamente )?\{hours\} horas\b"
                      r"(?: más(?! o menos)| (?:a partir|después) de ahora| desde ahora)?", re.IGNORECASE),
           "n las próximas {hours} horas"),
}


def _as_window(core: dict, kind: str, vals: dict, level: str) -> dict:
    """A forecast's sentences with its time as a window: "in 3 hours" and, more so, "en 3 horas" or
    "dentro de 3 horas" read as three hours from now, but the forecast is for any of the next three.
    The new words pass the same checks as the model's own; if they do not (a sentence at the length
    or reading limit), the model's stay."""
    if kind != "forecast":
        return core
    out = {}
    for lang, (pattern, window) in _IN_HOURS.items():
        first = {"en": "i", "es": "e"}[lang]
        out[lang] = pattern.sub(lambda m: (first.upper() if m.group(1).isupper() else first) + window, core[lang])
    if out == core or not check(json.dumps(out), kind, vals, level)[0]:
        return core
    return out


def _template_level(level: str) -> str:
    """Improving notes share one template; any alert level finds it."""
    return level if level in templates.LEVELS else "orange"


def generate(place_label: str, place_label_es: str, level: str, kind: str, trend: str,
             values: dict, client: Any = None, log: Optional[Callable[[dict], Any]] = None,
             zip_code: Optional[str] = None, alert_id: Optional[int] = None,
             guard: Optional[CallGuard] = None, far: bool = False) -> dict:
    """Write one message (both languages, one model call) and check it.

    Returns {"en": filled core text, "es": filled core text, "used": "ai" or
    "template", "passed": bool, "reasons": [...], "raw": Claude's raw reply or
    None, "model": model id}. `email_render.alert_email` puts the core text into
    the email. `level` is the alert's level; for an
    improving note, the episode's level (or "improving"). The checks get it
    too (`check`).

    With no client to call (none injected and none kept on the guard) and
    without ANTHROPIC_API_KEY, no call is made and the template is used
    (reason "no_api_key", with or without a guard, which is then left as it
    is). Any error from the call is reason "api_error:<ExceptionName>". Before
    a call through the real SDK (its own client, or an injected anthropic
    client) it makes sure textstat's dictionary is installed
    (`ensure_cmudict`); test fakes trigger no download.

    With a `guard` (one CallGuard shared by the hourly run): once the guard
    has tripped, no call is made and the template is used (reason
    "api_skipped:<ExceptionName>", "api_skipped:time_budget" or
    "api_skipped:run_time_limit"); without an injected client, the guard's
    client is used, built once with no retries; the time of each call is
    added to guard.spent_s; and an error from the call trips the guard, as
    does reaching its time budget or its deadline. Without a guard, every
    call is made, and without an injected client each call builds a new
    client with the SDK's default retries.

    `far` is for a ZIP whose only sensor is more than 2 km away: the text then says "the closest
    sensor" where it says "a nearby sensor" (templates.closest_sensor).

    `log(row)` is called once with the alert_messages columns; an error inside
    `log` is reported on stderr and does not stop the alert.
    """
    _validate(level, kind)
    model = C.llm_model()
    inputs = {"place": place_label, "level": _model_level(level, kind), "kind": kind, "trend": trend}
    vals = {
        "en": {**((values or {}).get("en") or {}), "place": place_label},
        "es": {**((values or {}).get("es") or {}), "place": place_label_es},
    }
    template = templates.fallback(kind, _template_level(level))
    for lang in templates.LANGS:                      # fail before spending a call
        missing = [n for n in templates.placeholders_in(template[lang]) if n not in vals[lang]]
        if missing:
            raise ValueError(f"no value for {missing} in {lang}; build values with values_for()")

    prompt = build_user_prompt(place_label, level, kind, trend)

    raw: Optional[str] = None
    parsed: Optional[dict] = None
    passed = False
    served = model
    if client is None and guard is not None:
        client = guard.client                         # the run's client, once the guard has one
    can_call = client is not None or bool(C.env("ANTHROPIC_API_KEY"))
    if can_call and guard is not None and not guard.tripped:
        if guard.budget_s is not None and guard.spent_s >= guard.budget_s:
            guard.tripped = "time_budget"             # the run's calls have used up their time
        elif guard.deadline is not None and _clock() >= guard.deadline:
            guard.tripped = "run_time_limit"          # the run itself is out of time
    if not can_call:
        reasons = ["no_api_key"]                      # nothing to call with: the guard stays as it is
    elif guard is not None and guard.tripped:
        reasons = [f"api_skipped:{guard.tripped}"]
    else:
        try:
            if client is None:
                ensure_cmudict()                      # a real call: make the readability check possible
                if guard is None:
                    client = make_client()
                else:                                 # one client for the run, no retries
                    client = guard.client = make_client(max_retries=0)
            elif _is_sdk_client(client):
                ensure_cmudict()
            started = _clock()
            try:
                resp = client.messages.create(
                    model=model,
                    max_tokens=MAX_TOKENS,
                    system=SYSTEM_PROMPT,
                    messages=[{"role": "user", "content": prompt}],
                    output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
                    timeout=LLM_TIMEOUT_S,
                )
            finally:
                if guard is not None:                 # failed calls count toward the run's time too
                    guard.spent_s += _clock() - started
            raw = _response_text(resp)
            stop = getattr(resp, "stop_reason", None)
            served = getattr(resp, "model", None) or model
        except Exception as exc:                      # never let one message stop the hourly job
            reasons = [f"api_error:{type(exc).__name__}"]
            if guard is not None:
                guard.tripped = type(exc).__name__    # the rest of the run makes no call
        else:
            passed, reasons, parsed = check(raw, kind, vals, level)
            if stop not in (None, "end_turn", "stop_sequence"):
                passed = False
                reasons.insert(0, f"stop_reason:{stop}")

    if passed and parsed:
        core = _as_window(parsed, kind, vals, level)
        used = "ai"
    else:
        core = template
        used = "template"
    en = _tidy(templates.fill(core["en"], vals["en"], "en"), "en")
    es = _tidy(templates.fill(core["es"], vals["es"], "es"), "es")
    if far:
        en, es = templates.closest_sensor(en, "en"), templates.closest_sensor(es, "es")

    if log is not None:
        row = {"zip": zip_code, "level": level, "kind": kind, "model": served, "inputs": inputs,
               "raw_output": raw, "passed": passed, "reasons": list(reasons), "used": used,
               "en": en, "es": es, "alert_id": alert_id}
        try:
            log(row)
        except Exception as exc:
            print(f"alerts.messages: could not log the message ({type(exc).__name__})", file=sys.stderr)

    return {"en": en, "es": es, "used": used, "passed": passed, "reasons": list(reasons),
            "raw": raw, "model": served}
