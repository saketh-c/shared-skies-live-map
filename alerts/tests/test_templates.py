"""Tests for the fixed text and helpers in alerts/templates.py (spec Phase 3).

The expected strings below are copied word for word from the spec
(SHARED_SKIES_ALERTS_SPEC.md, Phase 3: "Protective steps", "Footer and
notes" and "Fallback templates").
"""
import json
import math
from datetime import datetime
from pathlib import Path

import pytest

from alerts import config as C
from alerts import messages as M
from alerts import templates as T

EM_DASH = "\u2014"
EN_DASH = "\u2013"

# ── Copied from the spec, word for word ──────────────────────────────────────
SPEC_STEPS = {
    "orange": {
        "en": "Sensitive groups include people with heart or lung disease, older adults, children and teenagers, minority populations, and outdoor workers. Sensitive groups: Make outdoor activities shorter and less intense. It's OK to be active outdoors, but take more breaks. Watch for symptoms such as coughing or shortness of breath. People with asthma: Follow your asthma action plan and keep quick relief medicine handy. People with heart disease: Symptoms such as palpitations, shortness of breath, or unusual fatigue may indicate a serious problem. If you have any of these, contact your health care provider.",
        "es": "Los grupos sensibles incluyen a personas con enfermedades del corazón o de los pulmones, adultos mayores, niños y adolescentes, poblaciones minoritarias y personas que trabajan al aire libre. Grupos sensibles: hagan sus actividades al aire libre más cortas y menos intensas. Está bien estar activo al aire libre, pero tomen más descansos. Estén atentos a síntomas como tos o dificultad para respirar. Personas con asma: sigan su plan de acción para el asma y tengan a la mano su medicamento de alivio rápido. Personas con enfermedades del corazón: síntomas como palpitaciones, dificultad para respirar o cansancio fuera de lo común pueden indicar un problema grave. Si tiene alguno de estos síntomas, comuníquese con su proveedor de atención médica.",
    },
    "red": {
        "en": "Sensitive groups: Avoid long or intense outdoor activities. Consider rescheduling or moving activities indoors. Everyone else: Reduce long or intense activities. Take more breaks during outdoor activities.",
        "es": "Grupos sensibles: eviten las actividades largas o intensas al aire libre. Consideren cambiar el horario o hacer las actividades bajo techo. Todos los demás: reduzcan las actividades largas o intensas. Tomen más descansos durante las actividades al aire libre.",
    },
    "purple": {
        "en": "Sensitive groups: Avoid all physical activity outdoors. Reschedule to a time when air quality is better or move activities indoors. Everyone else: Avoid long or intense activities. Consider rescheduling or moving activities indoors.",
        "es": "Grupos sensibles: eviten toda actividad física al aire libre. Cambien el horario a un momento en que la calidad del aire sea mejor o hagan las actividades bajo techo. Todos los demás: eviten las actividades largas o intensas. Consideren cambiar el horario o hacer las actividades bajo techo.",
    },
}
SPEC_FOOTER = {
    "en": "Shared Skies Alerts is not a medical service and does not replace AirNow or your doctor. If someone has trouble breathing, call 911. Written with help from AI and checked by our code. Unsubscribe: {unsubscribe_link}",
    "es": "Shared Skies Alerts no es un servicio médico y no reemplaza a AirNow ni a su médico. Si alguien tiene dificultad para respirar, llame al 911. Escrito con ayuda de IA y revisado por nuestro código. Cancelar suscripción: {unsubscribe_link}",
}
SPEC_DISTANCE_NOTE = {
    "en": "The closest sensor is about {km} km away, so the air where you are may be different.",
    "es": "El sensor más cercano está a unos {km} km, así que el aire donde usted está puede ser diferente.",
}
SPEC_ORANGE_FORECAST = {
    "en": "Air alert for {place}: there is a {chance} chance the air reaches orange, Unhealthy for Sensitive Groups, in the next {hours} hours.",
    "es": "Alerta del aire para {place}: hay un {chance} de probabilidad de que la calidad del aire llegue al nivel naranja, Insalubre para grupos sensibles, en las próximas {hours} horas.",
}


# ── Word for word ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("lang", ["en", "es"])
@pytest.mark.parametrize("level", ["orange", "red", "purple"])
def test_protective_steps_match_the_spec_word_for_word(level, lang):
    assert T.STEPS[level][lang] == SPEC_STEPS[level][lang]


@pytest.mark.parametrize("lang", ["en", "es"])
def test_footer_matches_the_spec_word_for_word(lang):
    assert T.FOOTER[lang] == SPEC_FOOTER[lang]


@pytest.mark.parametrize("lang", ["en", "es"])
def test_distance_note_matches_the_spec_word_for_word(lang):
    assert T.DISTANCE_NOTE[lang] == SPEC_DISTANCE_NOTE[lang]


@pytest.mark.parametrize("lang", ["en", "es"])
def test_orange_forecast_template_matches_the_spec_example(lang):
    assert T.FALLBACK[("forecast", "orange")][lang] == SPEC_ORANGE_FORECAST[lang]


def test_only_the_three_levels_have_steps():
    assert set(T.STEPS) == {"orange", "red", "purple"}
    assert all(set(v) == {"en", "es"} for v in T.STEPS.values())


# ── No em dashes ─────────────────────────────────────────────────────────────
def _template_strings():
    for by_lang in T.STEPS.values():
        yield from by_lang.values()
    yield from T.FOOTER.values()
    yield from T.DISTANCE_NOTE.values()
    for by_lang in T.LEVEL_NAMES.values():
        yield from by_lang.values()
    for by_lang in T.FALLBACK.values():
        yield from by_lang.values()
    for by_lang in T.SUBJECTS.values():
        yield from by_lang.values()


def test_no_em_dash_in_any_template_string():
    strings = list(_template_strings())
    assert len(strings) > 30
    assert [s for s in strings if EM_DASH in s] == []
    # en dashes belong only in numeric ranges, and no template has a range
    assert [s for s in strings if EN_DASH in s] == []
    # nor any other dash the message check looks for
    assert [s for s in strings if M.dash_chars(s)] == []


def test_no_em_dash_anywhere_in_the_templates_module():
    source = Path(T.__file__).read_text(encoding="utf-8")
    assert EM_DASH not in source


# ── Fallback templates ───────────────────────────────────────────────────────
FALLBACK_KEYS = sorted(T.FALLBACK)


def test_a_fallback_exists_for_every_case():
    for kind in T.KINDS:
        for level in T.LEVELS:
            t = T.fallback(kind, level)
            assert set(t) == {"en", "es"} and all(t.values())


def test_purple_forecast_uses_the_red_forecast_template():
    assert T.fallback("forecast", "purple") == T.FALLBACK[("forecast", "red")]


def test_fallback_returns_a_copy():
    t = T.fallback("forecast", "orange")
    t["en"] = "changed"
    assert T.FALLBACK[("forecast", "orange")]["en"] == SPEC_ORANGE_FORECAST["en"]


@pytest.mark.parametrize("key", FALLBACK_KEYS, ids=lambda k: f"{k[0]}-{k[1]}")
def test_every_fallback_passes_the_digit_and_placeholder_checks(key):
    kind, _level = key
    for lang in T.LANGS:
        text = T.FALLBACK[key][lang]
        assert not M.has_digits(text), (key, lang)
        assert M.bad_placeholders(text) == [], (key, lang)
        assert "{place}" in text, (key, lang)
        if kind == "forecast":
            assert "{chance}" in text and "{hours}" in text, (key, lang)
        # only placeholders that code has a value for in this kind of message
        assert set(T.placeholders_in(text)) <= set(M.PLACEHOLDERS_BY_KIND[kind]), (key, lang)
        assert M.banned_words(text) == [], (key, lang)
        assert M.markup_chars(text) == [], (key, lang)      # the same no-markup rule as Claude's text


@pytest.mark.parametrize("key", FALLBACK_KEYS, ids=lambda k: f"{k[0]}-{k[1]}")
def test_every_fallback_fills_completely_and_stays_within_the_word_limit(key):
    kind, _level = key
    values = M.values_for(kind, 0.43, datetime(2026, 7, 4, 21, 0))
    labels = {"en": "ZIP 75216", "es": "el código postal 75216"}
    for lang in T.LANGS:
        out = T.fill(T.FALLBACK[key][lang], {**values[lang], "place": labels[lang]}, lang)
        assert "{" not in out and "}" not in out
        assert M.word_count(out) <= M.MAX_WORDS


LABELS = [{"en": "ZIP 75216", "es": "el código postal 75216"}, {"en": "West Dallas", "es": "West Dallas"},
          {"en": "Red Bird", "es": "Red Bird"}]


@pytest.mark.parametrize("label", LABELS, ids=lambda label: label["en"])
@pytest.mark.parametrize("kind,level", [(k, lvl) for k in T.KINDS for lvl in T.LEVELS] + [("improving", "improving")])
def test_every_fallback_passes_every_message_check_at_its_level(monkeypatch, kind, level, label):
    """A model reply worded like the fixed template must pass every check of
    Claude's text, at the template's own level, with placeholders unfilled:
    the level, number-word, dash, article and language rules included. Only
    the reading grade is switched off: the spec scores Claude's sentences, not
    the templates (the long orange forecast template scores above grade 8)."""
    monkeypatch.setattr(M, "fk_grade", lambda text: 0.0)
    template = T.fallback(kind, level if level in T.LEVELS else "orange")
    values = M.values_for(kind, 0.43, datetime(2026, 7, 4, 21, 0))
    vals = {lang: {**values[lang], "place": label[lang]} for lang in T.LANGS}
    raw = json.dumps(template, ensure_ascii=False)
    assert M.check(raw, kind, vals, level) == (True, [], template)


def _fixed_text(lang):
    """Every fixed text in one language: EPA's steps, the footer, the distance
    note, the fallback templates, the subjects and the level names."""
    out = [T.STEPS[level][lang] for level in T.LEVELS] + [T.FOOTER[lang], T.DISTANCE_NOTE[lang]]
    for table in (T.FALLBACK, T.SUBJECTS, T.LEVEL_NAMES):
        out += [by_lang[lang] for by_lang in table.values()]
    return out


@pytest.mark.parametrize("text", _fixed_text("es"), ids=lambda t: t[:30])
def test_the_fixed_spanish_text_passes_the_language_and_number_word_rules(text):
    """These texts are never checked, but a reply worded like them must pass:
    no English words, no tú form ("Está bien", "estos síntomas" and "tiene"
    are usted or plain Spanish), no numbers or times in words, no worsening word."""
    assert M.english_words(text) == [] and M.tu_forms(text) == []
    assert M.number_words(text, "es") == [] and M.worsening_words(text, "es") == []


@pytest.mark.parametrize("text", _fixed_text("en"), ids=lambda t: t[:30])
def test_the_fixed_english_text_passes_the_language_and_number_word_rules(text):
    assert M.spanish_words(text) == []
    assert M.number_words(text, "en") == [] and M.worsening_words(text, "en") == []


@pytest.mark.parametrize("key", [k for k in FALLBACK_KEYS if k[0] != "improving"],
                         ids=lambda k: f"{k[0]}-{k[1]}")
def test_alert_templates_name_their_level_like_level_names(key):
    _kind, level = key
    for lang in T.LANGS:
        assert T.LEVEL_NAMES[level][lang] in T.FALLBACK[key][lang]


# ── Format helpers ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("p,expected", [
    (0.0, "5%"), (0.02, "5%"), (0.08, "10%"), (0.43, "45%"), (0.5, "50%"),
    (0.61, "60%"), (0.97, "95%"), (1.0, "95%"),
])
def test_format_chance_rounds_to_5_percent_steps_between_5_and_95(p, expected):
    assert T.format_chance(p) == expected


@pytest.mark.parametrize("hour,en,es", [
    (0, "12 AM", "12 a. m."), (1, "1 AM", "1 a. m."), (11, "11 AM", "11 a. m."),
    (12, "12 PM", "12 p. m."), (13, "1 PM", "1 p. m."), (16, "4 PM", "4 p. m."), (23, "11 PM", "11 p. m."),
])
def test_format_hour(hour, en, es):
    t = datetime(2026, 7, 4, hour, 0)
    assert T.format_hour(t, "en") == en
    assert T.format_hour(t, "es") == es


@pytest.mark.parametrize("km,expected", [(0.3, "1"), (2.4, "2"), (2.5, "3"), (7.93, "8"), (10.49, "10")])
def test_format_km_whole_kilometres_at_least_1(km, expected):
    assert T.format_km(km) == expected


def test_placeholders_in():
    assert T.placeholders_in("Air alert for {place}: a {chance} chance in {hours} hours.") == ["place", "chance", "hours"]
    assert T.placeholders_in("no placeholders") == []


def test_fill_replaces_every_placeholder():
    out = T.fill("Air alert for {place}: there is a {chance} chance in the next {hours} hours.",
                 {"place": "West Dallas", "chance": "45%", "hours": "3"}, "en")
    assert out == "Air alert for West Dallas: there is a 45% chance in the next 3 hours."


def test_fill_raises_when_a_value_is_missing():
    with pytest.raises(KeyError):
        T.fill("Air update for {place} since {since_time}.", {"place": "West Dallas"}, "en")


def test_fill_spanish_one_oclock_takes_la_and_no_double_period():
    out = T.fill("Se ha mantenido así desde las {since_time}.", {"since_time": "1 p. m."}, "es")
    assert out == "Se ha mantenido así desde la 1 p. m."
    out = T.fill("Se ha mantenido así desde las {since_time}.", {"since_time": "4 p. m."}, "es")
    assert out == "Se ha mantenido así desde las 4 p. m."


def test_fill_capitalises_a_sentence_that_starts_with_the_place():
    values = {"place": "el código postal 75216"}
    assert T.fill("{place} tiene aire limpio.", values, "es") == "El código postal 75216 tiene aire limpio."
    assert T.fill("Hola. {place} sigue igual.", values, "es") == "Hola. El código postal 75216 sigue igual."
    assert T.fill("Aire para {place}.", values, "es") == "Aire para el código postal 75216."


def test_fill_does_not_treat_a_m_p_m_as_a_sentence_end():
    out = T.fill("Desde las {since_time} el aire mejora.", {"since_time": "4 p. m."}, "es")
    assert out == "Desde las 4 p. m. el aire mejora."


# ── compose: order and the distance note rule ────────────────────────────────
LINK = "https://example.org/api/alerts/unsubscribe?token=abc"


@pytest.mark.parametrize("lang", ["en", "es"])
def test_compose_order_core_steps_distance_note_footer(lang):
    out = T.compose("Core sentence.", lang, "forecast", "orange", LINK, distance_km=7.93)
    assert out.split("\n\n") == [
        "Core sentence.",
        T.STEPS["orange"][lang],
        T.DISTANCE_NOTE[lang].format(km="8"),
        T.FOOTER[lang].format(unsubscribe_link=LINK),
    ]
    assert "{unsubscribe_link}" not in out and "{km}" not in out


@pytest.mark.parametrize("level", ["orange", "red", "purple"])
def test_compose_uses_the_steps_for_the_level(level):
    out = T.compose("Core.", "en", "sensor_first", level, LINK)
    assert out.split("\n\n")[1] == T.STEPS[level]["en"]


@pytest.mark.parametrize("km,note", [(None, False), (0.4, False), (1.99, False), (2.0, False),
                                     (2.01, True), (7.93, True)])
def test_distance_note_only_when_the_nearest_sensor_is_more_than_2_km_away(km, note):
    assert C.DISTANCE_NOTE_KM == 2.0
    out = T.compose("Core.", "en", "forecast", "orange", LINK, distance_km=km)
    assert ("The closest sensor is about" in out) is note
    assert len(out.split("\n\n")) == (4 if note else 3)


def test_improving_note_has_no_steps_but_keeps_the_note_and_footer():
    out = T.compose("Core.", "es", "improving", "orange", LINK, distance_km=5.0)
    assert out.split("\n\n") == ["Core.", T.DISTANCE_NOTE["es"].format(km="5"),
                                 T.FOOTER["es"].format(unsubscribe_link=LINK)]


def test_compose_strips_the_core():
    out = T.compose("  Core.  \n", "en", "improving", "orange", LINK)
    assert out.startswith("Core.\n\n")


def test_subjects():
    assert T.subject("forecast", "West Dallas", "en") == "Air alert for West Dallas"
    assert T.subject("sensor_first", "West Dallas", "es") == "Alerta del aire para West Dallas"
    assert T.subject("improving", "el código postal 75216", "es") == "Actualización del aire para el código postal 75216"


@pytest.mark.parametrize("nowcast,level", [
    (None, None), (math.nan, None), (35.4, None), (35.5, "orange"), (55.4, "orange"),
    (55.5, "red"), (125.4, "red"), (125.5, "purple"), (300.0, "purple"),
])
def test_level_for_nowcast(nowcast, level):
    assert T.level_for_nowcast(nowcast) == level
