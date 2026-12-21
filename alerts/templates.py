"""Fixed text for Shared Skies Alerts (spec Phase 3).

* EPA's protective steps for orange, red and purple air, word for word in
  English (EPA's Air Quality Guide for Particle Pollution) and in the Spanish
  the spec gives (to be reviewed by a native speaker before launch).
* The footer and the distance note, word for word.
* The fallback templates (no AI) for the forecast, sensor-first and improving
  cases at each level, in both languages. A message from the model that fails
  any check is replaced by the template for its case.
* Helpers that fill the placeholders and put a whole message together.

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

# ── EPA protective steps (spec Phase 3, word for word) ───────────────────────
STEPS = {
    "orange": {
        "en": ("Sensitive groups include people with heart or lung disease, older adults, children and "
               "teenagers, minority populations, and outdoor workers. Sensitive groups: Make outdoor "
               "activities shorter and less intense. It's OK to be active outdoors, but take more breaks. "
               "Watch for symptoms such as coughing or shortness of breath. People with asthma: Follow your "
               "asthma action plan and keep quick relief medicine handy. People with heart disease: Symptoms "
               "such as palpitations, shortness of breath, or unusual fatigue may indicate a serious problem. "
               "If you have any of these, contact your health care provider."),
        "es": ("Los grupos sensibles incluyen a personas con enfermedades del corazón o de los pulmones, "
               "adultos mayores, niños y adolescentes, poblaciones minoritarias y personas que trabajan al aire "
               "libre. Grupos sensibles: hagan sus actividades al aire libre más cortas y menos intensas. Está "
               "bien estar activo al aire libre, pero tomen más descansos. Estén atentos a síntomas como tos o "
               "dificultad para respirar. Personas con asma: sigan su plan de acción para el asma y tengan a la "
               "mano su medicamento de alivio rápido. Personas con enfermedades del corazón: síntomas como "
               "palpitaciones, dificultad para respirar o cansancio fuera de lo común pueden indicar un problema "
               "grave. Si tiene alguno de estos síntomas, comuníquese con su proveedor de atención médica."),
    },
    "red": {
        "en": ("Sensitive groups: Avoid long or intense outdoor activities. Consider rescheduling or moving "
               "activities indoors. Everyone else: Reduce long or intense activities. Take more breaks during "
               "outdoor activities."),
        "es": ("Grupos sensibles: eviten las actividades largas o intensas al aire libre. Consideren cambiar el "
               "horario o hacer las actividades bajo techo. Todos los demás: reduzcan las actividades largas o "
               "intensas. Tomen más descansos durante las actividades al aire libre."),
    },
    "purple": {
        "en": ("Sensitive groups: Avoid all physical activity outdoors. Reschedule to a time when air quality "
               "is better or move activities indoors. Everyone else: Avoid long or intense activities. Consider "
               "rescheduling or moving activities indoors."),
        "es": ("Grupos sensibles: eviten toda actividad física al aire libre. Cambien el horario a un momento en "
               "que la calidad del aire sea mejor o hagan las actividades bajo techo. Todos los demás: eviten las "
               "actividades largas o intensas. Consideren cambiar el horario o hacer las actividades bajo techo."),
    },
}

FOOTER = {
    "en": ("Shared Skies Alerts is not a medical service and does not replace AirNow or your doctor. If someone "
           "has trouble breathing, call 911. Written with help from AI and checked by our code. "
           "Unsubscribe: {unsubscribe_link}"),
    "es": ("Shared Skies Alerts no es un servicio médico y no reemplaza a AirNow ni a su médico. Si alguien tiene "
           "dificultad para respirar, llame al 911. Escrito con ayuda de IA y revisado por nuestro código. "
           "Cancelar suscripción: {unsubscribe_link}"),
}

DISTANCE_NOTE = {
    "en": "The closest sensor is about {km} km away, so the air where you are may be different.",
    "es": "El sensor más cercano está a unos {km} km, así que el aire donde usted está puede ser diferente.",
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

SUBJECTS = {
    "forecast": {"en": "Air alert for {place}", "es": "Alerta del aire para {place}"},
    "sensor_first": {"en": "Air alert for {place}", "es": "Alerta del aire para {place}"},
    "improving": {"en": "Air update for {place}", "es": "Actualización del aire para {place}"},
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


def format_km(km: float) -> str:
    """'about {km} km': whole kilometres, at least 1."""
    return str(max(1, int(math.floor(float(km) + 0.5))))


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


def compose(core: str, lang: str, kind: str, level: str, unsubscribe_link: str,
            distance_km: Optional[float] = None) -> str:
    """The whole message body in one language: the (filled) core sentences, then
    EPA's protective steps for the level (alerts only), the distance note when
    the nearest sensor is more than 2 km away, and the footer."""
    parts = [core.strip()]
    if kind != "improving":
        parts.append(STEPS[level][lang])
    if distance_km is not None and distance_km > C.DISTANCE_NOTE_KM:
        parts.append(DISTANCE_NOTE[lang].format(km=format_km(distance_km)))
    parts.append(FOOTER[lang].format(unsubscribe_link=unsubscribe_link))
    return "\n\n".join(parts)


def subject(kind: str, place: str, lang: str) -> str:
    return SUBJECTS[kind][lang].format(place=place)
