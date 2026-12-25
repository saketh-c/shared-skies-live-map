"""Fixed text for Shared Skies Alerts (spec Phase 3).

* What to do, by level: EPA's protective steps (Air Quality Guide for Particle
  Pollution) shortened to one line per reader, in English and Spanish.
  `ADVICE` says what the lines are and what the shortening left out.
* The lines about the sensor's distance, the AI and what the service is not.
* The fallback templates (no AI) for the forecast, sensor-first and improving
  cases at each level, in both languages. A message from the model that fails
  any check is replaced by the template for its case.
* The fixed sentences for the cases the model is not asked about: an alert that
  ends without orange air, and Hazardous air.
* The subject lines, and helpers that fill the placeholders.

No em dashes anywhere in this file's user-facing text.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Optional

from . import config as C

LANGS = ("en", "es")
LEVELS = ("orange", "red", "purple")
KINDS = ("forecast", "sensor_first", "improving")
# Placeholders the model may use; code fills them.
PLACEHOLDERS = ("place", "chance", "hours", "since_time")
KM_PER_MILE = 1.609344
MILE_WORDS = {"en": ("mile", "miles"), "es": ("milla", "millas")}

# ── What to do ───────────────────────────────────────────────────────────────
# Shortened from EPA's Air Quality Guide for Particle Pollution (EPA-452/F-23-002, the file of
# February 2025: https://document.airnow.gov/air-quality-guide-for-particle-pollution.pdf). Each line
# starts with who it is for, so everyone else can skip it. The Spanish follows the English guide, with
# EPA's own Spanish words where they exist: EPA's Spanish edition is from 2016 and leaves out three of
# the groups. It still needs a native speaker's review.
#
# Left out for length, all in the guide each alert links to: "It's OK to be active outdoors" and
# shortness of breath as a reason to slow down (orange), and that heart symptoms "may indicate a serious
# problem". Added: EPA prints the asthma and heart lines only in its orange row, and the alerts repeat
# them for red and purple. The heart line's "shortness of breath" ("falta de aire") and the 911 line's
# "trouble breathing" ("dificultad para respirar") mean nearly the same, so 911 comes last and in bold:
# whoever is unsure which one to follow calls 911.
GUIDE_URL = {
    "en": "https://www.airnow.gov/publications/air-quality-index/air-quality-guide-for-particle-pollution/",
    "es": "https://espanol.airnow.gov/publications/air-quality-index/air-quality-guide-for-particle-pollution/",
}

# EPA's sensitive groups, the people most at risk at every level.
GROUPS = {
    "en": ("This includes children, teens, older adults, pregnant women, outdoor workers, minority populations, "
           "and people with heart or lung disease."),
    "es": ("Esto incluye a niños, adolescentes, adultos mayores, mujeres embarazadas, trabajadores al aire libre, "
           "poblaciones minoritarias y personas con enfermedades del corazón o del pulmón."),
}

# Level -> lines of (who, what to do, what else or "", whether GROUPS says who they are). The first
# line's "what to do" also goes in the inbox preview. "hazardous" is not an alert level: it is what a
# purple alert says from 225.5 µg/m³ on.
ADVICE = {
    "en": {
        "orange": (("Sensitive groups:", "shorter, easier activity outside, more breaks.", "Coughing? Slow down.", True),),
        "red": (("Most at risk:", "avoid long or intense activity outside.",
                 "Consider another time or going inside.", True),
                ("Everyone else:", "cut back on long or intense activity outside, take more breaks.", "", False)),
        "purple": (("Most at risk:", "avoid all physical activity outside.",
                    "Wait for better air or go inside.", True),
                   ("Everyone else:", "avoid long or intense activity outside.",
                    "Consider another time or going inside.", False)),
        "hazardous": (("Everyone:", "avoid all physical activity outside.", "", False),
                      ("Most at risk:", "stay inside and keep activity low.",
                       "Run an air cleaner if you have one. No candles or smoking inside.", True)),
    },
    "es": {
        "orange": (("Grupos sensibles:", "actividades más cortas y ligeras afuera, más descansos.",
                    "Si tosen, bajen el ritmo.", True),),
        "red": (("Personas con mayor riesgo:", "eviten las actividades largas o intensas afuera.",
                 "Consideren hacerlas en otro momento o adentro.", True),
                ("Los demás:", "reduzcan las actividades largas o intensas afuera y tomen más descansos.", "", False)),
        "purple": (("Personas con mayor riesgo:", "eviten toda actividad física afuera.",
                    "Esperen a que mejore el aire o háganla adentro.", True),
                   ("Los demás:", "eviten las actividades largas o intensas afuera.",
                    "Consideren hacerlas en otro momento o adentro.", False)),
        "hazardous": (("Todos:", "eviten toda actividad física afuera.", "", False),
                      ("Personas con mayor riesgo:", "quédense adentro y hagan poca actividad.",
                       "Si tienen purificador de aire, úsenlo. No prendan velas ni fumen adentro.", True)),
    },
}
CONDITIONS = {
    "en": (("Asthma:", "follow your action plan, keep quick relief medicine handy."),
           ("Heart disease:", "palpitations, shortness of breath or unusual tiredness? Call your doctor.")),
    "es": (("Asma:", "siga su plan de acción y tenga a la mano su medicina de alivio rápido."),
           ("Enfermedad del corazón:", "¿palpitaciones, falta de aire o cansancio inusual? Llame a su médico.")),
}
# EPA's note on red and worse: without an air conditioner, staying inside can be dangerous in hot weather.
HEAT = {
    "en": ("Hot inside?", "Go someplace with air conditioning."),
    "es": ("¿Hace calor adentro?", "Vaya a un lugar con aire acondicionado."),
}
HEAT_MONTHS = (5, 6, 7, 8, 9)
CALL_911 = {"en": "Trouble breathing? Call 911.", "es": "¿Dificultad para respirar? Llame al 911."}
# When an alert is over, by the air's category now (EPA's green and yellow rows).
AFTER = {
    "en": {"good": (("Everyone", "can be active outside."),),
           "moderate": (("Most people", "can be active outside."),
                        ("Unusually sensitive?", "Take it easier and watch for coughing or shortness of breath."))},
    "es": {"good": (("Todos", "pueden hacer actividades afuera."),),
           "moderate": (("La mayoría", "puede hacer actividades afuera."),
                        ("¿Muy sensible al aire contaminado?", "Baje el ritmo y fíjese si tiene tos o le falta el aire."))},
}

NOT_MEDICAL = {
    "en": "Not a medical service. Does not replace AirNow or your doctor.",
    "es": "No es un servicio médico. No reemplaza a AirNow ni a su médico.",
}
AI_NOTE = {
    "en": "Written with AI, checked by our code.",
    "es": "Escrito con IA, revisado por nuestro sistema.",
}
DISTANCE_NOTE = {
    "en": "Closest sensor: {miles} away, so your air may differ.",
    "es": "Sensor más cercano: a {miles}, así que su aire puede ser diferente.",
}

# ── Level names (official AQI category names; Spanish as AirNow uses them) ───
LEVEL_NAMES = {
    "orange": {"en": "orange, Unhealthy for Sensitive Groups", "es": "naranja, Insalubre para grupos sensibles"},
    "red": {"en": "red, Unhealthy", "es": "rojo, Insalubre"},
    "purple": {"en": "purple, Very Unhealthy", "es": "morado, Muy insalubre"},
}

# ── Fallback templates (no AI) ───────────────────────────────────────────────
FALLBACK = {
    ("forecast", "orange"): {
        "en": ("Air alert for {place}: there is a {chance} chance the air reaches orange, Unhealthy for "
               "Sensitive Groups, in the next {hours} hours."),
        "es": ("Alerta del aire para {place}: hay un {chance} de probabilidad de que la calidad del aire llegue "
               "al nivel naranja, Insalubre para grupos sensibles, en las próximas {hours} horas."),
    },
    ("forecast", "red"): {
        "en": "Air alert for {place}: there is a {chance} chance the air reaches red, Unhealthy, in the next {hours} hours.",
        "es": ("Alerta del aire para {place}: hay un {chance} de probabilidad de que la calidad del aire llegue "
               "al nivel rojo, Insalubre, en las próximas {hours} horas."),
    },
    ("sensor_first", "orange"): {
        "en": "Air alert for {place}: a nearby sensor shows the air is now orange, Unhealthy for Sensitive Groups.",
        "es": ("Alerta del aire para {place}: un sensor cercano muestra que la calidad del aire está ahora en el "
               "nivel naranja, Insalubre para grupos sensibles."),
    },
    ("sensor_first", "red"): {
        "en": "Air alert for {place}: a nearby sensor shows the air is now red, Unhealthy.",
        "es": ("Alerta del aire para {place}: un sensor cercano muestra que la calidad del aire está ahora en el "
               "nivel rojo, Insalubre."),
    },
    ("sensor_first", "purple"): {
        "en": "Air alert for {place}: a nearby sensor shows the air is now purple, Very Unhealthy.",
        "es": ("Alerta del aire para {place}: un sensor cercano muestra que la calidad del aire está ahora en el "
               "nivel morado, Muy insalubre."),
    },
    ("improving", "orange"): {
        "en": "Air update for {place}: the air is improving. It has stayed below orange since {since_time}.",
        "es": ("Actualización del aire para {place}: la calidad del aire está mejorando. Se ha mantenido por "
               "debajo del nivel naranja desde las {since_time}."),
    },
    ("improving", "red"): {
        "en": "Air update for {place}: the air is improving. It has stayed below orange since {since_time}.",
        "es": ("Actualización del aire para {place}: la calidad del aire está mejorando. Se ha mantenido por "
               "debajo del nivel naranja desde las {since_time}."),
    },
    ("improving", "purple"): {
        "en": "Air update for {place}: the air is improving. It has stayed below orange since {since_time}.",
        "es": ("Actualización del aire para {place}: la calidad del aire está mejorando. Se ha mantenido por "
               "debajo del nivel naranja desde las {since_time}."),
    },
}

# Instead of the model's sentences. "not_reached": the alert was a forecast and the air stayed below
# orange, so "the air has gone back below orange" would be untrue. "below_orange": the same, but
# readings are missing, so we cannot say whether it ever was orange. "hazardous": a sensor at 225.5
# µg/m³ or more, above the highest level the model is told about.
FIXED = {
    "not_reached": {
        "en": "The air in {place} did not reach orange.",
        "es": "El aire en {place} no llegó al nivel naranja.",
    },
    "below_orange": {
        "en": "The air in {place} is below orange.",
        "es": "El aire en {place} está por debajo del nivel naranja.",
    },
    "hazardous": {
        "en": "A nearby sensor shows the air in {place} is now maroon, Hazardous, the highest level.",
        "es": ("Un sensor cercano muestra que la calidad del aire en {place} es ahora Peligrosa, nivel granate, "
               "el más alto."),
    },
}

# {place} is "West Dallas" or "ZIP 75052" ("C.P. 75052" in Spanish). A phone shows about 32 to 40
# characters, so the place, the level and the chance come first; the clock time at the end also keeps two
# alerts for one place from having the same subject. (In Spanish {until} comes with its "de las".)
SUBJECTS = {
    "forecast": {"en": "{place}: {chance} chance of {color} air by {until}",
                 "es": "{place}: posible aire {color} ({chance}) antes {until}"},
    "sensor_first": {"en": "{place}: {color} air now ({at})", "es": "{place}: aire en nivel {color} ahora ({at})"},
    "hazardous": {"en": "{place}: hazardous air now ({at})", "es": "{place}: aire peligroso ahora ({at})"},
    "improving": {"en": "{place}: air alert is over ({at})", "es": "{place}: terminó la alerta del aire ({at})"},
}


def level_for_nowcast(nowcast: Optional[float]) -> Optional[str]:
    """The alert level a NowCast has reached: purple, red, orange or None."""
    if nowcast is None or not math.isfinite(nowcast):
        return None
    if nowcast >= C.PURPLE:
        return "purple"
    if nowcast >= C.LEVEL2:
        return "red"
    if nowcast >= C.LEVEL1:
        return "orange"
    return None


def fallback(kind: str, level: str) -> dict:
    """The fixed template for a case: {'en': ..., 'es': ...} with placeholders."""
    if kind == "forecast" and level == "purple":
        level = "red"            # no purple forecast; a purple forecast would be a red one
    return dict(FALLBACK[(kind, level)])


# ── Formatting the values code puts into the placeholders ────────────────────
def format_chance(p: float) -> str:
    """A calibrated probability as a rounded percentage, 5% steps, 5% to 95%."""
    pct = int(5 * round(100.0 * float(p) / 5.0))
    return f"{min(95, max(5, pct))}%"


def format_hour(local: datetime, lang: str) -> str:
    """'4 PM' / '4 p. m.' for a local datetime (hourly data, so no minutes)."""
    h = local.hour % 12 or 12
    if lang == "es":
        return f"{h} {'a. m.' if local.hour < 12 else 'p. m.'}"
    return f"{h} {'AM' if local.hour < 12 else 'PM'}"


def format_miles(km: float, lang: str) -> str:
    """'5 miles' / '5 millas', '1 mile' / '1 milla': whole miles, at least 1 (the site's Alerts tab
    rounds the same way)."""
    n = max(1, int(math.floor(float(km) / KM_PER_MILE + 0.5)))
    return f"{n} {MILE_WORDS[lang][0 if n == 1 else 1]}"


def distance_note(km: Optional[float], lang: str) -> Optional[str]:
    """The note for a ZIP whose nearest sensor is more than 2 km away, or None."""
    if km is None or not km > C.DISTANCE_NOTE_KM:
        return None
    return DISTANCE_NOTE[lang].format(miles=format_miles(km, lang))


# "a nearby sensor" -> "the closest sensor"; in Spanish also after "de" and "a" ("del", "al").
_NEARBY = {
    "en": (re.compile(r"\b(a) nearby sensor\b", re.IGNORECASE), {"a": "the"}, " closest sensor"),
    "es": (re.compile(r"\b(de un|a un|un) sensor cercano\b", re.IGNORECASE),
           {"de un": "del", "a un": "al", "un": "el"}, " sensor más cercano"),
}


def closest_sensor(text: str, lang: str) -> str:
    """The sentences for a place whose only sensor is miles away (its email also has the distance note):
    "a nearby sensor" becomes "the closest sensor"."""
    pattern, article, rest = _NEARBY[lang]

    def sub(m):
        new = article[m.group(1).lower()]
        return (new[:1].upper() + new[1:] if m.group(1)[0].isupper() else new) + rest
    return pattern.sub(sub, text)


_PH = re.compile(r"\{([a-z_]+)\}")


def placeholders_in(text: str) -> list[str]:
    return _PH.findall(text)


def fill(text: str, values: dict, lang: str) -> str:
    """Replace {place}, {chance}, {hours} and {since_time}; leave nothing unfilled.
    Spanish: 'las 1 a. m./p. m.' becomes 'la 1 ...', and a sentence that starts
    with the place label is capitalised."""
    def sub(m):
        k = m.group(1)
        if k not in values:
            raise KeyError(f"no value for placeholder {{{k}}}")
        return str(values[k])
    out = _PH.sub(sub, text)
    if lang == "es":
        out = re.sub(r"\blas 1 (a|p)\. m\.", r"la 1 \1. m.", out)
        out = re.sub(r"\bLas 1 (a|p)\. m\.", r"La 1 \1. m.", out)
        out = re.sub(r"\b(a|p)\. m\.\.", r"\1. m.", out)     # '4 p. m..' at a sentence end
    return _capitalise_sentences(out)


def _capitalise_sentences(text: str) -> str:
    """Capitalise the first letter of the text and of each sentence. The
    abbreviations in '4 a. m.' and '4 p. m.' do not end a sentence."""
    def cap(m):
        return m.group(1) + m.group(2).upper()
    text = re.sub(r"(^\s*)([a-záéíóúñ])", cap, text)
    return re.sub(r"(?<![\s\d][ap])(?<![ap]\. m)([.!?]\s+)([a-záéíóúñ])", cap, text)


def not_reached(reached: Optional[bool]) -> str:
    """The FIXED sentence for an alert that ends without orange air: False when the readings show it
    stayed below orange, None when some are missing."""
    return "below_orange" if reached is None else "not_reached"
