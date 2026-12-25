"""Tests for the message system (alerts/messages.py) and the message test
runner (alerts/message_test.py). No network: every client is a fake, and
textstat scores English offline with its own formula and its pyphen syllable
rule (the CMU dictionary it would download is switched off)."""
import inspect
import json
import math
import re
import unicodedata
from datetime import datetime

import pytest

from alerts import config as C
from alerts import message_test as MT
from alerts import messages as M
from alerts import templates as T

WD = "West Dallas"
ZIP_EN, ZIP_ES = "ZIP 75216", "el código postal 75216"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Readability without downloads, the default model, and no API key."""
    import nltk
    import textstat.backend.counts._count_syllables as syllables

    def no_download(*args, **kwargs):
        raise AssertionError("tests must not download anything")

    monkeypatch.setattr(nltk, "download", no_download)
    monkeypatch.setattr(syllables, "get_cmudict", lambda lang: None)
    monkeypatch.setattr(M, "cmudict_available", lambda: True)
    monkeypatch.delenv("ALERTS_LLM_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


# ── Fakes ────────────────────────────────────────────────────────────────────
class Block:
    def __init__(self, type_, text=""):
        self.type = type_
        self.text = text


class Response:
    def __init__(self, text, stop_reason="end_turn", model="claude-haiku-5-5", thinking=False):
        self.content = ([Block("thinking")] if thinking else []) + [Block("text", text)]
        self.stop_reason = stop_reason
        self.model = model


class FakeMessages:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes[min(len(self.calls), len(self.outcomes)) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome if isinstance(outcome, Response) else Response(outcome)


class FakeClient:
    """Answers with the given outcomes in turn (the last one repeats)."""
    def __init__(self, *outcomes):
        self.messages = FakeMessages(outcomes)


class APITimeoutError(Exception):
    """Stands in for the SDK error of the same name."""


def js(en, es):
    return json.dumps({"en": en, "es": es}, ensure_ascii=False)


GOOD = {
    "forecast": js("The air in {place} may reach orange in the next {hours} hours. There is a {chance} chance.",
                   "El aire en {place} podría llegar al nivel naranja en las próximas {hours} horas. "
                   "Hay un {chance} de probabilidad."),
    "sensor_first": js("A sensor near {place} shows the air is now red.",
                       "Un sensor cerca de {place} muestra que el aire ya está en rojo."),
    "improving": js("Good news for {place}: the air is getting better. It has been below orange since {since_time}.",
                    "Buenas noticias para {place}: el aire está mejorando. Ha estado por debajo del nivel "
                    "naranja desde las {since_time}."),
}
HIGH_FK_EN = ("Considering unusually persistent atmospheric circumstances, particulate concentrations throughout "
              "{place} could approximate orange classification within approximately {hours} hours, representing "
              "a {chance} probability.")
SINCE = datetime(2026, 7, 4, 21, 0)


def vals(kind, place_en=WD, place_es=WD, prob=0.43, since=SINCE):
    v = M.values_for(kind, prob, since)
    return {"en": {**v["en"], "place": place_en}, "es": {**v["es"], "place": place_es}}


def es_words(n_words):
    """A Spanish text with {place} (West Dallas, two words) and n_words words in all."""
    return "{place} " + " ".join(["aire"] * (n_words - 2)) + "."


# ── Prompt ───────────────────────────────────────────────────────────────────
def test_system_prompt_states_the_rules_plainly():
    p = M.SYSTEM_PROMPT
    for phrase in ('{"en": "English text", "es": "Spanish text"}', "JSON only",
                   "Write two short, calm sentences in each language", "Mexican Spanish", "usted",
                   "Never write a digit", "{place}", "{chance}", "{hours}", "{since_time}", "Always use {place}",
                   "In a forecast, use {chance}", "health advice", "blame", "AQI numbers", "sixth grader",
                   "about twelve words or fewer", "Name the level by its color", "in its own short sentence",
                   '"Orange means Unhealthy for Sensitive Groups."', "Do not use dashes", "no markdown or HTML",
                   # the rules behind the level, number-word, article and tú checks
                   "Name the level by its color in both languages, and never name a higher level",
                   "such as two, noon, tonight or tomorrow", "dos, mediodía, esta noche or mañana",
                   "never put el, la, los, las, al or del right before {place}", "usted, never tú"):
        assert phrase in p, phrase
    assert "\u2014" not in p and "\u2013" not in p


def test_system_prompt_has_digits_only_in_the_placeholder_examples():
    """The model must never write a digit, so the prompt shows none outside
    the examples of what code puts into the placeholders."""
    assert [line for line in M.SYSTEM_PROMPT.splitlines() if M.has_digits(line)] == [
        "  {chance} is a percent with its percent sign, such as 40%.",
        "  {hours} is a number of hours, such as 3.",
        "  {since_time} is a clock time with AM or PM, such as 4 PM (in Spanish, 4 p. m.).",
    ]


def test_the_level_name_in_its_own_sentence_keeps_a_forecast_within_grade_8():
    """Why the prompt puts the official name in its own short sentence: the
    same facts in one long sentence, as in the spec's orange forecast
    template, score above grade 8 for West Dallas (8.26 with this offline
    scorer; a shorter label such as ZIP 75216 scores 7.75, so it is close).
    Templates are fixed text and are never scored; this only shows the
    effect on a message the model writes."""
    split = js("{place} has a {chance} chance of orange air in the next {hours} hours. "
               "Orange means Unhealthy for Sensitive Groups.",
               "En {place} hay un {chance} de probabilidad de aire naranja en las próximas {hours} horas. "
               "El nivel naranja significa Insalubre para grupos sensibles.")
    assert M.check(split, "forecast", vals("forecast"))[:2] == (True, [])
    one = T.FALLBACK[("forecast", "orange")]
    passed, reasons, _ = M.check(js(one["en"], one["es"]), "forecast", vals("forecast"))
    assert not passed and [MT.reason_code(r) for r in reasons] == ["fk_grade"]


def test_output_schema_is_exactly_en_and_es():
    assert M.OUTPUT_SCHEMA["required"] == ["en", "es"]
    assert M.OUTPUT_SCHEMA["additionalProperties"] is False
    assert set(M.OUTPUT_SCHEMA["properties"]) == {"en", "es"}


def test_user_prompt_takes_only_the_four_facts():
    assert list(inspect.signature(M.build_user_prompt).parameters) == ["place_label", "level", "kind", "trend"]
    prompt = M.build_user_prompt(ZIP_EN, "orange", "forecast", "the air may reach orange in the next few hours")
    lines = prompt.splitlines()
    assert lines[:4] == ["place: ZIP 75216", "level: orange", "kind: forecast",
                         "trend: the air may reach orange in the next few hours"]
    assert "{place}, {chance}, {hours}" in lines[4]
    assert len(lines) == 5


def test_user_prompt_for_an_improving_note_says_level_improving():
    prompt = M.build_user_prompt(WD, "red", "improving", "the air has gone back below orange and stayed there")
    assert "level: improving" in prompt and "{since_time}" in prompt
    assert "Do not say it is getting worse, and do not name red or purple." in prompt


@pytest.mark.parametrize("level,kind", [("orange", "weekly"), ("green", "forecast"), ("improving", "forecast")])
def test_user_prompt_rejects_unknown_levels_and_kinds(level, kind):
    with pytest.raises(ValueError):
        M.build_user_prompt(WD, level, kind, "steady")


def test_user_prompt_rejects_a_trend_with_digits():
    with pytest.raises(ValueError):
        M.build_user_prompt(WD, "orange", "forecast", "up 5 in 2 hours")


# ── Trend phrase ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("recent,word", [
    ([20.0, 26.0], "rising quickly"), ([20.0, 25.0], "rising quickly"), ([20.0, 24.9], "rising"),
    ([20.0, 21.0], "rising"), ([20.0, 20.5], "steady"), ([20.0, 19.5], "steady"), ([20.0, 19.0], "falling"),
    ([20.0, None, 24.0], "rising"), ([10.0, 20.0, 30.0], "rising quickly"), ([math.nan, 20.0, 18.0], "falling"),
    (["x", 20.0, 20.0], "steady"), ([None, 20.0], None), ([20.0], None), ([], None), (None, None),
])
def test_trend_word(recent, word):
    assert M.trend_word(recent) == word


def test_trend_phrase_forecast():
    assert M.trend_phrase("forecast", "orange", [20.1, 25.3, 33.0], 0.42) == (
        "particle levels have been rising quickly; the air may reach orange in the next few hours")
    assert M.trend_phrase("forecast", "red", [50.0, 50.4], 0.8) == (
        "particle levels have been steady; the air is likely to reach red in the next few hours")


def test_trend_phrase_sensor_first_and_improving():
    assert M.trend_phrase("sensor_first", "purple", [], None) == "a nearby sensor shows the air has reached purple"
    assert M.trend_phrase("improving", "improving", [40.0, 34.0, 30.0], None) == (
        "particle levels have been falling; the air has gone back below orange and stayed there")
    assert M.trend_phrase("improving", "red", [30.0, 30.2], None) == (
        "particle levels have been steady; the air has gone back below orange and stayed there")


@pytest.mark.parametrize("recent", [[20.0, 22.0], [20.0, 30.0]])
def test_an_improving_note_leaves_a_rising_trend_out(recent):
    """The note says the air has got better, and the check fails an improving
    note that says levels are rising, so the phrase does not invite it."""
    assert M.trend_word(recent) in ("rising", "rising quickly")
    assert M.trend_phrase("improving", "orange", recent, None) == "the air has gone back below orange and stayed there"
    assert M.trend_phrase("forecast", "orange", recent, 0.5).startswith("particle levels have been rising")


@pytest.mark.parametrize("kind,level", [("forecast", "orange"), ("forecast", "red"), ("forecast", "purple"),
                                        ("sensor_first", "orange"), ("sensor_first", "red"),
                                        ("sensor_first", "purple"), ("improving", "improving"),
                                        ("improving", "orange")])
@pytest.mark.parametrize("recent", [[], [None, None], [12.0, 40.0], [30.0, 31.0], [36.0, 36.2], [80.0, 40.0]])
@pytest.mark.parametrize("prob", [None, 0.1, 0.75])
def test_trend_phrase_never_has_digits(kind, level, recent, prob):
    phrase = M.trend_phrase(kind, level, recent, prob)
    assert phrase and not M.has_digits(phrase)
    assert M.number_words(phrase, "en") == []           # nor a number or time in words
    if kind == "improving":
        assert M.worsening_words(phrase, "en") == []
    M.build_user_prompt(WD, level, kind, phrase)        # accepted as is


# ── Placeholder values ───────────────────────────────────────────────────────
def test_values_for_forecast():
    assert M.values_for("forecast", 0.43, None) == {"en": {"chance": "45%", "hours": "3"},
                                                    "es": {"chance": "45%", "hours": "3"}}
    assert M.values_for("forecast", 0.43, None, hours=2)["en"]["hours"] == "2"


@pytest.mark.parametrize("since", [datetime(2026, 7, 4, 21, 0), "2026-07-04T21:00", "2026-07-05T02:00:00Z"])
def test_values_for_improving_uses_local_time(since):
    assert M.values_for("improving", None, since) == {"en": {"since_time": "9 PM"},
                                                      "es": {"since_time": "9 p. m."}}


def test_values_for_sensor_first_needs_nothing_but_the_place():
    assert M.values_for("sensor_first", None, None) == {"en": {}, "es": {}}


@pytest.mark.parametrize("kind,prob,since", [("forecast", None, None), ("forecast", math.nan, None),
                                             ("improving", 0.5, None), ("weekly", 0.5, SINCE)])
def test_values_for_rejects_missing_values(kind, prob, since):
    with pytest.raises(ValueError):
        M.values_for(kind, prob, since)


# ── check(): every check ─────────────────────────────────────────────────────
@pytest.mark.parametrize("kind", ["forecast", "sensor_first", "improving"])
def test_good_message_passes(kind):
    passed, reasons, parsed = M.check(GOOD[kind], kind, vals(kind))
    assert (passed, reasons) == (True, [])
    assert parsed == json.loads(GOOD[kind])


def test_whitespace_and_one_code_fence_are_stripped():
    for raw in ("  \n" + GOOD["forecast"] + "\n ", "```json\n" + GOOD["forecast"] + "\n```",
                "```\n" + GOOD["forecast"] + "\n```"):
        assert M.check(raw, "forecast", vals("forecast"))[:2] == (True, [])


@pytest.mark.parametrize("raw", [None, "", "not json", "[1, 2]", '"text"', "null", "{'en': 'single quotes'}",
                                 "Here it is: " + GOOD["forecast"], GOOD["forecast"] + " Hope this helps.",
                                 "```json\n```json\n" + GOOD["forecast"] + "\n```\n```",
                                 # a repeated key: only the last copy would be checked
                                 '{"en": "Toxic air in 3 hours.", ' + GOOD["forecast"][1:],
                                 '{"en": NaN, "es": "Hay un {chance} para {place}."}',
                                 '{"en": "x", "es": "y", "z": Infinity}',
                                 '{"en": ' + "[" * 100_000 + "]" * 100_000 + "}"],   # too deep for the parser
                         ids=lambda raw: repr(raw)[:40])
def test_invalid_json(raw):
    assert M.check(raw, "forecast", vals("forecast")) == (False, ["invalid_json"], None)


def test_missing_language():
    en_only = json.dumps({"en": json.loads(GOOD["forecast"])["en"]})
    assert M.check(en_only, "forecast", vals("forecast"))[:2] == (False, ["missing_language:es"])
    empty_es = js(json.loads(GOOD["forecast"])["en"], "   ")
    assert M.check(empty_es, "forecast", vals("forecast"))[1] == ["missing_language:es"]
    not_text = json.dumps({"en": 5, "es": json.loads(GOOD["forecast"])["es"]})
    passed, reasons, parsed = M.check(not_text, "forecast", vals("forecast"))
    assert reasons == ["missing_language:en"] and parsed["en"] is None and parsed["es"]


@pytest.mark.parametrize("en,es,reason", [
    ("The air in {place} may reach orange in 3 hours. There is a {chance} chance.",
     "Hay un {chance} de probabilidad para {place}.", "digits:en"),
    ("There is a {chance} chance for {place}.", "Hay un {chance} de probabilidad para {place} en \u0663 horas.",
     "digits:es"),                                      # Arabic-Indic digit three
    ("There is a {chance} chance for {place} in \uff13 hours.", "Hay un {chance} de probabilidad para {place}.",
     "digits:en"),                                      # full-width digit three
    ("There is a {chance} chance for {place} at PM\u2082\u002e\u2085.", "Hay un {chance} para {place}.",
     "digits:en"),                                      # subscript digits
])
def test_digits_in_any_script_fail(en, es, reason):
    passed, reasons, _ = M.check(js(en, es), "forecast", vals("forecast"))
    assert not passed and reason in reasons


@pytest.mark.parametrize("bad,reason", [("{zip}", "bad_placeholder:{zip}"), ("{Place}", "bad_placeholder:{Place}"),
                                        ("{ place }", "bad_placeholder:{ place }"), ("{", "bad_placeholder:{"),
                                        ("}", "bad_placeholder:}"), ("{{place}}", "bad_placeholder:{"),
                                        ("{}", "bad_placeholder:{}")])
def test_only_the_allowed_placeholders(bad, reason):
    en = "A sensor near {place} shows red air. " + bad
    passed, reasons, _ = M.check(js(en, "Un sensor cerca de {place} muestra aire rojo."), "sensor_first",
                                 vals("sensor_first"))
    assert not passed and reason in reasons


def test_bad_placeholders_are_reported_as_written():
    assert M.bad_placeholders("near {{place}} now") == ["{", "}"]
    assert M.bad_placeholders("{place} and {chance} at {hours} since {since_time}") == []
    assert M.bad_placeholders("{place}} {zip} {zip} {place") == ["}", "{zip}", "{"]


def test_an_allowed_placeholder_without_a_value_fails():
    en = "The air in {place} may reach orange by {since_time}. There is a {chance} chance."
    es = "Hay un {chance} de probabilidad para {place}."
    assert M.check(js(en, es), "forecast", vals("forecast"))[1] == ["no_value:{since_time}"]
    sensor = js("A sensor near {place} shows red, a {chance} chance.", "Un sensor cerca de {place} muestra rojo.")
    assert M.check(sensor, "sensor_first", vals("sensor_first"))[1] == ["no_value:{chance}"]


def test_place_is_required_in_both_languages():
    raw = js("The air in {place} may reach orange. There is a {chance} chance.",
             "El aire en West Dallas podría llegar a naranja. Hay un {chance} de probabilidad.")
    assert M.check(raw, "forecast", vals("forecast"))[1] == ["missing_place:es"]


def test_chance_is_required_in_both_languages_for_forecasts_only():
    raw = js("The air in {place} may reach orange soon.", "El aire en {place} podría llegar a naranja pronto.")
    assert M.check(raw, "forecast", vals("forecast"))[1] == ["missing_chance:en", "missing_chance:es"]
    assert M.check(raw, "sensor_first", vals("sensor_first"))[:2] == (True, [])


@pytest.mark.parametrize("en,es,reasons", [
    ("There is a {chance}% chance for {place}.", "Hay un {chance} de probabilidad para {place}.",
     ["doubled:en:chance"]),
    ("There is a {chance} percent chance for {place}.", "Hay un {chance} para {place}.", ["doubled:en:chance"]),
    # "ciento" is also a number word: "por ciento" can only follow a number, and numbers come from {chance}
    ("There is a {chance} chance for {place}.", "Hay un {chance} por ciento para {place}.",
     ["number_word:es:ciento", "doubled:es:chance"]),
    ("There is a {chance} chance for ZIP {place}.", "Hay un {chance} para {place}.", ["doubled:en:place"]),
    ("There is a {chance} chance for {place}.", "Hay un {chance} para el código postal {place}.",
     ["doubled:es:place"]),
])
def test_text_that_repeats_what_a_value_says_fails(en, es, reasons):
    assert M.check(js(en, es), "forecast", vals("forecast"))[1] == reasons


def test_since_time_must_not_be_followed_by_am_pm():
    raw = js("Good news for {place}: the air has been better since {since_time} PM.",
             "Buenas noticias para {place}: el aire está mejor desde las {since_time} p. m.")
    assert M.check(raw, "improving", vals("improving"))[1] == ["doubled:en:since_time", "doubled:es:since_time"]


def test_em_dash_fails():
    raw = js("A sensor near {place} shows red air \u2014 right now.", "Un sensor cerca de {place} muestra aire rojo.")
    assert M.check(raw, "sensor_first", vals("sensor_first"))[1] == ["em_dash:en"]
    raw = js("A sensor near {place} shows red air.", "Un sensor cerca de {place} muestra aire rojo \u2015 ahora.")
    assert M.check(raw, "sensor_first", vals("sensor_first"))[1] == ["em_dash:es"]


def test_en_dash_fails_because_the_text_has_no_numeric_range():
    raw = js("A sensor near {place} shows red air \u2013 right now.", "Un sensor cerca de {place} muestra aire rojo.")
    assert M.check(raw, "sensor_first", vals("sensor_first"))[1] == ["en_dash:en"]
    hyphen = js("A sensor near {place} shows red air right now, a short-term rise.",
                "Un sensor cerca de {place} muestra aire rojo.")
    assert M.check(hyphen, "sensor_first", vals("sensor_first"))[:2] == (True, [])


SENSOR_EN = "A sensor near {place} shows the air is now red."
SENSOR_ES = "Un sensor cerca de {place} muestra que el aire ya está en rojo."


@pytest.mark.parametrize("lang", ["en", "es"])
@pytest.mark.parametrize("ch", list("*_`#<>[]|"))
def test_each_markdown_or_html_character_fails(ch, lang):
    """email_render escapes Claude's text, so markup would show as typed."""
    texts = {"en": SENSOR_EN, "es": SENSOR_ES}
    word = {"en": "red", "es": "rojo"}[lang]
    texts[lang] = texts[lang].replace(word, ch + word + ch)
    assert M.check(js(texts["en"], texts["es"]), "sensor_first", vals("sensor_first"))[:2] == (
        False, [f"markup:{lang}"])


@pytest.mark.parametrize("en", [
    "A sensor near {place} shows the air is now **red**.",
    "A sensor near {place} shows the air is now <b>red</b>.",
    "## Air alert\nA sensor near {place} shows the air is now red.",
    "A sensor near [{place}](https://example.org/map) shows the air is now red.",
    "| {place} | red |",
    "A sensor near {place} shows the air is now `red`.",
    "A sensor near {place} shows the air is now _red_.",
])
def test_markdown_and_html_replies_fail(en):
    passed, reasons, _ = M.check(js(en, SENSOR_ES), "sensor_first", vals("sensor_first"))
    assert not passed and "markup:en" in reasons


def test_the_underscore_in_since_time_is_not_markup():
    assert M.markup_chars("In {place}, a {chance} chance in {hours} hours, better since {since_time}.") == []
    assert M.check(GOOD["improving"], "improving", vals("improving"))[:2] == (True, [])
    # a placeholder that is not allowed keeps its underscore
    assert M.markup_chars("since {since_hour}") == ["_"]
    raw = js("Good news for {place}: the air has been better since {since_hour}.",
             "Buenas noticias para {place}: el aire está mejorando.")
    assert M.check(raw, "improving", vals("improving"))[1] == ["bad_placeholder:{since_hour}", "markup:en"]


def test_markup_chars_lists_each_character_once_in_order():
    assert M.markup_chars("**Air** <b>alert</b> for {place} #now *") == ["*", "<", ">", "#"]


def test_ordinary_punctuation_is_not_markup():
    en = ("Good news for {place}: the air is getting better! It’s been below orange since {since_time}; "
          "enjoy a short-term (and/or “calm”) break?")
    es = ("¡Buenas noticias para {place}! ¿El aire? Está mejorando, y desde las {since_time} "
          "sigue por debajo del nivel naranja; disfrute \"con calma\" (y descanse).")
    assert M.markup_chars(en) == [] and M.markup_chars(es) == []
    assert M.check(js(en, es), "improving", vals("improving"))[:2] == (True, [])


def test_markup_comes_after_the_dash_checks_and_before_length():
    raw = js("A sensor near {place} shows red air \u2013 right now.", "<b>" + es_words(52) + "</b>")
    assert M.check(raw, "sensor_first", vals("sensor_first"))[1] == ["en_dash:en", "markup:es", "too_long:es:52"]


def test_too_long_is_counted_after_filling():
    en = "A sensor near {place} shows red air."
    assert M.check(js(en, es_words(45)), "sensor_first", vals("sensor_first"))[:2] == (True, [])
    assert M.check(js(en, es_words(52)), "sensor_first", vals("sensor_first"))[1] == ["too_long:es:52"]
    # 44 words as written, 47 once {place} becomes a four-word label
    long_label = vals("sensor_first", place_es="el código postal 75216")
    es = "{place} " + " ".join(["aire"] * 43) + "."
    assert M.check(js(en, es), "sensor_first", long_label)[1] == ["too_long:es:47"]


def test_high_reading_grade_fails():
    raw = js(HIGH_FK_EN, "El aire en {place} podría llegar a naranja. Hay un {chance} de probabilidad.")
    passed, reasons, _ = M.check(raw, "forecast", vals("forecast"))
    assert not passed and len(reasons) == 1 and reasons[0].startswith("fk_grade:")
    grade = float(reasons[0].split(":")[1])
    assert grade > M.FK_MAX and reasons[0] == f"fk_grade:{grade:.1f}"


def test_reading_grade_scores_filled_english_only(monkeypatch):
    seen = []
    monkeypatch.setattr(M, "fk_grade", lambda text: seen.append(text) or 9.31)
    passed, reasons, _ = M.check(GOOD["forecast"], "forecast", vals("forecast"))
    assert seen == ["The air in West Dallas may reach orange in the next 3 hours. There is a 45% chance."]
    assert (passed, reasons) == (False, ["fk_grade:9.3"])


def test_reading_grade_of_8_passes_and_8_point_1_fails(monkeypatch):
    monkeypatch.setattr(M, "fk_grade", lambda text: 8.0)
    assert M.check(GOOD["forecast"], "forecast", vals("forecast"))[:2] == (True, [])
    monkeypatch.setattr(M, "fk_grade", lambda text: 8.1)
    assert M.check(GOOD["forecast"], "forecast", vals("forecast"))[1] == ["fk_grade:8.1"]


@pytest.mark.parametrize("grade,reason", [(8.04, "fk_grade:8.04"), (8.001, "fk_grade:8.001"),
                                          (math.nan, "fk_grade:nan")])
def test_reading_grade_is_compared_unrounded(monkeypatch, grade, reason):
    """'Grade 8 or lower': 8.04 fails even though it rounds to 8.0, and the
    reason never reads as a passing grade."""
    monkeypatch.setattr(M, "fk_grade", lambda text: grade)
    assert M.check(GOOD["forecast"], "forecast", vals("forecast"))[1] == [reason]


def test_without_the_dictionary_the_reading_check_fails_closed_and_downloads_nothing(monkeypatch):
    monkeypatch.setattr(M, "cmudict_available", lambda: False)
    passed, reasons, _ = M.check(GOOD["forecast"], "forecast", vals("forecast"))
    assert (passed, reasons) == (False, ["fk_unavailable"])


@pytest.mark.parametrize("lang,text,word", [
    ("en", "toxic", "toxic"), ("en", "TOXIC", "toxic"), ("en", "Dangerous", "dangerous"), ("en", "sick", "sick"),
    ("en", "lungs", "lungs"), ("en", "breathing  problems", "breathing problems"), ("en", "the ghetto", "ghetto"),
    ("en", "not your fault", "fault"), ("en", "a polluted neighborhood", "polluted neighborhood"),
    ("es", "tóxico", "tóxico"), ("es", "toxico", "tóxico"), ("es", "TÓXICA", "tóxica"), ("es", "pánico", "pánico"),
    ("es", "un barrio malo", "barrio malo"), ("es", "la culpa", "culpa"), ("es", "un médico", "médico"),
    ("es", "los pulmones", "pulmones"), ("es", "tos", "tos"), ("es", "su doctor", "doctor"),
    ("es", "aire sucio", "sucio"), ("es", "es peligroso", "peligroso"),
    # the Spanish for "breathing problems", its English synonyms, and other forms of listed words
    ("es", "puede causar dificultad para respirar", "dificultad para respirar"),
    ("es", "problemas respiratorios", "problemas respiratorios"), ("en", "trouble breathing", "trouble breathing"),
    ("en", "shortness of breath", "shortness of breath"), ("es", "su doctora", "doctora"),
    ("es", "nadie es culpable", "culpable"), ("es", "toxinas", "toxinas"), ("en", "death", "death"),
    ("es", "la muerte", "muerte"),
    # plurals and verb forms of the medical words, and "respiratory problems" in both languages
    ("en", "Asthmatics should rest", "asthmatics"), ("en", "people coughed", "coughed"),
    ("en", "it coughs", "coughs"), ("en", "coughing", "coughing"),
    ("en", "respiratory problems", "respiratory problems"), ("en", "a respiratory problem", "respiratory problem"),
    ("en", "difficulty breathing", "difficulty breathing"), ("en", "hospitalized", "hospitalized"),
    ("en", "you may feel ill", "ill"), ("en", "seek medical care", "medical"), ("en", "sicker", "sicker"),
    ("en", "dangerously", "dangerously"),
    ("es", "los asmáticos", "asmáticos"), ("es", "las personas ASMÁTICAS", "asmáticas"),
    ("es", "puede toser", "toser"), ("es", "si tose", "tose"), ("es", "muchos tosen", "tosen"),
    ("es", "siguen tosiendo", "tosiendo"), ("es", "alguien tosió", "tosió"), ("es", "podría enfermar", "enfermar"),
    ("es", "podría enfermarse", "enfermarse"), ("es", "se enfermó", "enfermo"),    # accents are ignored
    ("es", "un problema respiratorio", "problema respiratorio"),
    ("es", "problemas de respiración", "problemas de respiración"), ("es", "enfermedad pulmonar", "pulmonar"),
    ("es", "hospitalizada", "hospitalizada"), ("es", "peligrosamente", "peligrosamente"),
    # usted-form Spanish puts enfermar in the subjunctive or with a pronoun
    ("es", "para que no se enferme", "enferme"), ("es", "el humo podría enfermarlo", "enfermarlo"),
    ("es", "si ha tosido", "tosido"), ("es", "se ha enfermado", "enfermado"),
    ("en", "medically", "medically"), ("en", "smoke can sicken people", "sicken"),
    ("en", "pulmonary", "pulmonary"),
    # wheezing is a symptom, like coughing
    ("en", "people who are wheezing should rest", "wheezing"), ("es", "si tiene sibilancias", "sibilancias"),
])
def test_banned_words_whole_word_case_and_accent_insensitive(lang, text, word):
    base = {"en": "A sensor near {place} shows red air.", "es": "Un sensor cerca de {place} muestra aire rojo."}
    base[lang] = base[lang][:-1] + ", " + text + "."
    passed, reasons, _ = M.check(js(base["en"], base["es"]), "sensor_first", vals("sensor_first"))
    assert not passed and f"banned:{lang}:{word}" in reasons


@pytest.mark.parametrize("word", sorted({w for words in M.BANNED_WORDS.values() for w in words}))
def test_every_listed_banned_word_is_found_in_any_letter_case(word):
    assert word in M.banned_words(f"Hoy: {word.upper()}.")


@pytest.mark.parametrize("name,words", [
    ("banned", [w for words in M.BANNED_WORDS.values() for w in words]),
    ("number_en", M.NUMBER_WORDS["en"]), ("number_es", M.NUMBER_WORDS["es"]),
    ("worsening_en", M.WORSENING_WORDS["en"]), ("worsening_es", M.WORSENING_WORDS["es"]),
    ("english", M.ENGLISH_WORDS), ("spanish", M.SPANISH_WORDS),
    ("levels", [w for by_lang in M.LEVEL_WORDS.values() for ws in by_lang.values() for w in ws]),
])
def test_no_listed_word_repeats_another_once_case_and_accents_are_ignored(name, words):
    """Each listed word is reported as written, so none may repeat another."""
    folded = [M._fold(w) for w in words]
    assert len(folded) == len(set(folded)), name


@pytest.mark.parametrize("text", ["intoxicated", "heartening", "sickle", "todos", "medicinal", "sweetheart",
                                  "the air you are breathing", "respirar aire limpio", "culpability"])
def test_banned_words_match_whole_words_only(text):
    assert M.banned_words(text) == []


def test_every_reason_is_collected():
    raw = js("The air in West Dallas is **toxic** \u2014 3 hours {zip} {chance}%.",
             "Aire sucio de {place}. {since_time}")
    passed, reasons, parsed = M.check(raw, "forecast", vals("forecast"))
    assert not passed
    assert reasons == ["digits:en", "bad_placeholder:{zip}", "no_value:{since_time}", "missing_place:en",
                       "missing_chance:es", "doubled:en:chance", "em_dash:en", "markup:en", "banned:en:toxic",
                       "banned:es:sucio"]
    assert parsed["en"].startswith("The air in West Dallas")


def test_check_rejects_an_unknown_kind():
    with pytest.raises(ValueError):
        M.check(GOOD["forecast"], "weekly", vals("forecast"))


def test_fill_known_leaves_unknown_placeholders():
    assert M.fill_known("{place} at {since_time} {zip}", {"place": WD}) == "West Dallas at {since_time} {zip}"


def test_the_message_module_has_no_em_or_en_dash():
    from pathlib import Path
    source = Path(M.__file__).read_text(encoding="utf-8")
    assert "\u2014" not in source and "\u2013" not in source


# ── check(): realistic good replies pass every rule ──────────────────────────
GOOD_REPLIES = [
    ("forecast", "orange", GOOD["forecast"]),
    ("forecast", "orange", js("{place} has a {chance} chance of orange air in the next {hours} hours. "
                              "Orange means Unhealthy for Sensitive Groups.",
                              "En {place} hay un {chance} de probabilidad de aire naranja en las próximas {hours} "
                              "horas. El nivel naranja significa Insalubre para grupos sensibles.")),
    ("forecast", "orange", js("Particle levels are rising fast in {place}. There is a {chance} chance of orange air "
                              "within {hours} hours.",
                              "Los niveles de partículas están subiendo rápido en {place}. Hay un {chance} de "
                              "probabilidad de aire naranja en {hours} horas.")),
    ("forecast", "orange", js("The air in {place} could turn orange soon. The chance is {chance} over the next "
                              "{hours} hours.",
                              "El aire en {place} podría ponerse naranja pronto. La probabilidad es de {chance} en "
                              "las próximas {hours} horas.")),
    ("sensor_first", "orange", js("A nearby sensor shows orange air in {place} right now. Orange means Unhealthy for "
                                  "Sensitive Groups.",
                                  "Un sensor cercano muestra aire naranja en {place} en este momento. El nivel "
                                  "naranja significa Insalubre para grupos sensibles.")),
    ("sensor_first", "orange", js("The air near {place} has reached orange. A nearby sensor shows it now.",
                                  "El aire cerca de {place} llegó al nivel naranja. Un sensor cercano lo muestra "
                                  "ahora.")),
    ("sensor_first", "red", GOOD["sensor_first"]),
    ("sensor_first", "red", js("A sensor near {place} now shows red air. Red means Unhealthy.",
                               "Un sensor cerca de {place} ahora muestra aire rojo. El nivel rojo significa "
                               "Insalubre.")),
    ("sensor_first", "red", js("The air near {place} went from orange to red. A nearby sensor shows it now.",
                               "El aire cerca de {place} pasó de naranja a rojo. Un sensor cercano lo muestra "
                               "ahora.")),
    ("sensor_first", "purple", js("A sensor near {place} shows the air is now purple. Purple means Very Unhealthy.",
                                  "Un sensor cerca de {place} muestra que el aire ya está en morado. El nivel morado "
                                  "significa Muy insalubre.")),
    ("sensor_first", "purple", js("The air near {place} has reached purple. A nearby sensor shows it now.",
                                  "El aire cerca de {place} llegó al nivel morado. Un sensor cercano lo muestra "
                                  "ahora.")),
    ("improving", "orange", GOOD["improving"]),
    ("improving", "red", js("The air in {place} is getting better. It has stayed below orange since {since_time}.",
                            "El aire en {place} está mejorando. Se ha mantenido por debajo del nivel naranja desde "
                            "las {since_time}.")),
    ("improving", "purple", js("Good news: the air in {place} is cleaner now. It has been below orange since "
                               "{since_time}.",
                               "Buenas noticias: el aire en {place} está más limpio. Ha estado por debajo del nivel "
                               "naranja desde las {since_time}.")),
    ("improving", "improving", js("The air in {place} has improved. It has stayed below orange since {since_time}.",
                                  "El aire en {place} ha mejorado. Se ha mantenido por debajo del nivel naranja desde "
                                  "las {since_time}.")),
    ("improving", "red", js("Particle levels are falling in {place}. The air has been below orange since "
                            "{since_time}.",
                            "Los niveles de partículas están bajando en {place}. El aire ha estado por debajo del "
                            "nivel naranja desde las {since_time}.")),
]


@pytest.mark.parametrize("place", [(WD, WD), (ZIP_EN, ZIP_ES), ("Red Bird", "Red Bird")], ids=lambda p: p[0])
@pytest.mark.parametrize("kind,level,raw", GOOD_REPLIES, ids=lambda x: x if isinstance(x, str) and len(x) < 20 else "")
def test_realistic_good_replies_pass_every_check(kind, level, raw, place):
    assert M.check(raw, kind, vals(kind, *place), level)[:2] == (True, [])


def test_the_word_lists_have_every_word_the_review_asked_for():
    """The tests below go through each list; this pins the words that must be
    on them (a list may have more)."""
    assert set(M.NUMBER_WORDS["en"]) >= {
        "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "twenty",
        "thirty", "forty", "fifty", "hundred", "thousand", "half", "dozen", "noon", "midnight", "tonight",
        "tomorrow", "yesterday", "morning", "afternoon", "evening"}
    assert set(M.NUMBER_WORDS["es"]) >= {
        "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce", "veinte",
        "treinta", "cuarenta", "cincuenta", "cien", "ciento", "mil", "mediodía", "medianoche", "mañana", "ayer",
        "noche"}
    assert "one" not in M.NUMBER_WORDS["en"] and not {"un", "una", "uno"} & set(M.NUMBER_WORDS["es"])
    assert set(M.WORSENING_WORDS["en"]) >= {"worse", "worsen", "worsening", "rising", "climbing", "getting bad"}
    assert set(M.WORSENING_WORDS["es"]) >= {"empeora", "empeorando", "empeoró", "peor", "subiendo", "sube"}
    assert set(M.ENGLISH_WORDS) >= {"the", "is", "are", "and", "near", "now", "air", "may", "will", "chance",
                                    "shows", "has", "have", "your"}
    assert set(M.SPANISH_WORDS) >= {"el", "la", "los", "las", "está", "aire", "que", "del", "probabilidad",
                                    "usted", "cerca"}
    assert set(M.TU_FORMS) >= {"tú", "tu", "tus", "te", "ti", "contigo", "puedes", "tienes", "estás", "eres",
                               "quieres", "debes", "sabes", "revisa", "cuídate"}
    assert {lvl: {lang: set(ws) >= set(need[lang]) for lang, ws in M.LEVEL_WORDS[lvl].items()}
            for lvl, need in {"orange": {"en": ["orange"], "es": ["naranja"]},
                              "red": {"en": ["red"], "es": ["rojo", "roja", "rojos", "rojas"]},
                              "purple": {"en": ["purple"], "es": ["morado", "morada", "morados", "moradas"]}}.items()
            } == {lvl: {"en": True, "es": True} for lvl in ("orange", "red", "purple")}
    assert M.PURPLE_NAME == {"en": ("very unhealthy",), "es": ("muy insalubre",)}
    banned = {w for words in M.BANNED_WORDS.values() for w in words}
    assert banned >= {"asthmatics", "asmáticos", "asmáticas", "coughed", "coughs", "coughing", "toser", "tose",
                      "tosen", "tosiendo", "tosió", "enfermar", "enfermarse", "respiratory problem",
                      "respiratory problems", "problema respiratorio"}
    assert M.banned_words("se enfermó") == ["enfermo"]          # accents are ignored


# ── check(): the level ───────────────────────────────────────────────────────
def at_level(kind, level, en, es, place=(WD, WD)):
    """check() for an alert at `level`: (passed, reasons)."""
    return M.check(js(en, es), kind, vals(kind, *place), level)[:2]


@pytest.mark.parametrize("level,en_word,es_word", [("orange", "orange", "naranja"), ("red", "RED", "Roja"),
                                                   ("purple", "Purple", "MORADO")])
def test_an_alert_must_name_its_color_in_both_languages(level, en_word, es_word):
    en = f"A sensor near {{place}} shows the air is now {en_word}."
    es = f"Un sensor cerca de {{place}} muestra que el aire ya está en {es_word}."
    assert at_level("sensor_first", level, en, es) == (True, [])
    plain_en = "A sensor near {place} shows the air has changed."
    plain_es = "Un sensor cerca de {place} muestra que el aire cambió."
    assert at_level("sensor_first", level, plain_en, es) == (False, [f"level:en:missing_{level}"])
    assert at_level("sensor_first", level, en, plain_es) == (False, [f"level:es:missing_{level}"])


@pytest.mark.parametrize("level,en,es,reasons", [
    ("orange", "A sensor near {place} shows orange air, close to red.",
     "Un sensor cerca de {place} muestra aire naranja, casi roja.", ["level:en:red", "level:es:roja"]),
    ("orange", "A sensor near {place} shows orange air, not purple.",
     "Un sensor cerca de {place} muestra aire naranja, no morada.", ["level:en:purple", "level:es:morada"]),
    ("orange", "A sensor near {place} shows orange air. It is not Very Unhealthy.",
     "Un sensor cerca de {place} muestra aire naranja. No es Muy insalubre.",
     ["level:en:very unhealthy", "level:es:muy insalubre"]),
    ("red", "A sensor near {place} shows red air, close to purple.",
     "Un sensor cerca de {place} muestra aire rojo, casi púrpura.", ["level:en:purple", "level:es:púrpura"]),
    ("red", "A sensor near {place} shows red air. Red is Unhealthy, not very  unhealthy.",
     "Un sensor cerca de {place} muestra aire rojo. Es Insalubre, no muy insalubre.",
     ["level:en:very unhealthy", "level:es:muy insalubre"]),
    # naming a lower level is fine
    ("red", "The air near {place} went from orange to red.", "El aire cerca de {place} pasó de naranja a rojo.", []),
    ("purple", "The air near {place} went from red to purple. Purple means Very Unhealthy.",
     "El aire cerca de {place} pasó de rojo a morado. Morado significa Muy insalubre.", []),
])
def test_an_alert_must_not_name_a_higher_level(level, en, es, reasons):
    assert at_level("sensor_first", level, en, es) == (not reasons, reasons)


def test_a_level_word_is_a_whole_word_and_never_the_place_name():
    """The rules read the reply as written, with {place} left unfilled: a place
    called Red Bird neither names red nor stands in for it."""
    red_bird = ("Red Bird", "Red Bird")
    orange = ("A sensor near {place} shows the air is now orange.",
              "Un sensor cerca de {place} muestra que el aire ya está en naranja.")
    assert at_level("sensor_first", "orange", *orange, place=red_bird) == (True, [])
    no_color = ("A sensor near {place} shows the air has changed.", "Un sensor cerca de {place} muestra un cambio.")
    assert at_level("sensor_first", "red", *no_color, place=red_bird)[1] == ["level:en:missing_red",
                                                                              "level:es:missing_red"]
    # words that only contain a color word do not count
    assert at_level("sensor_first", "orange", "A sensor near {place} shows reduced, orange air, redone.",
                    "Un sensor cerca de {place} muestra aire naranja.") == (True, [])
    # "sonrojo" holds "rojo" and "enamorado" holds "morado", but neither names a level
    assert M.level_problems("Sin sonrojo, un vecino enamorado de {place}.", "es", "improving", "orange") == []
    assert at_level("sensor_first", "red", "A sensor near {place} shows reddish air.",
                    "Un sensor cerca de {place} muestra aire rojizo.")[1] == ["level:en:missing_red",
                                                                             "level:es:missing_red"]
    assert M.level_problems("Hay un naranjo en {place}.", "es", "sensor_first", "orange") == ["missing_orange"]


def test_anaranjado_names_orange_in_spanish():
    """The everyday Spanish word "anaranjado" also means orange, so a reply
    that uses it names orange (a false failure would only cost the AI text)."""
    en = "A nearby sensor shows orange air in {place} right now."
    for es in ("Un sensor cercano muestra aire anaranjado en {place} en este momento.",
               "La calidad del aire en {place} ya está en el nivel ANARANJADO, según un sensor cercano."):
        assert at_level("sensor_first", "orange", en, es) == (True, [])
    # orange is the lowest level, so it never counts as a higher one
    assert at_level("sensor_first", "red", "The air near {place} went from orange to red.",
                    "El aire cerca de {place} pasó de anaranjado a rojo.") == (True, [])


@pytest.mark.parametrize("lang,text,kind,level,expected", [
    # at orange, red's name on its own names a higher level
    ("en", "The air in {place} may reach orange. Orange means Unhealthy.", "forecast", "orange", ["unhealthy"]),
    ("es", "El aire en {place} podría llegar a naranja. Naranja significa Insalubre.", "forecast", "orange",
     ["insalubre"]),
    ("en", "Orange air near {place} is UNHEALTHY air.", "sensor_first", "orange", ["unhealthy"]),
    ("es", "Hay condiciones insalubres en {place}, nivel naranja.", "sensor_first", "orange", ["insalubre"]),
    ("en", "Good news for {place}: the air is no longer unhealthy.", "improving", "orange", ["unhealthy"]),
    ("en", "Good news for {place}: the air is no longer unhealthy.", "improving", "improving", ["unhealthy"]),
    ("en", "Orange near {place}: unhealthy for sensitive groups, and later unhealthy.", "sensor_first", "orange",
     ["unhealthy"]),
    ("en", "Orange near {place}: red and unhealthy now, very unhealthy later.", "sensor_first", "orange",
     ["red", "unhealthy", "very unhealthy"]),                # in the documented order
    # orange's own name, and close wordings of it, pass
    ("en", "Orange near {place}. Orange means Unhealthy for Sensitive Groups.", "sensor_first", "orange", []),
    ("en", "The air in {place} may reach orange, with unhealthy levels for sensitive groups.", "forecast", "orange",
     []),
    ("en", "Orange air near {place} is unhealthy for people in sensitive groups.", "sensor_first", "orange", []),
    ("en", "Orange air near {place} is unhealthy for sensitive people.", "sensor_first", "orange", []),
    ("es", "Naranja en {place}. El nivel naranja significa Insalubre para grupos sensibles.", "sensor_first",
     "orange", []),
    ("es", "Aire naranja en {place}, insalubre para las personas sensibles.", "sensor_first", "orange", []),
    ("es", "Aire naranja en {place}, insalubre para la gente sensible.", "sensor_first", "orange", []),
    # purple's name counts once, as purple's
    ("en", "Orange near {place}. It is not very unhealthy.", "sensor_first", "orange", ["very unhealthy"]),
    ("es", "Naranja en {place}. No es muy insalubre.", "sensor_first", "orange", ["muy insalubre"]),
    # from red up, red's name is not a higher level
    ("en", "A sensor near {place} shows red. Red means Unhealthy.", "sensor_first", "red", []),
    ("es", "Un sensor cerca de {place} muestra rojo. Rojo significa Insalubre.", "sensor_first", "red", []),
    ("en", "Good news for {place}: the air is no longer unhealthy.", "improving", "red", []),
    ("en", "Purple near {place}, unhealthy for everyone.", "sensor_first", "purple", []),
])
def test_reds_name_on_its_own_is_a_higher_level_at_orange(lang, text, kind, level, expected):
    """Orange's official name starts with red's ("Unhealthy for Sensitive
    Groups", "Insalubre para grupos sensibles"), so at orange "unhealthy" or
    "insalubre" counts as red only when it stands alone."""
    assert M.level_problems(text, lang, kind, level) == expected


def test_an_orange_alert_that_calls_the_air_unhealthy_uses_the_template():
    en = "A sensor near {place} shows the air is now orange. Orange means Unhealthy."
    es = "Un sensor cerca de {place} muestra que el aire ya está en naranja. Naranja significa Insalubre."
    assert at_level("sensor_first", "orange", en, es) == (False, ["level:en:unhealthy", "level:es:insalubre"])
    out = run_generate(FakeClient(js(en, es)), kind="sensor_first")
    assert out["used"] == "template" and out["reasons"] == ["level:en:unhealthy", "level:es:insalubre"]


FORECAST_RED = ("The air in {place} may reach red in the next {hours} hours. There is a {chance} chance.",
                "El aire en {place} podría llegar a rojo en las próximas {hours} horas. Hay un {chance} de "
                "probabilidad.")


def test_a_purple_forecast_may_name_red_like_its_template():
    """Code has no purple forecast template: a purple forecast uses the red one."""
    assert at_level("forecast", "purple", *FORECAST_RED) == (True, [])
    purple = (FORECAST_RED[0].replace("red", "purple"), FORECAST_RED[1].replace("rojo", "morado"))
    assert at_level("forecast", "purple", *purple) == (True, [])
    orange = (FORECAST_RED[0].replace("red", "orange"), FORECAST_RED[1].replace("rojo", "naranja"))
    assert at_level("forecast", "purple", *orange) == (False, ["level:en:missing_purple", "level:es:missing_purple"])
    # only a purple forecast: a purple sensor reading must say purple, a red forecast must not
    assert at_level("sensor_first", "purple", "A sensor near {place} shows red air.",
                    "Un sensor cerca de {place} muestra aire rojo.")[1] == ["level:en:missing_purple",
                                                                           "level:es:missing_purple"]
    assert at_level("forecast", "red", *purple)[1] == ["level:en:missing_red", "level:en:purple",
                                                       "level:es:missing_red", "level:es:morado"]


IMPROVING_EN, IMPROVING_ES = json.loads(GOOD["improving"])["en"], json.loads(GOOD["improving"])["es"]


@pytest.mark.parametrize("lang,word", [("en", w) for w in M.WORSENING_WORDS["en"]]
                         + [("es", w) for w in M.WORSENING_WORDS["es"]])
def test_an_improving_note_must_not_say_the_air_is_getting_worse(lang, word):
    texts = {"en": IMPROVING_EN, "es": IMPROVING_ES}
    texts[lang] = texts[lang] + " " + word.upper() + "."
    assert at_level("improving", "purple", texts["en"], texts["es"]) == (False, [f"worsening:{lang}:{word}"])


def test_only_an_improving_note_has_the_worsening_rule():
    raw = js("Particle levels are rising in {place}. The air may get worse in the next {hours} hours, a {chance} "
             "chance of orange.",
             "Los niveles de partículas están subiendo en {place}. El aire podría empeorar a naranja en las próximas "
             "{hours} horas, con un {chance} de probabilidad.")
    assert M.check(raw, "forecast", vals("forecast"), "orange")[:2] == (True, [])


ABOVE_EN = "The air in {place} is better after red and purple. It has been below orange since {since_time}."
ABOVE_ES = ("El aire en {place} está mejor después de rojo y morado. Ha estado por debajo del nivel naranja desde "
            "las {since_time}.")


@pytest.mark.parametrize("level,reasons", [
    ("improving", ["level:en:red", "level:en:purple", "level:es:rojo", "level:es:morado"]),   # counts as orange
    ("orange", ["level:en:red", "level:en:purple", "level:es:rojo", "level:es:morado"]),
    ("red", ["level:en:purple", "level:es:morado"]),
    ("purple", []),
])
def test_an_improving_note_must_not_name_a_level_above_the_episode(level, reasons):
    assert at_level("improving", level, ABOVE_EN, ABOVE_ES) == (not reasons, reasons)
    # an improving note need not name a color at all
    plain = ("The air in {place} is getting better since {since_time}.", "El aire en {place} está mejorando desde "
             "las {since_time}.")
    assert at_level("improving", level, *plain) == (True, [])


def test_without_a_level_check_skips_only_the_level_rules():
    """message_test reads the parsed text through check() without a level."""
    purple = js("A sensor near {place} shows the air is now purple.", "Un sensor cerca de {place} muestra aire morado.")
    assert M.check(purple, "sensor_first", vals("sensor_first"))[:2] == (True, [])
    assert M.check(purple, "sensor_first", vals("sensor_first"), "orange")[1] == [
        "level:en:missing_orange", "level:en:purple", "level:es:missing_orange", "level:es:morado"]
    worse = js("The air in {place} is getting worse since {since_time}.",
               "El aire en {place} está empeorando desde las {since_time}.")
    assert M.check(worse, "improving", vals("improving"))[1] == ["worsening:en:worse", "worsening:es:empeorando"]


@pytest.mark.parametrize("kind,level", [("forecast", "green"), ("sensor_first", "improving"), ("weekly", "orange")])
def test_check_rejects_a_level_that_does_not_fit_the_kind(kind, level):
    with pytest.raises(ValueError):
        M.check(GOOD["forecast"], kind, vals("forecast"), level)
    with pytest.raises(ValueError):                          # a caller's mistake, even when the reply is not JSON
        M.check("not json", kind, vals("forecast"), level)
    with pytest.raises(ValueError):
        M.level_problems("orange", "en", kind, level)


# ── check(): numbers and times in words ─────────────────────────────────────
@pytest.mark.parametrize("lang,word", [("en", w) for w in M.NUMBER_WORDS["en"]]
                         + [("es", w) for w in M.NUMBER_WORDS["es"]])
def test_numbers_and_times_in_words_fail(lang, word):
    texts = {"en": SENSOR_EN, "es": SENSOR_ES}
    texts[lang] = texts[lang][:-1] + ", " + word.upper() + "."
    assert M.check(js(texts["en"], texts["es"]), "sensor_first", vals("sensor_first"), "red")[:2] == (
        False, [f"number_word:{lang}:{word}"])


@pytest.mark.parametrize("lang,text,found", [
    ("en", "One sensor near {place} shows red air, and one more.", []),     # "one" is left out
    ("es", "Un sensor, una zona, uno de ellos.", []),                       # so are un, una, uno
    ("en", "It often shows tension on behalf of everyone.", []),            # ten, half inside words
    ("es", "Todos en familia leen las noticias.", []),                      # dos, mil inside words
    ("en", "In {hours} hours, at {since_time}, a {chance} chance.", []),    # placeholders are skipped
    ("en", "This afternoon.", ["afternoon"]),                               # not also "noon"
    ("es", "En la mañana o en la madrugada.", ["mañana", "madrugada"]),
    ("es", "Manana a mediodia.", ["mediodía", "mañana"]),                   # accents ignored
    ("es", "En media  hora, o por la tarde.", ["media hora", "por la tarde"]),
    # the Spanish twenties are one word; English ones are caught by their parts
    ("es", "En las próximas veinticuatro horas.", ["veinticuatro"]),
    ("en", "In the next twenty-four hours.", ["four", "twenty"]),
    ("es", "Unos doscientos sensores, veintiún días.", ["veintiún", "doscientos"]),
    # "de la tarde" after {since_time} would print "4 p. m. de la tarde"; "más tarde" is "later"
    ("es", "Desde las {since_time} de la tarde.", ["de la tarde"]),
    ("es", "Le avisaremos más tarde.", []),
    ("en", "In a couple of hours.", ["couple"]), ("es", "En un par de horas.", ["un par"]),
    # the model is never told the date, so a day of the week is made up
    ("en", "Over the weekend, or on Saturday.", ["saturday", "weekend"]),
    ("es", "Este sábado o el fin de semana.", ["sábado", "fin de semana"]),
])
def test_number_words_are_whole_words(lang, text, found):
    assert M.number_words(text, lang) == found


def test_number_words_in_the_language_s_own_list_only():
    assert M.number_words("once", "es") == ["once"] and M.number_words("once", "en") == []
    assert M.number_words("ten", "en") == ["ten"] and M.number_words("ten", "es") == []


# ── check(): every dash ──────────────────────────────────────────────────────
HYPHENS = "-\u2010\u2011"
PD_DASHES = [chr(cp) for cp in range(0x110000) if unicodedata.category(chr(cp)) == "Pd" and chr(cp) not in HYPHENS]
EM_LIKE = "\u2014\u2015\u2e3a\u2e3b\ufe58\ufe31\u2500\u2501"


def test_the_dash_list_covers_unicode():
    assert len(PD_DASHES) >= 20 and "\u2012" in PD_DASHES and "\uff0d" in PD_DASHES and "\u2e40" in PD_DASHES


@pytest.mark.parametrize("dash", PD_DASHES + ["\u2212", "\u2500", "\u2501", "--", "---", "\u2010\u2010", "-\u2011",
                                              "\u2011\u2011\u2011"],
                         ids=lambda d: "+".join(f"U+{ord(c):04X}" for c in d))
def test_every_dash_fails(dash):
    """em_dash for the em dash, characters drawn like it and runs of hyphens;
    en_dash for every other dash."""
    reason = "em_dash" if (len(dash) > 1 or dash in EM_LIKE) else "en_dash"
    en = f"A sensor near {{place}} shows the air is now red {dash} right now."
    assert M.check(js(en, SENSOR_ES), "sensor_first", vals("sensor_first"), "red")[:2] == (False, [f"{reason}:en"])
    es = f"Un sensor cerca de {{place}} muestra que el aire ya está en rojo {dash} ahora."
    assert M.check(js(SENSOR_EN, es), "sensor_first", vals("sensor_first"), "red")[:2] == (False, [f"{reason}:es"])


@pytest.mark.parametrize("en, es, reasons", [
    ("A sensor near {place} shows the air is now red - right now.", None, ["en_dash:en"]),
    (None, "Un sensor cerca de {place} muestra que el aire ya está en rojo - ahora.", ["en_dash:es"]),
    ("- A sensor near {place} shows the air is now red.", None, ["en_dash:en"]),
    ("A sensor near {place} shows the air is now red \u2010 right now.", None, ["en_dash:en"]),
    ("A sensor near {place} shows the air is now red -right now.", None, []),      # not spaced on both sides
    ("A sensor near {place} shows a short-term rise to red.", None, []),
])
def test_a_hyphen_with_spaces_around_it_is_a_dash(en, es, reasons):
    raw = js(en or SENSOR_EN, es or SENSOR_ES)
    assert M.check(raw, "sensor_first", vals("sensor_first"), "red")[1] == reasons


@pytest.mark.parametrize("en, es, reasons", [
    ("The air in {place} may reach orange by {hours} PM. There is a {chance} chance.", None, ["hours_as_clock:en"]),
    ("The air in {place} may reach orange at {hours} o'clock. There is a {chance} chance.", None,
     ["hours_as_clock:en"]),
    ("The air in {place} may reach orange by {hours} a.m. There is a {chance} chance.", None, ["hours_as_clock:en"]),
    (None, "El aire en {place} podría llegar al nivel naranja a las {hours}. Hay un {chance} de probabilidad.",
     ["hours_as_clock:es"]),
    (None, "El aire en {place} podría llegar al nivel naranja hacia las {hours} p. m. Hay un {chance} de "
           "probabilidad.", ["hours_as_clock:es"]),
    (None, "El aire en {place} podría llegar al nivel naranja durante las {hours} horas siguientes. Hay un "
           "{chance} de probabilidad.", []),
    ("The air in {place} may reach orange within {hours} hours, a {chance} chance. Plan ahead.", None, []),
])
def test_hours_is_never_a_time_of_day(en, es, reasons):
    good = json.loads(GOOD["forecast"])
    raw = js(en or good["en"], es or good["es"])
    assert M.check(raw, "forecast", vals("forecast"), "orange")[1] == reasons


def test_dash_chars_lists_each_dash_once_in_order():
    assert M.dash_chars("a \u2013 b -- c \u2013 d \u2212 e ---- f \u2014") == ["\u2013", "--", "\u2212", "\u2014"]
    assert M.dash_chars("short-term, e\u2010mail, non\u2011stop") == []
    assert M.dash_chars("air - and more \u2013 then - again") == [" - ", "\u2013"]


def test_both_dash_reasons_can_fire_together():
    raw = js("A sensor near {place} shows the air is now red -- and \u2012 right now.", SENSOR_ES)
    assert M.check(raw, "sensor_first", vals("sensor_first"), "red")[1] == ["em_dash:en", "en_dash:en"]


@pytest.mark.parametrize("en", ["A sensor near {place} shows red air right now, a short-term rise.",
                                "A sensor near {place} shows red air, a short\u2010term rise.",
                                "A sensor near {place} shows red air, a non\u2011stop rise."])
def test_a_hyphen_inside_a_word_is_fine(en):
    assert M.check(js(en, SENSOR_ES), "sensor_first", vals("sensor_first"), "red")[:2] == (True, [])


# ── check(): an article before {place} in Spanish ────────────────────────────
@pytest.mark.parametrize("es", ["Un sensor cercano muestra aire rojo en el {place}.",
                                "Hay aire rojo cerca del {place}.",
                                "El aire rojo llegó al {place}.",
                                "El {place} tiene aire rojo.",
                                "Hay aire rojo en la {place}.",
                                "Hay aire rojo en los  {place}.",
                                "Hay aire rojo en LAS {place}.",
                                # other words that go before a noun print "su el código postal" too
                                "Un sensor cerca de su {place} muestra aire rojo.",
                                "Hay aire rojo en un {place}.", "Hay aire rojo en este {place}.",
                                "Hay aire rojo en Nuestra {place}."])
def test_an_article_right_before_place_fails_in_spanish(es):
    """The Spanish label already starts with "el": "en el {place}" would be sent
    as "en el el código postal 75216"."""
    assert M.check(js(SENSOR_EN, es), "sensor_first", vals("sensor_first"), "red")[1] == ["article_before_place:es"]


@pytest.mark.parametrize("es", ["Un sensor cerca de {place} muestra aire rojo.",
                                "Hay aire rojo en {place}.", "Aire rojo para {place}.",
                                "El nivel rojo llegó a {place}.",
                                "Un sensor del nivel rojo muestra aire rojo, papel {place}.",   # "el" inside a word
                                "Hay aire rojo en {place}, su zona, para usted y su familia."])
def test_spanish_without_an_article_before_place_passes(es):
    assert M.check(js(SENSOR_EN, es), "sensor_first", vals("sensor_first"), "red")[:2] == (True, [])


def test_an_english_article_before_place_is_not_checked():
    raw = js("A sensor near the {place} area shows the air is now red.", SENSOR_ES)
    assert M.check(raw, "sensor_first", vals("sensor_first"), "red")[:2] == (True, [])


# ── check(): each text in its own language, usted in Spanish ─────────────────
def test_a_spanish_text_that_repeats_the_english_fails():
    assert M.check(js(SENSOR_EN, SENSOR_EN), "sensor_first", vals("sensor_first"))[1] == ["language:es"]
    # the same text once lower case, without placeholders and with even spaces
    raw = js("Aire rojo para {place}.", "aire  ROJO para {place}.")
    assert M.check(raw, "sensor_first", vals("sensor_first"))[1] == ["language:es", "language:en"]


@pytest.mark.parametrize("word", M.ENGLISH_WORDS)
def test_an_english_word_in_the_spanish_text_fails(word):
    es = SENSOR_ES[:-1] + ", " + word.upper() + "."
    assert M.check(js(SENSOR_EN, es), "sensor_first", vals("sensor_first"), "red")[:2] == (False, ["language:es"])


@pytest.mark.parametrize("word", M.SPANISH_WORDS)
def test_a_spanish_word_in_the_english_text_fails(word):
    en = SENSOR_EN[:-1] + ", " + word.capitalize() + "."
    assert M.check(js(en, SENSOR_ES), "sensor_first", vals("sensor_first"), "red")[:2] == (False, ["language:en"])


def test_the_chance_placeholder_is_not_the_english_word():
    assert M.english_words("Hay un {chance} de probabilidad para {place}.") == []
    assert M.english_words("Hay chance para {place}.") == ["chance"]


@pytest.mark.parametrize("word", M.TU_FORMS)
def test_a_tu_form_in_the_spanish_text_fails(word):
    es = SENSOR_ES[:-1] + ", " + word.capitalize() + "."
    assert M.check(js(SENSOR_EN, es), "sensor_first", vals("sensor_first"), "red")[:2] == (False, ["tu_form:es"])


@pytest.mark.parametrize("es,form", [
    ("El aire en {place} ya está en rojo. Ojalá que tengas cuidado.", "tengas"),
    ("El aire en {place} ya está en rojo. Podrías quedarte adentro.", "podrías"),
    ("El aire en {place} ya está en rojo. Haz planes con calma.", "haz"),
    ("El aire en {place} ya está en rojo cerca del barrio tuyo.", "tuyo"),
    ("El aire en {place} ya está en rojo. Mantente al tanto.", "mantente"),
    ("El aire en {place} ya está en rojo. Protégete y descansa.", "protégete"),
    ("El aire en {place} ya está en rojo. Es momento de cuidarte.", "cuidarte"),
])
def test_tu_slips_that_need_no_tu_or_te_fail(es, form):
    """A tú slip often shows only in a verb (subjunctive, conditional or a
    pronoun joined to the verb) or a possessive."""
    assert M.tu_forms(es) == [form]
    assert M.check(js(SENSOR_EN, es), "sensor_first", vals("sensor_first"), "red")[:2] == (False, ["tu_form:es"])


@pytest.mark.parametrize("es", [
    "Un sensor cerca de {place} muestra que el aire ya está en rojo en estas horas.",      # estas, not estás
    "Está bien saberlo: el aire en {place} ya está en rojo.",
    "Usted puede ver que el aire en {place} ya está en rojo, cuídese.",
    "Su sensor más cercano en {place} muestra aire rojo; tome un té y revise el aire.",
    # the usted forms next to the tú forms on the list (tenga, pueda, esté, sea, haga, podría, suyo)
    "El aire en {place} ya está en rojo. Ojalá que pueda descansar y que tenga un buen día.",
    "Es posible que el aire en {place} esté en rojo un rato; podría ser bueno que lo sepa y que haga planes.",
    "Un sensor cerca de {place} muestra aire rojo en ese barrio suyo, aunque sea por poco.",
])
def test_usted_spanish_has_no_tu_form(es):
    assert M.check(js(SENSOR_EN, es), "sensor_first", vals("sensor_first"), "red")[:2] == (True, [])


def test_the_new_reasons_come_in_order():
    raw = js("Tonight the air near {place} is red -- la alerta.", "Tú verás el aire rojo en el {place}, the end.")
    passed, reasons, _ = M.check(raw, "sensor_first", vals("sensor_first"), "orange")
    assert not passed and reasons == [
        "number_word:en:tonight", "article_before_place:es", "em_dash:en",
        "level:en:missing_orange", "level:en:red", "level:es:missing_orange", "level:es:rojo",
        "language:es", "language:en", "tu_form:es"]
    worse = js("The air in {place} is red, getting worse.", "El aire en {place} está en rojo y peor, the end.")
    assert M.check(worse, "improving", vals("improving"), "orange")[1] == [
        "level:en:red", "level:es:rojo", "worsening:en:worse", "worsening:es:peor", "language:es"]


# ── generate() with fake clients ─────────────────────────────────────────────
def run_generate(client, kind="forecast", level="orange", place=(WD, WD), log=None, **kw):
    trend = M.trend_phrase(kind, level, [20.0, 28.0], 0.43)
    values = M.values_for(kind, 0.43, SINCE)
    return M.generate(place[0], place[1], level, kind, trend, values, client=client, log=log, **kw)


def test_generate_good_json_uses_the_ai_text():
    client = FakeClient(GOOD["forecast"])
    out = run_generate(client)
    assert out == {
        "en": "The air in West Dallas may reach orange in the next 3 hours. There is a 45% chance.",
        "es": "El aire en West Dallas podría llegar al nivel naranja en las próximas 3 horas. "
              "Hay un 45% de probabilidad.",
        "used": "ai", "passed": True, "reasons": [], "raw": GOOD["forecast"], "model": "claude-haiku-5-5",
    }


# ── The forecast's time as a window ──────────────────────────────────────────
@pytest.mark.parametrize("en, es", [
    ("in {hours} hours", "en {hours} horas"), ("in about {hours} hours", "en unas {hours} horas"),
    ("in around {hours} hours", "dentro de {hours} horas"), ("in roughly {hours} hours", "dentro de unas {hours} horas"),
    ("in {hours} hours", "en aproximadamente {hours} horas"), ("in {hours} hours", "en cerca de {hours} horas"),
])
def test_a_forecast_for_the_next_hours_does_not_read_as_hours_from_now(en, es):
    client = FakeClient(js(f"The air in {{place}} may reach orange {en}. There is a {{chance}} chance.",
                           f"El aire en {{place}} podría llegar al nivel naranja {es}. Hay un {{chance}} de probabilidad."))
    out = run_generate(client)
    assert (out["used"], out["en"], out["es"]) == (
        "ai", "The air in West Dallas may reach orange in the next 3 hours. There is a 45% chance.",
        "El aire en West Dallas podría llegar al nivel naranja en las próximas 3 horas. Hay un 45% de probabilidad.")
    assert out["raw"] == client.messages.outcomes[0]                    # the log keeps what the model wrote


def test_the_window_keeps_a_capital_letter_and_the_words_that_are_clear_already():
    client = FakeClient(js("In {hours} hours, the air in {place} may reach orange. There is a {chance} chance.",
                           "Dentro de {hours} horas, el aire en {place} podría llegar al nivel naranja. Hay un "
                           "{chance} de probabilidad."))
    out = run_generate(client)
    assert out["en"].startswith("In the next 3 hours, the air") and out["es"].startswith("En las próximas 3 horas, el aire")
    clear = js("The air in {place} may reach orange within {hours} hours. There is a {chance} chance.",
               "El aire en {place} podría llegar al nivel naranja en las próximas {hours} horas. Hay un {chance} de "
               "probabilidad.")
    out = run_generate(FakeClient(clear))
    assert "may reach orange within 3 hours." in out["en"] and "en las próximas 3 horas." in out["es"]


def test_the_models_own_words_stay_when_the_window_would_break_a_check():
    """A Spanish text at the word limit: "las próximas" would make it two words too long."""
    start = "El aire en {place} podría llegar al nivel naranja en {hours} horas. Hay un {chance} de probabilidad."
    filler = " Es un pronóstico" + " del aire" * 20
    es = (start + filler).split()
    es = " ".join(es[:M.MAX_WORDS - 1]) + "."                           # {place} is two words here
    assert M.word_count(es.replace("{place}", WD)) == M.MAX_WORDS
    out = run_generate(FakeClient(js("The air in {place} may reach orange in {hours} hours. There is a {chance} chance.", es)))
    assert out["used"] == "ai" and " en 3 horas." in out["es"] and " in 3 hours." in out["en"]


def test_generate_makes_one_call_with_only_the_four_facts_and_no_temperature():
    client = FakeClient(GOOD["forecast"])
    run_generate(client)
    assert len(client.messages.calls) == 1
    call = client.messages.calls[0]
    trend = M.trend_phrase("forecast", "orange", [20.0, 28.0], 0.43)
    assert call["model"] == C.llm_model() == "claude-haiku-5-5"
    assert call["max_tokens"] == M.MAX_TOKENS
    assert call["system"] == M.SYSTEM_PROMPT
    assert call["messages"] == [{"role": "user", "content": M.build_user_prompt(WD, "orange", "forecast", trend)}]
    assert call["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": M.OUTPUT_SCHEMA}}
    assert call["timeout"] == M.LLM_TIMEOUT_S
    assert not {"temperature", "top_p", "top_k"} & set(call)


def test_generate_uses_the_model_setting(monkeypatch):
    monkeypatch.setenv("ALERTS_LLM_MODEL", "claude-sonnet-5-5")
    client = FakeClient(Response(GOOD["forecast"], model="claude-sonnet-5-5"))
    out = run_generate(client)
    assert client.messages.calls[0]["model"] == "claude-sonnet-5-5" and out["model"] == "claude-sonnet-5-5"


def template_for(kind, level, place=(WD, WD)):
    v = M.values_for(kind, 0.43, SINCE)
    t = T.fallback(kind, level if level in T.LEVELS else "orange")
    return {"en": T.fill(t["en"], {**v["en"], "place": place[0]}, "en"),
            "es": T.fill(t["es"], {**v["es"], "place": place[1]}, "es")}


@pytest.mark.parametrize("raw,reason", [
    ("Sure! Here is the alert.", "invalid_json"),
    (js("The air in {place} may reach orange in 3 hours. There is a {chance} chance.",
        "El aire en {place} podría llegar a naranja. Hay un {chance} de probabilidad."), "digits:en"),
    (js("The air in {place} may turn toxic, with a {chance} chance in the next {hours} hours.",
        "El aire en {place} podría llegar a naranja. Hay un {chance} de probabilidad."), "banned:en:toxic"),
    (js("There is a {chance} chance the air in {place} reaches orange.", "Hay un {chance} para " + es_words(48)),
     "too_long:es:52"),                                 # 4 words + the 48-word es_words text
    (js(HIGH_FK_EN, "El aire en {place} podría llegar a naranja. Hay un {chance} de probabilidad."), "fk_grade:"),
])
def test_generate_falls_back_to_the_template_when_a_check_fails(raw, reason):
    out = run_generate(FakeClient(raw))
    assert out["used"] == "template" and out["passed"] is False and out["raw"] == raw
    assert any(r.startswith(reason) for r in out["reasons"]), out["reasons"]
    assert {"en": out["en"], "es": out["es"]} == template_for("forecast", "orange")


def test_generate_api_error_uses_the_template():
    out = run_generate(FakeClient(APITimeoutError("timed out")))
    assert out["used"] == "template" and out["passed"] is False and out["raw"] is None
    assert out["reasons"] == ["api_error:APITimeoutError"]
    assert {"en": out["en"], "es": out["es"]} == template_for("forecast", "orange")


def test_generate_without_key_skips_the_call(monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("no client may be made without a key")
    monkeypatch.setattr(M, "make_client", must_not_run)
    monkeypatch.setattr(M, "ensure_cmudict", must_not_run)
    out = run_generate(None)
    assert out["used"] == "template" and out["reasons"] == ["no_api_key"] and out["raw"] is None
    assert out["model"] == "claude-haiku-5-5"
    assert {"en": out["en"], "es": out["es"]} == template_for("forecast", "orange")


def test_generate_with_a_key_makes_a_client_after_preparing_the_reading_check(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    order, client = [], FakeClient(GOOD["forecast"])
    monkeypatch.setattr(M, "ensure_cmudict", lambda: order.append("dictionary") or True)
    monkeypatch.setattr(M, "make_client", lambda: order.append("client") or client)
    out = run_generate(None)
    assert order == ["dictionary", "client"] and out["used"] == "ai" and len(client.messages.calls) == 1


def test_an_injected_sdk_client_also_prepares_the_reading_check(monkeypatch):
    prepared = []
    monkeypatch.setattr(M, "ensure_cmudict", lambda: prepared.append(True) or True)

    class SdkLikeClient(FakeClient):
        pass
    SdkLikeClient.__module__ = "anthropic._client"           # a class from inside the anthropic package

    assert run_generate(FakeClient(GOOD["forecast"]))["used"] == "ai" and prepared == []
    assert run_generate(SdkLikeClient(GOOD["forecast"]))["used"] == "ai" and prepared == [True]


# ── The real anthropic SDK, with a stand-in HTTP layer (nothing leaves the machine) ──
def sdk_client(handler):
    """A real anthropic.Anthropic whose transport answers with `handler`. The
    base URL is a reserved .test name and no request reaches a network."""
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    return anthropic.Anthropic(api_key="sk-test-not-a-real-key", base_url="http://anthropic.test", max_retries=0,
                               http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))


def message_json(text, stop_reason="end_turn"):
    """A Messages API response body as the API sends it (thinking first, as Haiku 5.5 does)."""
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": text}],
            "stop_reason": stop_reason, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 20}}


def test_generate_through_the_real_sdk_sends_only_the_four_facts_and_no_sampling_fields():
    httpx2 = pytest.importorskip("httpx2")
    requests = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(200, json=message_json(GOOD["forecast"]))

    client = sdk_client(handler)
    assert M._is_sdk_client(client)
    rows = []
    out = run_generate(client, log=rows.append, zip_code="75212")
    assert out["used"] == "ai" and out["passed"] is True and out["raw"] == GOOD["forecast"]
    assert out["en"] == "The air in West Dallas may reach orange in the next 3 hours. There is a 45% chance."

    assert len(requests) == 1
    req = requests[0]
    body = json.loads(req.content)
    assert req.method == "POST" and req.url.path == "/v1/messages"
    assert req.headers.get("anthropic-version") == "2026-10-21"
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}   # no temperature
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == M.MAX_TOKENS
    assert body["system"] == M.SYSTEM_PROMPT
    trend = M.trend_phrase("forecast", "orange", [20.0, 28.0], 0.43)
    assert body["messages"] == [{"role": "user", "content": M.build_user_prompt(WD, "orange", "forecast", trend)}]
    assert body["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": M.OUTPUT_SCHEMA}}
    assert "75212" not in json.dumps(body)                    # the ZIP code is for the log only
    assert rows[0]["raw_output"] == GOOD["forecast"] and rows[0]["model"] == "claude-haiku-5-5"


@pytest.mark.parametrize("status,error", [(400, "BadRequestError"), (401, "AuthenticationError"),
                                          (429, "RateLimitError"), (500, "InternalServerError")])
def test_generate_through_the_real_sdk_maps_http_errors_to_the_template(status, error):
    httpx2 = pytest.importorskip("httpx2")

    def handler(request):
        return httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "no"}})

    rows = []
    out = run_generate(sdk_client(handler), log=rows.append)
    assert out["used"] == "template" and out["raw"] is None and out["reasons"] == [f"api_error:{error}"]
    assert {"en": out["en"], "es": out["es"]} == template_for("forecast", "orange")
    assert len(rows) == 1 and rows[0]["reasons"] == [f"api_error:{error}"]


def test_generate_through_the_real_sdk_handles_a_connection_error_and_a_refusal():
    httpx2 = pytest.importorskip("httpx2")

    def unreachable(request):
        raise httpx2.ConnectError("no route", request=request)

    assert run_generate(sdk_client(unreachable))["reasons"] == ["api_error:APIConnectionError"]

    def refusal(request):
        return httpx2.Response(200, json={**message_json(""), "content": [], "stop_reason": "refusal"})

    out = run_generate(sdk_client(refusal))
    assert out["used"] == "template" and out["reasons"] == ["stop_reason:refusal", "invalid_json"]


def test_make_client_needs_a_key_and_builds_a_real_sdk_client():
    pytest.importorskip("anthropic")
    with pytest.raises(RuntimeError):
        M.make_client()                                     # the fixture removed ANTHROPIC_API_KEY
    client = M.make_client("sk-test-not-a-real-key")       # building a client sends nothing
    assert M._is_sdk_client(client) and not M._is_sdk_client(FakeClient(GOOD["forecast"]))
    assert client.max_retries == 2                          # the SDK's default
    assert M.make_client("sk-test-not-a-real-key", max_retries=0).max_retries == 0


def test_make_client_passes_max_retries_only_when_given(monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    seen = []
    monkeypatch.setattr(anthropic, "Anthropic", lambda **options: seen.append(options) or "client")
    assert M.make_client("sk-test-not-a-real-key") == "client"
    M.make_client("sk-test-not-a-real-key", max_retries=0)
    assert seen == [{"api_key": "sk-test-not-a-real-key"}, {"api_key": "sk-test-not-a-real-key", "max_retries": 0}]


# ── The call guard shared by one hourly run ──────────────────────────────────
def test_a_guard_skips_every_call_after_one_fails():
    client = FakeClient(APITimeoutError("timed out"), GOOD["forecast"])
    guard, rows = M.CallGuard(), []
    first = run_generate(client, guard=guard, log=rows.append)
    second = run_generate(client, guard=guard, log=rows.append)
    assert len(client.messages.calls) == 1                  # the second message made no call
    assert first["reasons"] == ["api_error:APITimeoutError"] and guard.tripped == "APITimeoutError"
    assert second["reasons"] == ["api_skipped:APITimeoutError"]
    assert (second["used"], second["passed"], second["raw"]) == ("template", False, None)
    assert {"en": second["en"], "es": second["es"]} == template_for("forecast", "orange")
    assert [r["reasons"] for r in rows] == [["api_error:APITimeoutError"], ["api_skipped:APITimeoutError"]]
    assert rows[1]["model"] == "claude-haiku-5-5" and rows[1]["raw_output"] is None


def test_without_a_guard_every_call_is_made_with_a_new_default_client(monkeypatch):
    """message_test and any caller without a guard work exactly as before."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    client, built = FakeClient(APITimeoutError("timed out"), GOOD["forecast"]), []
    monkeypatch.setattr(M, "make_client", lambda *args, **kwargs: built.append((args, kwargs)) or client)
    first, second = run_generate(None), run_generate(None)
    assert built == [((), {}), ((), {})]                    # make_client() each time: the SDK's default retries
    assert len(client.messages.calls) == 2
    assert first["reasons"] == ["api_error:APITimeoutError"] and second["used"] == "ai"
    injected = FakeClient(APITimeoutError("timed out"), GOOD["forecast"])
    assert run_generate(injected)["reasons"] == ["api_error:APITimeoutError"]
    assert run_generate(injected)["used"] == "ai" and len(injected.messages.calls) == 2


def test_a_guard_builds_one_client_without_retries_and_reuses_it(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    client, built, prepared = FakeClient(GOOD["forecast"]), [], []
    monkeypatch.setattr(M, "make_client", lambda *args, **kwargs: built.append((args, kwargs)) or client)
    monkeypatch.setattr(M, "ensure_cmudict", lambda: prepared.append(True) or True)
    guard = M.CallGuard()
    outs = [run_generate(None, guard=guard) for _ in range(3)]
    assert built == [((), {"max_retries": 0})] and guard.client is client
    assert len(client.messages.calls) == 3 and all(out["used"] == "ai" for out in outs)
    assert prepared == [True]                               # the reading check is prepared before the first call


def test_a_guard_uses_an_injected_client_without_keeping_it():
    client, guard = FakeClient("not json", GOOD["forecast"]), M.CallGuard()
    first, second = run_generate(client, guard=guard), run_generate(client, guard=guard)
    assert first["reasons"] == ["invalid_json"] and second["used"] == "ai"
    assert guard.tripped is None and guard.client is None   # a failed check is not an API failure
    assert len(client.messages.calls) == 2


def test_a_guard_is_not_tripped_by_an_unfinished_reply():
    client, guard = FakeClient(Response("", stop_reason="refusal"), GOOD["forecast"]), M.CallGuard()
    assert run_generate(client, guard=guard)["reasons"][0] == "stop_reason:refusal"
    assert run_generate(client, guard=guard)["used"] == "ai" and guard.tripped is None


def test_a_guard_without_a_key_still_says_no_api_key(monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("no client may be made without a key")
    monkeypatch.setattr(M, "make_client", must_not_run)
    guard = M.CallGuard()
    assert run_generate(None, guard=guard)["reasons"] == ["no_api_key"]
    assert run_generate(None, guard=guard)["reasons"] == ["no_api_key"]
    assert guard.tripped is None and guard.client is None


def test_a_guard_trips_when_the_client_cannot_be_built(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    attempts = []

    def broken(*args, **kwargs):
        attempts.append(kwargs)
        raise ImportError("no anthropic package")
    monkeypatch.setattr(M, "make_client", broken)
    guard = M.CallGuard()
    assert run_generate(None, guard=guard)["reasons"] == ["api_error:ImportError"]
    assert run_generate(None, guard=guard)["reasons"] == ["api_skipped:ImportError"]
    assert attempts == [{"max_retries": 0}] and guard.client is None


def test_a_guard_does_not_show_its_client():
    guard = M.CallGuard(client=FakeClient(GOOD["forecast"]))
    assert repr(guard) == "CallGuard(tripped=None, budget_s=300.0, spent_s=0.0, deadline=None)"


class Clock:
    """A stand-in for time.monotonic that moves only when told to."""
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def slow_client(clock, seconds, *outcomes):
    """A FakeClient whose every call takes `seconds` on `clock`."""
    client = FakeClient(*outcomes)
    answer = client.messages.create

    def create(**kwargs):
        clock.now += seconds
        return answer(**kwargs)
    client.messages.create = create
    return client


def test_a_guards_time_budget_is_five_minutes_of_calls():
    assert M.GUARD_BUDGET_S == 300.0 and M.CallGuard().budget_s == M.GUARD_BUDGET_S


def test_a_guard_stops_calling_once_the_runs_calls_have_used_the_time_budget(monkeypatch):
    """Slow calls that succeed still count: once the run's calls have taken
    the budget in all, later messages make no call (reason
    api_skipped:time_budget). The call that reached the budget is used."""
    clock = Clock()
    monkeypatch.setattr(M, "_clock", clock)
    client, guard, rows = slow_client(clock, 120.0, GOOD["forecast"]), M.CallGuard(), []
    outs = [run_generate(client, guard=guard, log=rows.append) for _ in range(4)]
    assert len(client.messages.calls) == 3                  # 120 + 120 + 120 seconds reach 300
    assert [out["used"] for out in outs] == ["ai", "ai", "ai", "template"]
    assert guard.spent_s == 360.0 and guard.tripped == "time_budget"
    assert outs[3]["reasons"] == ["api_skipped:time_budget"] and outs[3]["raw"] is None
    assert {"en": outs[3]["en"], "es": outs[3]["es"]} == template_for("forecast", "orange")
    assert rows[3]["reasons"] == ["api_skipped:time_budget"] and rows[3]["raw_output"] is None


def test_a_guard_whose_budget_is_used_up_makes_no_call(monkeypatch):
    """Reaching the budget exactly is enough to stop."""
    monkeypatch.setattr(M, "_clock", Clock())
    client = FakeClient(GOOD["forecast"])
    guard = M.CallGuard(spent_s=M.GUARD_BUDGET_S)
    assert run_generate(client, guard=guard)["reasons"] == ["api_skipped:time_budget"]
    assert client.messages.calls == [] and guard.tripped == "time_budget"


def test_a_guard_stops_calling_at_its_deadline_whatever_the_calls_took(monkeypatch):
    """The run's own time limit: once the clock reaches the guard's deadline no call
    starts (reason api_skipped:run_time_limit), though the calls took far less than
    the budget. The call that crossed the deadline is still used."""
    clock = Clock()
    monkeypatch.setattr(M, "_clock", clock)
    client, rows = slow_client(clock, 60.0, GOOD["forecast"]), []
    guard = M.CallGuard(deadline=clock.now + 100.0)
    outs = [run_generate(client, guard=guard, log=rows.append) for _ in range(3)]
    assert len(client.messages.calls) == 2                  # at 1000 and 1060; at 1120 the deadline has passed
    assert [out["used"] for out in outs] == ["ai", "ai", "template"]
    assert guard.spent_s == 120.0 < guard.budget_s and guard.tripped == "run_time_limit"
    assert outs[2]["reasons"] == ["api_skipped:run_time_limit"] and outs[2]["raw"] is None
    assert rows[2]["reasons"] == ["api_skipped:run_time_limit"] and rows[2]["raw_output"] is None
    assert {"en": outs[2]["en"], "es": outs[2]["es"]} == template_for("forecast", "orange")


def test_reaching_the_deadline_exactly_is_enough_and_the_budget_is_named_first(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(M, "_clock", clock)
    client = FakeClient(GOOD["forecast"])
    at_deadline = M.CallGuard(deadline=clock.now)
    assert run_generate(client, guard=at_deadline)["reasons"] == ["api_skipped:run_time_limit"]
    both = M.CallGuard(spent_s=M.GUARD_BUDGET_S, deadline=clock.now - 1.0)
    assert run_generate(client, guard=both)["reasons"] == ["api_skipped:time_budget"]
    assert client.messages.calls == []
    open_guard = M.CallGuard(deadline=clock.now + 0.5)       # not reached yet: the call is made
    assert run_generate(client, guard=open_guard)["used"] == "ai" and open_guard.tripped is None


def test_without_a_key_the_guard_is_left_as_it_is_past_its_deadline_or_budget(monkeypatch):
    """With no client and no key nothing could be called anyway: the reason is no_api_key, and the
    guard does not trip on its deadline or its budget, so the hourly run logs no note about them.
    A guard already tripped stays as it was, and the reason is still no_api_key."""
    def must_not_run(*args, **kwargs):
        raise AssertionError("no client may be made without a key")
    clock = Clock()
    monkeypatch.setattr(M, "_clock", clock)
    monkeypatch.setattr(M, "make_client", must_not_run)
    for guard in (M.CallGuard(deadline=clock.now - 1.0), M.CallGuard(spent_s=M.GUARD_BUDGET_S)):
        out = run_generate(None, guard=guard)
        assert out["reasons"] == ["no_api_key"] and out["used"] == "template"
        assert guard.tripped is None and guard.client is None
    tripped = M.CallGuard(tripped="APITimeoutError")
    assert run_generate(None, guard=tripped)["reasons"] == ["no_api_key"]
    assert tripped.tripped == "APITimeoutError"


def test_a_failed_call_counts_its_time_and_names_its_error(monkeypatch):
    """A failed call's time is counted too; when it also uses up the budget,
    the guard still names the error, which says more."""
    clock = Clock()
    monkeypatch.setattr(M, "_clock", clock)
    client = slow_client(clock, 30.0, APITimeoutError("timed out"), GOOD["forecast"])
    guard = M.CallGuard(budget_s=20.0)
    assert run_generate(client, guard=guard)["reasons"] == ["api_error:APITimeoutError"]
    assert guard.spent_s == 30.0 and guard.tripped == "APITimeoutError"
    assert run_generate(client, guard=guard)["reasons"] == ["api_skipped:APITimeoutError"]
    assert len(client.messages.calls) == 1


def test_slow_calls_are_never_cut_short_without_a_guard_or_a_budget(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(M, "_clock", clock)
    client = slow_client(clock, 1000.0, GOOD["forecast"])
    unlimited = M.CallGuard(budget_s=None)
    outs = [run_generate(client), run_generate(client), run_generate(client, guard=unlimited),
            run_generate(client, guard=unlimited)]
    assert [out["used"] for out in outs] == ["ai"] * 4 and len(client.messages.calls) == 4
    assert unlimited.spent_s == 2000.0 and unlimited.tripped is None


def test_a_guard_client_from_the_real_sdk_makes_one_attempt_on_a_rate_limit(monkeypatch):
    """With the SDK's default retries a 429 with retry-after: 300 is retried
    after sleeping; the guard's client tries once, and the run's later
    messages make no request at all."""
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    import time
    requests, slept = [], []

    def rate_limited(request):
        requests.append(request)
        return httpx2.Response(429, headers={"retry-after": "300"},
                               json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}})

    real = anthropic.Anthropic

    def offline(**options):                                 # the real class, on a stand-in HTTP layer
        return real(base_url="http://anthropic.test",
                    http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(rate_limited)), **options)

    monkeypatch.setattr(anthropic, "Anthropic", offline)
    monkeypatch.setattr(time, "sleep", lambda seconds: slept.append(seconds))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    guard = M.CallGuard()
    first = run_generate(None, guard=guard)
    second = run_generate(None, guard=guard, kind="sensor_first", level="red")
    assert len(requests) == 1 and slept == []
    assert guard.client.max_retries == 0 and M._is_sdk_client(guard.client)
    assert first["reasons"] == ["api_error:RateLimitError"] and second["reasons"] == ["api_skipped:RateLimitError"]
    assert second["used"] == "template" and second["en"] == template_for("sensor_first", "red")["en"]


def test_importing_the_message_modules_loads_no_heavy_library():
    """The SDK, textstat and NLTK load only when a message is made or scored."""
    import subprocess
    import sys
    from pathlib import Path
    code = ("import sys, alerts.messages, alerts.message_test\n"
            "heavy = ('anthropic', 'textstat', 'nltk', 'pyphen', 'httpx2', 'pandas', 'numpy')\n"
            "print(','.join(m for m in heavy if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(M.__file__).resolve().parent.parent,
                         capture_output=True, text=True, timeout=120, check=True)
    assert out.stdout.strip() == ""


@pytest.mark.parametrize("stop,text", [("max_tokens", GOOD["forecast"]), ("refusal", "")])
def test_generate_unfinished_reply_uses_the_template(stop, text):
    out = run_generate(FakeClient(Response(text, stop_reason=stop)))
    assert out["used"] == "template" and out["reasons"][0] == f"stop_reason:{stop}"


def test_generate_reads_text_after_a_thinking_block():
    out = run_generate(FakeClient(Response(GOOD["forecast"], thinking=True)))
    assert out["used"] == "ai" and out["raw"] == GOOD["forecast"]


def test_generate_sensor_first_with_zip_labels_and_spanish_contraction():
    raw = js("A sensor near {place} shows the air is now red.", "Un sensor cerca de {place} muestra aire rojo.")
    out = run_generate(FakeClient(raw), kind="sensor_first", level="red", place=(ZIP_EN, ZIP_ES))
    assert out["used"] == "ai"
    assert out["en"] == "A sensor near ZIP 75216 shows the air is now red."
    assert out["es"] == "Un sensor cerca del código postal 75216 muestra aire rojo."


def test_generate_checks_the_level_it_was_given():
    says_red = js("The air in {place} may turn red soon. There is a {chance} chance in the next {hours} hours.",
                  "El aire en {place} podría llegar a rojo pronto. Hay un {chance} de probabilidad en las próximas "
                  "{hours} horas.")
    out = run_generate(FakeClient(says_red))                # an orange forecast
    assert out["used"] == "template" and out["reasons"] == [
        "level:en:missing_orange", "level:en:red", "level:es:missing_orange", "level:es:rojo"]
    assert {"en": out["en"], "es": out["es"]} == template_for("forecast", "orange")
    assert run_generate(FakeClient(says_red), level="red")["used"] == "ai"
    worse = js("The air in {place} is getting worse since {since_time}. It is now purple.",
               "El aire en {place} está empeorando desde las {since_time}. Ahora está en morado.")
    out = run_generate(FakeClient(worse), kind="improving", level="red")
    assert out["used"] == "template" and out["reasons"] == [
        "level:en:purple", "level:es:morado", "worsening:en:worse", "worsening:es:empeorando"]


def test_generate_never_sends_a_doubled_spanish_article():
    raw = js("A nearby sensor shows red air in {place} now.", "Un sensor cercano muestra aire rojo en el {place} ahora.")
    out = run_generate(FakeClient(raw), kind="sensor_first", level="red", place=(ZIP_EN, ZIP_ES))
    assert out["used"] == "template" and out["reasons"] == ["article_before_place:es"]
    assert "el el" not in out["es"] and out["es"].startswith("Alerta del aire para el código postal 75216:")


def test_generate_improving_note_for_a_red_alert():
    rows = []
    out = run_generate(FakeClient("not json"), kind="improving", level="red", log=rows.append, zip_code="75212")
    assert out["used"] == "template"
    assert out["en"] == "Air update for West Dallas: the air is improving. It has stayed below orange since 9 PM."
    assert out["es"] == ("Actualización del aire para West Dallas: la calidad del aire está mejorando. "
                         "Se ha mantenido por debajo del nivel naranja desde las 9 p. m.")
    assert rows[0]["level"] == "red" and rows[0]["inputs"]["level"] == "improving"


def test_generate_purple_forecast_falls_back_to_the_red_forecast_template():
    out = run_generate(FakeClient("not json"), level="purple")
    assert "red, Unhealthy" in out["en"] and "nivel rojo" in out["es"]


def test_generate_rejects_values_the_template_cannot_use_before_calling():
    client = FakeClient(GOOD["forecast"])
    with pytest.raises(ValueError):
        M.generate(WD, WD, "orange", "forecast", "steady", {"en": {}, "es": {}}, client=client)
    assert client.messages.calls == []


def test_log_gets_one_row_per_attempt_with_the_alert_messages_columns():
    rows = []
    client = FakeClient(GOOD["forecast"], "not json", APITimeoutError("x"))
    outs = [run_generate(client, log=rows.append, zip_code="75212", alert_id=i) for i in (7, 8, 9)]
    assert len(rows) == 3
    for row, out, alert_id in zip(rows, outs, (7, 8, 9)):
        assert set(row) == set(M.LOG_COLUMNS)
        assert row["zip"] == "75212" and row["alert_id"] == alert_id
        assert (row["level"], row["kind"]) == ("orange", "forecast")
        assert row["inputs"] == {"place": WD, "level": "orange", "kind": "forecast",
                                 "trend": M.trend_phrase("forecast", "orange", [20.0, 28.0], 0.43)}
        assert (row["passed"], row["reasons"], row["used"]) == (out["passed"], out["reasons"], out["used"])
        assert (row["raw_output"], row["en"], row["es"], row["model"]) == (out["raw"], out["en"], out["es"], out["model"])
    assert [r["used"] for r in rows] == ["ai", "template", "template"]
    assert [r["reasons"] for r in rows] == [[], ["invalid_json"], ["api_error:APITimeoutError"]]


def test_log_also_gets_the_no_key_attempt():
    rows = []
    run_generate(None, log=rows.append, zip_code="75212")
    assert len(rows) == 1 and rows[0]["reasons"] == ["no_api_key"] and rows[0]["raw_output"] is None


def test_a_failing_log_does_not_stop_the_message(capsys):
    def broken_log(row):
        raise RuntimeError("database is down")
    out = run_generate(FakeClient(GOOD["forecast"]), log=broken_log)
    assert out["used"] == "ai"
    assert "could not log" in capsys.readouterr().err


def test_readability_dictionary_helpers(monkeypatch):
    import nltk
    monkeypatch.undo()                      # the real helpers, with nltk under our control
    monkeypatch.setattr(M, "_CMUDICT_OK", False)
    monkeypatch.setattr(M, "_CMUDICT_TRIED", False)
    installed, downloads = [], []

    def find(resource):
        if not installed:
            raise LookupError(resource)
        return "/fake/cmudict"

    def download(name, **kwargs):
        downloads.append(name)
        installed.append(name)

    monkeypatch.setattr(nltk.data, "find", find)
    monkeypatch.setattr(nltk, "download", download)
    assert M.cmudict_available() is False and downloads == []
    with pytest.raises(M.ReadabilityUnavailable):
        M.fk_grade("Some text.")
    assert M.ensure_cmudict() is True and downloads == ["cmudict"]
    assert M.cmudict_available() is True


def test_ensure_cmudict_tries_the_download_once(monkeypatch):
    import nltk
    monkeypatch.undo()
    monkeypatch.setattr(M, "_CMUDICT_OK", False)
    monkeypatch.setattr(M, "_CMUDICT_TRIED", False)
    calls = []
    monkeypatch.setattr(nltk.data, "find", lambda resource: (_ for _ in ()).throw(LookupError(resource)))
    monkeypatch.setattr(nltk, "download", lambda name, **kw: calls.append(name))
    assert M.ensure_cmudict() is False and M.ensure_cmudict() is False
    assert calls == ["cmudict"]
    assert M.ensure_cmudict(force=True) is False and calls == ["cmudict", "cmudict"]


# ── The message test runner ──────────────────────────────────────────────────
def make_case(i, kind, level, prob=0.43, since="2026-07-04T21:00"):
    return {"zip": "75212", "place": WD, "place_es": WD, "level": level, "kind": kind,
            "prob": prob if kind == "forecast" else None, "nowcast_recent": [20.0, 25.0, 31.0 + i],
            "since_local": since if kind == "improving" else None, "source": {"case": i}}


def sample_cases():
    cases = [make_case(i, "forecast", "orange") for i in range(10)]
    cases += [make_case(10 + i, "sensor_first", "red") for i in range(2)]
    cases += [make_case(20 + i, "improving", "improving") for i in range(3)]
    return cases


def test_pick_cases_is_a_balanced_deterministic_mix():
    cases = sample_cases()
    picked = MT.pick_cases(cases, 9, seed=42)
    assert picked == MT.pick_cases(cases, 9, seed=42)
    kinds = [c["kind"] for c in picked]
    assert (kinds.count("forecast"), kinds.count("sensor_first"), kinds.count("improving")) == (4, 2, 3)
    assert len({json.dumps(c, sort_keys=True) for c in picked}) == 9           # no repeats while cases last


def test_pick_cases_reuses_cases_when_n_is_larger():
    picked = MT.pick_cases(sample_cases(), 40, seed=42)
    assert len(picked) == 40
    assert MT.pick_cases([], 5) == [] and MT.pick_cases(sample_cases(), 0) == []


def test_load_cases_skips_unusable_cases(tmp_path):
    good = make_case(0, "forecast", "orange")
    bad = [{**good, "prob": None}, {**good, "kind": "weekly"}, {**good, "place_es": ""},
           {**make_case(1, "improving", "improving"), "since_local": None}, "text"]
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([good] + bad), encoding="utf-8")
    usable, notes = MT.load_cases(path)
    assert usable == [good] and len(notes) == 5


def evaluate_doc(cases):
    """The cases file in the shape `python -m alerts.evaluate` writes it."""
    return {"written_by": "python -m alerts.evaluate", "cases": cases, "unique_cases": len(cases),
            "by_kind_level": {}, "note": "real test-period alerts"}


def evaluate_cases():
    """Cases as alerts/evaluate.py builds them: improving notes keep the alert's
    level, sensor-first alerts may have no probability, NowCasts may be null."""
    src = {"sensor_index": 1234, "time_utc": "2026-07-04T23:00:00Z"}
    return [
        {"zip": "75212", "place": WD, "place_es": WD, "level": "orange", "kind": "forecast", "prob": 0.62,
         "nowcast_recent": [18.2, None, 24.9, 30.1], "since_local": None, "source": src},
        {"zip": "75201", "place": "ZIP 75201", "place_es": "el código postal 75201", "level": "red",
         "kind": "sensor_first", "prob": None, "nowcast_recent": [40.0, 51.3, 58.8], "since_local": None,
         "source": src},
        {"zip": "75212", "place": WD, "place_es": WD, "level": "red", "kind": "improving", "prob": None,
         "nowcast_recent": [40.1, 33.0, 29.4, 27.5], "since_local": "2026-07-05T02:00", "source": src},
    ]


def test_load_cases_reads_the_file_evaluate_writes(tmp_path):
    cases = evaluate_cases()
    no_prob = {**cases[0], "prob": None}                    # evaluate writes null for a missing probability
    path = tmp_path / "message_cases.json"
    path.write_text(json.dumps(evaluate_doc(cases + [no_prob]), ensure_ascii=False), encoding="utf-8")
    usable, notes = MT.load_cases(path)
    assert usable == cases
    assert notes == ["case 3: a forecast message needs the calibrated probability (prob)"]


def test_load_cases_rejects_an_object_without_cases(tmp_path, monkeypatch, capsys):
    path = tmp_path / "message_cases.json"
    path.write_text(json.dumps({"written_by": "x", "unique_cases": 0}), encoding="utf-8")
    with pytest.raises(ValueError):
        MT.load_cases(path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setattr(M, "make_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no client")))
    assert MT.main(["--cases", str(path)]) == 2
    assert "Could not read" in capsys.readouterr().err


def test_main_runs_end_to_end_on_the_evaluate_file(tmp_path, monkeypatch, capsys):
    path = tmp_path / "message_cases.json"
    path.write_text(json.dumps(evaluate_doc(evaluate_cases()), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "eval"
    out.mkdir()
    client = ScriptedClient({})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setattr(C, "EVAL", out)
    monkeypatch.setattr(M, "make_client", lambda *a, **k: client)
    monkeypatch.setattr(M, "ensure_cmudict", lambda force=False: True)
    assert MT.main(["--cases", str(path), "--n", "3", "--seed", "7"]) == 0
    summary = json.loads((out / MT.SUMMARY_NAME).read_text(encoding="utf-8"))
    assert (summary["n"], summary["passed"], summary["failed"]) == (3, 3, 0)
    assert sorted(summary["by_kind"]) == ["forecast", "improving", "sensor_first"]
    assert len(client.calls) == 3
    improving = [c for c in client.calls if "kind: improving" in c["messages"][0]["content"]]
    assert len(improving) == 1 and "level: improving" in improving[0]["messages"][0]["content"]
    assert len((out / MT.LOG_NAME).read_text(encoding="utf-8").splitlines()) == 3
    assert not (out / MT.FAILURE_NAME).exists()
    printed = capsys.readouterr().out
    assert "3 of 3 messages the model wrote passed every check" in printed and "API error" not in printed


def test_main_says_so_when_the_model_wrote_nothing(tmp_path, monkeypatch, capsys):
    """A wrong key fails every request: the console says the model wrote
    nothing instead of "0 of 0 ... (pass rate None)", and the exit code is 1."""
    path = tmp_path / "message_cases.json"
    path.write_text(json.dumps(evaluate_doc(evaluate_cases()), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "eval"
    out.mkdir()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setattr(C, "EVAL", out)
    monkeypatch.setattr(M, "make_client", lambda *a, **k: FakeClient(APITimeoutError("x")))
    monkeypatch.setattr(M, "ensure_cmudict", lambda force=False: True)
    assert MT.main(["--cases", str(path), "--n", "3", "--seed", "7"]) == 1
    printed = capsys.readouterr().out
    assert "The model wrote no messages: none of the 3 requests got a reply, so there is no pass count." in printed
    assert "3 of 3 requests failed with an API error" in printed
    assert "0 of 0" not in printed and "None" not in printed
    summary = json.loads((out / MT.SUMMARY_NAME).read_text(encoding="utf-8"))
    assert (summary["model_written"], summary["api_errors"]) == (0, 3)


def test_reason_codes_are_counted_by_prefix():
    assert MT.reason_code("too_long:es:52") == "too_long"
    assert MT.reason_code("banned:en:toxic") == "banned"
    assert MT.reason_code("invalid_json") == "invalid_json"


class ScriptedClient:
    """Good text for the kind named in the prompt, except on the scheduled calls
    (1-based call number -> raw text or exception)."""
    def __init__(self, scheduled):
        self.scheduled = scheduled
        self.messages = self
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.scheduled.get(len(self.calls))
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is None:
            outcome = GOOD[re.search(r"^kind: (\w+)$", kwargs["messages"][0]["content"], re.M).group(1)]
        return Response(outcome)


BAD_FORECAST_EN = "There is a {chance} chance of orange air for {place}, toxic air in 3 hours."
BAD_FORECAST = js(BAD_FORECAST_EN, "Hay un {chance} naranja para " + es_words(47))   # 5 + 47 = 52 words


def test_run_writes_the_summary_the_log_and_one_failure_example(tmp_path):
    cases = sample_cases()
    assert [c["kind"] for c in MT.pick_cases(cases, 6, 42)] == ["forecast", "improving", "sensor_first"] * 2
    bad = BAD_FORECAST
    client = ScriptedClient({4: bad, 5: APITimeoutError("x"), 6: APITimeoutError("x")})
    summary = MT.run(cases, client, n=6, seed=42, out_dir=tmp_path, cases_file="cases.json", quiet=True)

    saved = json.loads((tmp_path / MT.SUMMARY_NAME).read_text(encoding="utf-8"))
    assert saved == summary
    for key in ("n", "passed", "failed", "pass_rate", "reasons", "by_kind", "model", "run_at_utc"):
        assert key in saved
    assert (saved["n"], saved["passed"], saved["failed"], saved["pass_rate"]) == (6, 3, 3, 0.5)
    assert saved["model"] == "claude-haiku-5-5" and saved["used"] == {"ai": 3, "template": 3}
    assert saved["reasons"] == {"api_error": 2, "digits": 1, "too_long": 1, "banned": 1}
    assert saved["reason_details"]["too_long:es:52"] == 1 and saved["api_errors"] == 2
    # the two API errors got no reply, so the model wrote 4 messages and 3 of them passed
    assert (saved["model_written"], saved["model_written_passed"], saved["model_written_pass_rate"]) == (4, 3, 0.75)
    assert saved["no_api_key"] == 0
    assert saved["by_kind"]["forecast"] == {"n": 2, "passed": 1, "failed": 1, "pass_rate": 0.5}
    assert saved["by_kind"]["improving"] == {"n": 2, "passed": 1, "failed": 1, "pass_rate": 0.5}
    assert saved["unique_cases"] == 6 and saved["cases_available"] == 15 and saved["seed"] == 42

    lines = [json.loads(x) for x in (tmp_path / MT.LOG_NAME).read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 6 and [x["i"] for x in lines] == list(range(6))
    assert all(set(M.LOG_COLUMNS) <= set(x) and "source" in x for x in lines)

    example = json.loads((tmp_path / MT.FAILURE_NAME).read_text(encoding="utf-8"))
    assert example["raw_output"] == bad
    assert example["reasons"] == ["digits:en", "too_long:es:52", "banned:en:toxic"]
    assert example["ai_text"]["en"] == BAD_FORECAST_EN
    assert example["ai_text_filled"]["en"] == "There is a 45% chance of orange air for West Dallas, toxic air in 3 hours."
    assert example["template"] == T.fallback("forecast", "orange")
    assert example["template_filled"]["en"] == (
        "Air alert for West Dallas: there is a 45% chance the air reaches orange, Unhealthy for Sensitive "
        "Groups, in the next 3 hours.")
    assert example["case"]["kind"] == "forecast" and example["inputs_sent"]["kind"] == "forecast"


def test_failure_example_prefers_a_reply_that_can_be_shown_filled(tmp_path):
    cases = sample_cases()
    assert [c["kind"] for c in MT.pick_cases(cases, 3, 42)] == ["forecast", "improving", "sensor_first"]
    digits = js("Good news for {place}: the air is better since {since_time}.",
                "Buenas noticias para {place}: el aire está mejor desde las {since_time}, hace 2 horas.")
    client = ScriptedClient({1: "Sure! Here is the alert.", 2: digits})
    MT.run(cases, client, n=3, seed=42, out_dir=tmp_path, quiet=True)
    example = json.loads((tmp_path / MT.FAILURE_NAME).read_text(encoding="utf-8"))
    assert example["raw_output"] == digits and example["reasons"] == ["digits:es"]
    assert example["ai_text_filled"]["en"] == "Good news for West Dallas: the air is better since 9 PM."
    assert example["template_filled"]["en"] == (
        "Air update for West Dallas: the air is improving. It has stayed below orange since 9 PM.")


def test_failure_example_falls_back_to_a_reply_that_did_not_parse(tmp_path):
    client = ScriptedClient({1: "Sure! Here is the alert."})
    MT.run(sample_cases(), client, n=3, seed=42, out_dir=tmp_path, quiet=True)
    example = json.loads((tmp_path / MT.FAILURE_NAME).read_text(encoding="utf-8"))
    assert example["raw_output"] == "Sure! Here is the alert." and example["ai_text"] is None
    assert example["reasons"] == ["invalid_json"] and example["case"]["kind"] == "forecast"


def test_run_without_a_real_failure_writes_no_example(tmp_path):
    client = FakeClient(APITimeoutError("x"))
    summary = MT.run(sample_cases(), client, n=3, out_dir=tmp_path, quiet=True)
    assert summary["passed"] == 0 and summary["reasons"] == {"api_error": 3}
    assert (summary["api_errors"], summary["model_written"], summary["model_written_pass_rate"]) == (3, 0, None)
    assert not (tmp_path / MT.FAILURE_NAME).exists()


def test_run_without_a_key_counts_the_requests_not_sent(tmp_path):
    summary = MT.run(sample_cases(), None, n=3, out_dir=tmp_path, quiet=True)
    assert summary["reasons"] == {"no_api_key": 3} and summary["no_api_key"] == 3 and summary["api_errors"] == 0
    assert summary["model_written"] == 0 and summary["model_written_passed"] == 0


def test_model_wrote_is_false_only_without_a_reply():
    assert MT.model_wrote({"reasons": []}) and MT.model_wrote({"reasons": ["invalid_json"]})
    assert MT.model_wrote({"reasons": ["stop_reason:refusal", "invalid_json"]})
    assert MT.model_wrote({"reasons": ["fk_unavailable"]})
    assert not MT.model_wrote({"reasons": ["api_error:RateLimitError"]})
    assert not MT.model_wrote({"reasons": ["no_api_key"]})


def test_the_report_counts_only_the_messages_the_model_wrote(tmp_path):
    """The summary the runner writes is what alerts/report.py reads."""
    from alerts import report as R
    client = ScriptedClient({1: BAD_FORECAST, 3: APITimeoutError("x"), 5: APITimeoutError("x")})   # call 1: a forecast
    MT.run(sample_cases(), client, n=6, seed=42, out_dir=tmp_path, quiet=True)
    lines = R.message_test_lines(json.loads((tmp_path / MT.SUMMARY_NAME).read_text(encoding="utf-8")))
    assert lines[0].startswith("- Message test: **3 of 4** messages that the model wrote passed every check (75%); "
                               "failure reasons")
    assert "digits 1, too_long 1, banned 1" in lines[0] and "api_error" not in lines[0]
    assert lines[1] == ("  - API errors: **2** of the 6 requests failed before the model wrote anything "
                        "(APITimeoutError 2); those alerts used the fixed template and are not in the pass count.")
    assert lines[2] == ("  > Sentence: \"Of 4 alert messages Claude wrote for real test-period alerts, 3 (75%) "
                        "passed every automatic check; a fixed template replaced the 1 that failed.\"")


def test_main_without_a_key_exits_2_and_says_why(monkeypatch, capsys):
    def must_not_run(*args, **kwargs):
        raise AssertionError("nothing may run without a key")
    monkeypatch.setattr(MT, "run", must_not_run)
    assert MT.main(["--n", "5"]) == 2
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err


def test_main_without_a_cases_file_exits_2(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-real-key")
    monkeypatch.setattr(M, "make_client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no client")))
    assert MT.main(["--cases", str(tmp_path / "missing.json")]) == 2
    assert "No cases file" in capsys.readouterr().err
