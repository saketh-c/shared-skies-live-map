"""Tests for the fixed text and helpers in alerts/templates.py (spec Phase 3).

The spec's own words are still the orange forecast template, copied below word for word
(SHARED_SKIES_ALERTS_SPEC.md, Phase 3). EPA's protective steps, the footer and the distance note
were shortened after the build (DIFFERENCES_FROM_SPEC.md); the health advice is written out below
as people read it, so that no edit changes it unnoticed.
"""
import json
import math
import re
from datetime import datetime
from pathlib import Path

import pytest

from alerts import config as C
from alerts import messages as M
from alerts import templates as T

EM_DASH = "\u2014"
EN_DASH = "\u2013"

# ── Copied from the spec, word for word ──────────────────────────────────────
SPEC_ORANGE_FORECAST = {
    "en": "Air alert for {place}: there is a {chance} chance the air reaches orange, Unhealthy for Sensitive Groups, in the next {hours} hours.",
    "es": "Alerta del aire para {place}: hay un {chance} de probabilidad de que la calidad del aire llegue al nivel naranja, Insalubre para grupos sensibles, en las próximas {hours} horas.",
}


# ── The health advice, as people read it ─────────────────────────────────────
ADVICE = {
    ("en", "orange"): ["Sensitive groups: shorter, easier activity outside, more breaks. Coughing? Slow down."],
    ("en", "red"): [
        "Most at risk: avoid long or intense activity outside. Consider another time or going inside.",
        "Everyone else: cut back on long or intense activity outside, take more breaks."],
    ("en", "purple"): [
        "Most at risk: avoid all physical activity outside. Wait for better air or go inside.",
        "Everyone else: avoid long or intense activity outside. Consider another time or going inside."],
    ("en", "hazardous"): [
        "Everyone: avoid all physical activity outside.",
        "Most at risk: stay inside and keep activity low. Run an air cleaner if you have one. No candles or smoking "
        "inside."],
    ("es", "orange"): [
        "Grupos sensibles: actividades más cortas y ligeras afuera, más descansos. Si tosen, bajen el ritmo."],
    ("es", "red"): [
        "Personas con mayor riesgo: eviten las actividades largas o intensas afuera. Consideren hacerlas en otro "
        "momento o adentro.",
        "Los demás: reduzcan las actividades largas o intensas afuera y tomen más descansos."],
    ("es", "purple"): [
        "Personas con mayor riesgo: eviten toda actividad física afuera. Esperen a que mejore el aire o háganla "
        "adentro.",
        "Los demás: eviten las actividades largas o intensas afuera. Consideren hacerlas en otro momento o adentro."],
    ("es", "hazardous"): [
        "Todos: eviten toda actividad física afuera.",
        "Personas con mayor riesgo: quédense adentro y hagan poca actividad. Si tienen purificador de aire, úsenlo. No "
        "prendan velas ni fumen adentro."],
}
CONDITIONS = {
    "en": ["Asthma: follow your action plan, keep quick relief medicine handy.",
           "Heart disease: palpitations, shortness of breath or unusual tiredness? Call your doctor."],
    "es": ["Asma: siga su plan de acción y tenga a la mano su medicina de alivio rápido.",
           "Enfermedad del corazón: ¿palpitaciones, falta de aire o cansancio inusual? Llame a su médico."],
}
# EPA's sensitive groups (its guide of February 2025).
GROUPS = {
    "en": ("children", "teens", "older adults", "pregnant women", "outdoor workers", "minority populations",
           "heart", "lung disease"),
    "es": ("niños", "adolescentes", "adultos mayores", "mujeres embarazadas", "trabajadores al aire libre",
           "poblaciones minoritarias", "corazón", "pulmón"),
}


@pytest.mark.parametrize("lang, level", ADVICE)
def test_the_advice_reads_as_reviewed(lang, level):
    lines = T.ADVICE[lang][level]
    assert [" ".join(filter(None, line[:3])) for line in lines] == ADVICE[(lang, level)]
    # The people at risk are named once per level, by the line that speaks to them.
    explained = [who for who, _, _, explain in lines if explain]
    assert len(explained) == 1 and explained[0] not in ("Everyone:", "Everyone else:", "Todos:", "Los demás:")


@pytest.mark.parametrize("lang", ["en", "es"])
def test_the_lines_for_asthma_heart_disease_and_911_read_as_reviewed(lang):
    assert [" ".join(line) for line in T.CONDITIONS[lang]] == CONDITIONS[lang]
    assert T.CALL_911 == {"en": "Trouble breathing? Call 911.", "es": "¿Dificultad para respirar? Llame al 911."}


def test_the_advice_once_the_air_is_better_reads_as_reviewed():
    def lines(lang, category):
        return [" ".join(filter(None, line)) for line in T.AFTER[lang][category]]
    assert lines("en", "good") == ["Everyone can be active outside."]
    assert lines("en", "moderate") == [
        "Most people can be active outside.",
        "Unusually sensitive? Take it easier and watch for coughing or shortness of breath."]
    assert lines("es", "good") == ["Todos pueden hacer actividades afuera."]
    assert lines("es", "moderate") == [
        "La mayoría puede hacer actividades afuera.",
        "¿Muy sensible al aire contaminado? Baje el ritmo y fíjese si tiene tos o le falta el aire."]


@pytest.mark.parametrize("lang", ["en", "es"])
def test_all_of_epas_sensitive_groups_are_named(lang):
    assert [g for g in GROUPS[lang] if g not in T.GROUPS[lang].lower()] == []


def test_every_level_has_advice_in_both_languages():
    for lang in T.LANGS:
        assert set(T.ADVICE[lang]) == {*T.LEVELS, "hazardous"}
        assert set(T.AFTER[lang]) == {"good", "moderate"}
    assert all(len(T.ADVICE["en"][level]) == len(T.ADVICE["es"][level]) for level in T.ADVICE["en"])


def test_the_note_on_heat_is_for_the_hot_months():
    assert T.HEAT_MONTHS == (5, 6, 7, 8, 9)


# ── Copied from the spec ─────────────────────────────────────────────────────
@pytest.mark.parametrize("lang", ["en", "es"])
def test_orange_forecast_template_matches_the_spec_example(lang):
    assert T.FALLBACK[("forecast", "orange")][lang] == SPEC_ORANGE_FORECAST[lang]


def _advice_strings(lang):
    """Every line of advice, note and small print in one language."""
    out = [part for lines in T.ADVICE[lang].values() for who, what, instead, _ in lines for part in (who, what, instead)]
    out += [part for lines in (T.CONDITIONS[lang], [T.HEAT[lang]], *T.AFTER[lang].values()) for line in lines for part in line]
    out += [table[lang] for table in (T.GROUPS, T.CALL_911, T.NOT_MEDICAL, T.AI_NOTE, T.DISTANCE_NOTE)]
    return [text for text in out if text]


# ── No em dashes ─────────────────────────────────────────────────────────────
def _template_strings():
    for lang in T.LANGS:
        yield from _advice_strings(lang)
    for table in (T.LEVEL_NAMES, T.FALLBACK, T.FIXED, T.SUBJECTS):
        for by_lang in table.values():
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
    """Every fixed text in one language: the advice, the notes, the fallback templates, the fixed
    sentences, the subjects and the level names."""
    out = _advice_strings(lang)
    for table in (T.FALLBACK, T.FIXED, T.SUBJECTS, T.LEVEL_NAMES):
        out += [by_lang[lang] for by_lang in table.values()]
    return [text.replace("{miles}", "") for text in out]          # "miles" is also Spanish for thousands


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


@pytest.mark.parametrize("km,en,es", [
    (0.3, "1 mile", "1 milla"), (2.41, "1 mile", "1 milla"), (2.42, "2 miles", "2 millas"),
    (7.93, "5 miles", "5 millas"), (8.05, "5 miles", "5 millas"), (16.1, "10 miles", "10 millas"),
])
def test_format_miles_whole_miles_at_least_1(km, en, es):
    assert T.format_miles(km, "en") == en and T.format_miles(km, "es") == es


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


# ── The distance note, the fixed sentences and the subjects ──────────────────
@pytest.mark.parametrize("km,note", [(None, False), (0.4, False), (1.99, False), (2.0, False),
                                     (2.01, True), (7.93, True), (float("nan"), False)])
def test_distance_note_only_when_the_nearest_sensor_is_more_than_2_km_away(km, note):
    assert C.DISTANCE_NOTE_KM == 2.0
    assert (T.distance_note(km, "en") is not None) is note


def test_the_distance_note_says_why_it_matters():
    assert T.distance_note(7.93, "en") == "Closest sensor: 5 miles away, so your air may differ."
    assert T.distance_note(7.93, "es") == "Sensor más cercano: a 5 millas, así que su aire puede ser diferente."


@pytest.mark.parametrize("reached, key, en, es", [
    (False, "not_reached", "The air in ZIP 75052 did not reach orange.",
     "El aire en el código postal 75052 no llegó al nivel naranja."),
    (None, "below_orange", "The air in ZIP 75052 is below orange.",
     "El aire en el código postal 75052 está por debajo del nivel naranja."),
])
def test_an_alert_that_ends_without_orange_air_has_its_own_sentence(reached, key, en, es):
    assert T.not_reached(reached) == key
    assert T.fill(T.FIXED[key]["en"], {"place": "ZIP 75052"}, "en") == en
    assert T.fill(T.FIXED[key]["es"], {"place": "el código postal 75052"}, "es") == es


@pytest.mark.parametrize("lang, text, expected", [
    ("en", "A nearby sensor shows the air is orange. Go inside if a nearby sensor shows red.",
     "The closest sensor shows the air is orange. Go inside if the closest sensor shows red."),
    ("es", "Un sensor cercano muestra aire naranja. Según un sensor cercano, el aire empeoró.",
     "El sensor más cercano muestra aire naranja. Según el sensor más cercano, el aire empeoró."),
    ("es", "Los datos de un sensor cercano. De acuerdo a un sensor cercano, mejora.",
     "Los datos del sensor más cercano. De acuerdo al sensor más cercano, mejora."),
    ("en", "Two nearby sensors agree.", "Two nearby sensors agree."),
    ("es", "Dos sensores cercanos coinciden.", "Dos sensores cercanos coinciden."),
])
def test_a_sensor_miles_away_is_the_closest_one_not_a_nearby_one(lang, text, expected):
    assert T.closest_sensor(text, lang) == expected


def test_no_saved_message_or_fixed_text_still_calls_a_far_sensor_nearby():
    """Every sentence the model really wrote in the 200-message test, and every fixed one."""
    texts = [(lang, t[lang]) for table in (T.FALLBACK, T.FIXED) for t in table.values() for lang in T.LANGS]
    for line in (C.EVAL / "message_test_log.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        texts += [(lang, row[lang]) for lang in T.LANGS if row.get(lang)]
    changed = 0
    for lang, text in texts:
        out = T.closest_sensor(text, lang)
        assert not re.search(r"nearby sensor\b|sensor cercano\b", out, re.I), out
        assert not re.search(r"\b(de|a) el sensor\b|\b(the|el) (the|el)\b", out, re.I), out
        changed += out != text
    assert changed > 50


def test_every_fixed_sentence_needs_only_the_place():
    for by_lang in T.FIXED.values():
        assert [T.placeholders_in(by_lang[lang]) for lang in T.LANGS] == [["place"], ["place"]]


@pytest.mark.parametrize("nowcast,level", [
    (None, None), (math.nan, None), (35.4, None), (35.5, "orange"), (55.4, "orange"),
    (55.5, "red"), (125.4, "red"), (125.5, "purple"), (300.0, "purple"),
])
def test_level_for_nowcast(nowcast, level):
    assert T.level_for_nowcast(nowcast) == level
