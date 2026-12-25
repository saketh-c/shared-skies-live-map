"""The alert email and the two sign-up emails, the confirmation and the "already signed up" notice
(alerts/email_render.py)."""
import re
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path

import pytest

from alerts import aqi
from alerts import email_render as R
from alerts import templates as T

UNSUB = ONE_CLICK = "https://api.example/api/alerts/unsubscribe/one-click?token=UnsubToken_0123456789-abc"
CONFIRM = "https://api.example/api/alerts/confirm?token=ConfirmToken_0123456789-xyz"
TAB = "https://site.example/?tab=alerts&zip=75212"
TAB_ES = TAB + "&lang=es"
PLACE = {"en": "West Dallas", "es": "West Dallas"}
ZIP_PLACE = {"en": "ZIP 75052", "es": "el código postal 75052"}
STATUS = {"nowcast": 28.4, "aqi": 86, "category": "moderate", "category_name": "Moderate", "color": "#FFFF00"}
AT_2PM = datetime(2026, 12, 24, 14)
OFFICIAL = [("good", "#00E400", "Good", "Buena"),
            ("moderate", "#FFFF00", "Moderate", "Moderada"),
            ("usg", "#FF7E00", "Unhealthy for Sensitive Groups", "Insalubre para grupos sensibles"),
            ("unhealthy", "#FF0000", "Unhealthy", "Insalubre"),
            ("very_unhealthy", "#8F3F97", "Very Unhealthy", "Muy insalubre"),
            ("hazardous", "#7E0023", "Hazardous", "Peligrosa")]
COLOR = {key: color for key, color, _, _ in OFFICIAL}
NOW = {"orange": {"nowcast": 41.0, "aqi": 115}, "red": {"nowcast": 61.0, "aqi": 154},
       "purple": {"nowcast": 152.0, "aqi": 226}, "hazardous": {"nowcast": 240.0, "aqi": 312}}
CASES = [("forecast", "orange"), ("sensor_first", "orange"), ("sensor_first", "red"), ("sensor_first", "purple"),
         ("improving", "orange"), ("improving", "red"), ("improving", "purple")]


@pytest.fixture(autouse=True)
def urls(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://site.example")
    monkeypatch.setenv("ALERTS_API_BASE_URL", "https://api.example")


def core_for(kind="forecast", level="orange", place=PLACE):
    t = T.fallback(kind, level)
    values = {"chance": "40%", "hours": 3}
    return {"en": T.fill(t["en"], {**values, "place": place["en"], "since_time": "1 PM"}, "en"),
            "es": T.fill(t["es"], {**values, "place": place["es"], "since_time": "1 p. m."}, "es")}


def render(language="both", kind="forecast", level="orange", *, core=None, place=PLACE, label="Home", distance_km=7.93,
           status="by level", unsubscribe_url=UNSUB, one_click_url=ONE_CLICK, as_of=AT_2PM, chance=0.41, ai=True, **kw):
    if status == "by level":
        status = NOW[level] if kind == "sensor_first" else STATUS
    return R.alert_email(language, kind, level, core or core_for(kind, level, place), place, label, "75212",
                         distance_km, status, unsubscribe_url, one_click_url, as_of=as_of,
                         until=as_of + timedelta(hours=3), chance=chance, ai=ai, **kw)


def visible(html: str) -> str:
    """The words a reader sees, in order, one space between them."""
    body = html[html.index('<div role="article"'):]
    body = re.sub(r"<!--.*?-->", " ", body, flags=re.S)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", body)).split())


def preheader(html: str) -> str:
    return unescape(re.search(r'mso-hide:all;[^>]*>(.*?)</div>', html).group(1))


def in_order(haystack: str, needles: list) -> bool:
    pos = 0
    for n in needles:
        i = haystack.find(n, pos)
        if i < 0:
            return False
        pos = i + len(n)
    return True


# ── What an alert says ───────────────────────────────────────────────────────
def test_a_forecast_from_top_to_bottom():
    subject, html, text, _ = render("en")
    assert subject == "West Dallas: 40% chance of orange air by 5 PM"
    assert text == (
        "Air alert for West Dallas (Home)\n40% chance the air becomes unhealthy for sensitive groups by 5 PM\n"
        "Air at 2 PM: Moderate\nPossible by 5 PM: orange\n\n"
        f"Going out? Check the air: {TAB}\n\n"
        "If it turns orange\n"
        "- Sensitive groups: shorter, easier activity outside, more breaks. Coughing? Slow down. This includes "
        "children, teens, older adults, pregnant women, outdoor workers, minority populations, and people with heart "
        "or lung disease.\n"
        "- Asthma: follow your action plan, keep quick relief medicine handy.\n"
        "- Heart disease: palpitations, shortness of breath or unusual tiredness? Call your doctor.\n"
        "- Trouble breathing? Call 911.\n\n"
        "Air alert for West Dallas: there is a 40% chance the air reaches orange, Unhealthy for Sensitive Groups, "
        "in the next 3 hours.\n"
        "Closest sensor: 5 miles away, so your air may differ. Written with AI, checked by our code.\n\n"
        "Shared Skies Alerts. Not a medical service. Does not replace AirNow or your doctor.\n\n"
        f"EPA's health advice: {T.GUIDE_URL['en']}\nUnsubscribe: {UNSUB}\n")


def test_bad_air_now_in_spanish_from_top_to_bottom():
    subject, _, text, _ = render("es", "sensor_first", "red", place=ZIP_PLACE)
    assert subject == "C.P. 75052: aire en nivel rojo ahora (2 p. m.)"
    assert text.startswith(
        "Alerta del aire para el código postal 75052 (Casa)\nEl aire es insalubre ahora\nNivel rojo, el 4 de 6. ICA 154 a las 2 p. m.\n\n"
        "Qué hacer\n- Personas con mayor riesgo: eviten las actividades largas o intensas afuera. Consideren hacerlas "
        "en otro momento o adentro. Esto incluye a niños, adolescentes, adultos mayores,")
    assert (f"- ¿Dificultad para respirar? Llame al 911.\n\nVea cómo está el aire ahora: {TAB_ES}\n\n"
            "Alerta del aire para el código postal 75052: un sensor cercano muestra que la calidad del aire está ahora "
            "en el nivel rojo, Insalubre.\n"
            "Sensor más cercano: a 5 millas, así que su aire puede ser diferente. Escrito con IA, revisado por nuestro "
            "sistema.\n\nShared Skies Alerts. No es un servicio médico.") in text


@pytest.mark.parametrize("lang", ["en", "es"])
def test_what_to_do_comes_before_the_box_that_says_the_headline_again(lang):
    """On a small phone the first screen ends after about 485 px. The core sentences and the notes repeat
    the headline, so the button or the first line of advice comes above them; only an email about air that
    is fine again starts with them, because there they are the news."""
    for kind, level in CASES:
        _, html, text, _ = render(lang, kind, level)
        w, core = R.WORDS[lang], core_for(kind, level)[lang]
        action = {"forecast": w["check"], "sensor_first": T.ADVICE[lang][level][0][1]}.get(kind)
        order = [core, w["see"]] if kind == "improving" else [action, core]
        assert in_order(text, order) and in_order(visible(html), order), (kind, level)


def test_an_alert_that_is_over():
    subject, _, text, _ = render("en", "improving", "red")
    assert subject == "West Dallas: air alert is over (2 PM)"
    assert text.startswith("Air update for West Dallas (Home)\nThe air alert is over\n\n") and "\n\nAir at 2 PM: Moderate\n\n" in text
    assert "- Most people can be active outside.\n- Unusually sensitive? Take it easier" in text
    assert "Asthma" not in text and "What to do" not in text and "911" in text
    _, _, text, _ = render("en", "improving", status={"nowcast": 7.0, "aqi": 39})
    assert "Air at 2 PM: Good" in text and "- Everyone can be active outside.\n- Trouble breathing?" in text
    _, html, text, _ = render("en", "improving", status=None)         # no reading: no line, the careful advice
    assert "Air at" not in text and "- Most people can be active outside." in text
    assert COLOR["moderate"] not in html and COLOR["good"] not in html


@pytest.mark.parametrize("language", ["en", "es", "both"])
@pytest.mark.parametrize("kind, level", CASES)
def test_html_and_text_say_the_same_in_the_same_order(language, kind, level):
    _, html, text, _ = render(language, kind, level, place=ZIP_PLACE)
    lines = [re.sub(r"^- |: https?://\S+$", "", line) for line in text.splitlines()]
    lines = [line.removeprefix("Shared Skies Alerts. ") for line in lines if line and line != R.TEXT_RULE]
    assert in_order(visible(html), lines)
    what = {"en": "Air update for ", "es": "Actualización del aire para "} if kind == "improving" else {
        "en": "Air alert for ", "es": "Alerta del aire para "}
    first = {"en": what["en"] + "ZIP 75052 (Home)", "es": what["es"] + "el código postal 75052 (Casa)"}
    starts = {"both": f"En español más abajo {first['en']}"}.get(language) or first[language]
    assert visible(html).startswith(f"Shared Skies Alerts {starts}")


@pytest.mark.parametrize("language", ["en", "es", "both"])
@pytest.mark.parametrize("kind, level", CASES)
def test_the_core_sentences_are_shown_word_for_word(language, kind, level):
    core = {"en": "Exactly these words. 5 of them & more.", "es": "Justo estas palabras. ¿Sí? Sí."}
    _, html, text, _ = render(language, kind, level, core=core)
    for lang in R.languages(language):
        assert core[lang] in text and core[lang] in visible(html)


def test_the_ai_is_named_only_when_it_wrote_the_words():
    for language in ("en", "es", "both"):
        for lang in R.languages(language):
            assert T.AI_NOTE[lang] in visible(render(language)[1])
            assert T.AI_NOTE[lang] not in visible(render(language, ai=False)[1])


def test_the_distance_note_only_beyond_two_km():
    assert "Closest sensor: 5 miles away, so your air may differ." in render("en", distance_km=7.93)[2]
    assert "Sensor más cercano: a 5 millas, así que" in render("es", distance_km=7.93)[2]
    assert "Closest sensor" not in render("en", distance_km=1.4)[2]
    assert "Closest sensor" not in render("en", distance_km=None)[2]


def test_a_missing_number_leaves_its_words_out():
    assert "\nRed, level 4 of 6. AQI 154 at 2 PM\n" in render("en", "sensor_first", "red")[2]
    for status in (None, {}, {"nowcast": None, "aqi": None, "category": None}, {"aqi": float("nan")}):
        assert "The air is unhealthy now\nRed, level 4 of 6\n\n" in render("en", "sensor_first", "red", status=status)[2]
        _, html, text, _ = render("en", status=status)                 # a forecast: no line about the air now
        assert "by 5 PM\nPossible by 5 PM: orange" in text and "Air at" not in visible(html)


@pytest.mark.parametrize("level, en, es", [
    ("orange", "The air is unhealthy for sensitive groups now\nOrange, level 3 of 6. AQI 115 at 2 PM",
     "El aire es insalubre para grupos sensibles ahora\nNivel naranja, el 3 de 6. ICA 115 a las 2 p. m."),
    ("red", "The air is unhealthy now\nRed, level 4 of 6. AQI 154 at 2 PM",
     "El aire es insalubre ahora\nNivel rojo, el 4 de 6. ICA 154 a las 2 p. m."),
    ("purple", "The air is very unhealthy now\nPurple, level 5 of 6. AQI 226 at 2 PM",
     "El aire es muy insalubre ahora\nNivel morado, el 5 de 6. ICA 226 a las 2 p. m."),
])
def test_the_headline_says_what_the_air_is_and_the_line_below_its_colour(level, en, es):
    """Someone who has never heard of the AQI reads what it means first."""
    assert f"\n{en}\n\n" in render("en", "sensor_first", level)[2]
    assert f"\n{es}\n\n" in render("es", "sensor_first", level)[2]


def test_the_label_names_the_place_and_other_says_nothing():
    assert render("en", label="School")[2].startswith("Air alert for West Dallas (School)\n")
    assert render("es", label="School")[2].startswith("Alerta del aire para West Dallas (Escuela)\n")
    both = render("both", label="School")[2]
    assert "Air alert for West Dallas (School)\n" in both and "Alerta del aire para West Dallas (Escuela)\n" in both
    for label in (None, "Other"):
        assert render("en", label=label)[2].startswith("Air alert for West Dallas\n")


def test_going_inside_when_it_is_hot():
    """EPA's note for red and worse, shown in the hot months only: with no air conditioner, staying
    inside can be dangerous."""
    def heat(month, level):
        return "Hot inside?" in render("en", "sensor_first", level, as_of=datetime(2026, month, 10, 14))[2]
    assert [m for m in range(1, 13) if heat(m, "red")] == list(T.HEAT_MONTHS) == [5, 6, 7, 8, 9]
    assert heat(7, "purple") and not heat(7, "orange")
    assert "Hot inside?" not in render("en", as_of=datetime(2026, 7, 10, 14))[2]


def test_hazardous_air_is_not_called_very_unhealthy():
    subject, html, text, _ = render("en", "sensor_first", "purple", status=NOW["hazardous"])
    assert subject == "West Dallas: hazardous air now (2 PM)"
    assert "The air is hazardous now\nThe highest level. AQI 312 at 2 PM\n" in text
    assert ("- Everyone: avoid all physical activity outside.\n- Most at risk: stay inside and keep activity low. Run an "
            "air cleaner if you have one. No candles or smoking inside. This includes children,") in text
    assert preheader(html) == "Everyone: avoid all physical activity outside."       # the subject says "hazardous"
    assert COLOR["hazardous"] in html and COLOR["very_unhealthy"] not in html
    assert "Very Unhealthy" not in text.replace(core_for("sensor_first", "purple")["en"], "")
    subject, _, text, _ = render("es", "sensor_first", "purple", status=NOW["hazardous"])
    assert subject == "West Dallas: aire peligroso ahora (2 p. m.)"
    assert "El aire es peligroso ahora\nEl nivel más alto. ICA 312 a las 2 p. m.\n" in text
    _, html, _, _ = render("both", "sensor_first", "purple", status=NOW["hazardous"])
    assert preheader(html) == "El aire es peligroso ahora. Todos: eviten toda actividad física afuera."


def test_a_forecast_never_sounds_certain():
    """An alert goes out from a chance of 14% on, and most forecasts are for less than an even
    chance: no word may promise orange air."""
    promise = re.compile(r"\b(will|likely|expected|expect|soon|probable|probablemente|será|llegará|estará)\b", re.I)
    for language in ("en", "es", "both"):
        for chance in (0.14, 0.41, 0.8):
            subject, html, _, _ = render(language, chance=chance)
            assert promise.findall(f"{subject} {preheader(html)} {visible(html)}") == []


# ── Both languages ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("kind, level", CASES)
def test_both_languages_are_the_english_email_and_below_it_the_spanish_one(kind, level):
    """The whole English email, a band that says "Español", then the whole Spanish email, with the same bar
    or frame, button and links. Nothing mixes the two languages."""
    def rows(html):
        return html[html.index("</table></td></tr>") + 18:html.index("</table><!--[if mso]></td>")]
    subject, html, text, _ = render("both", kind, level, place=ZIP_PLACE)
    (subject_en, html_en, text_en, _), (_, html_es, text_es, _) = (render(x, kind, level, place=ZIP_PLACE) for x in ("en", "es"))
    assert subject == subject_en
    assert rows(html) == rows(html_en) + R._language_row("es") + rows(html_es)
    assert text == f"En español más abajo\n\n{text_en}\n{R.TEXT_RULE}\nEspañol\n{R.TEXT_RULE}\n\n{text_es}"
    assert visible(html).count("Español") == 1 and "English" not in visible(html)


def test_one_language_has_only_that_language():
    _, html_en, text_en, _ = render("en")
    _, html_es, text_es, _ = render("es")
    for body in (visible(html_en), text_en):
        assert not re.search(r"[áéíóúñ¿]", body) and "English" not in body
    for body in (visible(html_es), text_es):
        assert not re.search(r"\b(the|air|your|Unsubscribe|Español)\b", re.sub(r"https?://\S+", "", body))
    assert html_en.startswith('<!DOCTYPE html><html lang="en"') and html_es.startswith('<!DOCTYPE html><html lang="es"')


def test_unknown_language_is_an_error():
    with pytest.raises(ValueError):
        render("fr")
    assert R.languages("both") == ("en", "es") and R.languages("es") == ("es",)


# ── Subject, inbox preview and clock times ───────────────────────────────────
@pytest.mark.parametrize("language, kind, level, expected", [
    ("en", "forecast", "orange", "ZIP 75052: 40% chance of orange air by 5 PM"),
    ("es", "forecast", "orange", "C.P. 75052: posible aire naranja (40%) antes de las 5 p. m."),
    ("both", "forecast", "orange", "ZIP 75052: 40% chance of orange air by 5 PM"),
    ("en", "sensor_first", "orange", "ZIP 75052: orange air now (2 PM)"),
    ("es", "sensor_first", "purple", "C.P. 75052: aire en nivel morado ahora (2 p. m.)"),
    ("both", "sensor_first", "red", "ZIP 75052: red air now (2 PM)"),
    ("en", "improving", "purple", "ZIP 75052: air alert is over (2 PM)"),
    ("es", "improving", "orange", "C.P. 75052: terminó la alerta del aire (2 p. m.)"),
])
def test_subjects(language, kind, level, expected):
    subject, html, _, _ = render(language, kind, level, place=ZIP_PLACE)
    assert subject == expected and f"<title>{expected}</title>" in html


def test_the_subject_starts_with_what_matters():
    """A phone shows about 32 to 40 characters: the place, the level and the chance are in the first 32."""
    for kind, level in CASES:
        for language in ("en", "es"):
            start = render(language, kind, level, place=ZIP_PLACE)[0][:32]
            assert "75052" in start
            if kind == "improving":
                assert ("over" if language == "en" else "terminó") in start
            else:
                assert R.COLOR_WORDS[level][language][:3] in start or "40% chance" in start


@pytest.mark.parametrize("language, kw, expected", [
    ("en", {}, "60% chance it stays below orange. Check the air before you go out."),
    ("en", {"chance": 0.6}, "Unhealthy for Sensitive Groups. Check the air before you go out."),
    ("es", {}, "40% de probabilidad antes de las 5 p. m. Insalubre para grupos sensibles."),
    ("es", {"chance": 0.6}, "60% de probabilidad antes de las 5 p. m. Insalubre para grupos sensibles."),
    ("both", {}, "Posible aire naranja (40%) antes de las 5 p. m. Insalubre para grupos sensibles."),
    ("en", {"kind": "sensor_first", "level": "red"}, "Unhealthy. Most at risk: avoid long or intense activity outside."),
    ("both", {"kind": "sensor_first"}, "El aire es insalubre para grupos sensibles ahora. Actividades más cortas y "
                                       "ligeras afuera, más descansos."),
    ("both", {"kind": "sensor_first", "level": "red"}, "El aire es insalubre ahora. Personas con mayor riesgo: eviten las "
                                                       "actividades largas o intensas afuera."),
])
def test_the_inbox_preview_adds_what_the_subject_leaves_out(language, kw, expected):
    assert preheader(render(language, **kw)[1]) == expected


def test_the_start_of_the_inbox_line_never_gives_the_opposite_chance():
    """A phone cuts the subject and the preview after 32 to 41 characters. In Spanish the subject's chance
    may be cut off, so a preview that started with the chance of NOT reaching orange (75% for a 25%
    forecast) read as the chance of orange air."""
    for language in ("en", "es", "both"):
        for chance in (0.14, 0.25, 0.4):
            subject, html, _, _ = render(language, chance=chance, place=ZIP_PLACE)
            pct = T.format_chance(chance)
            for cut in range(32, 42):
                shown = preheader(html)[:cut]
                assert re.findall(r"\d+%", shown) in ([], [pct]) or "stays below" in shown, (language, chance, cut)
            assert pct in preheader(html)[:41] or pct in subject[:32]


@pytest.mark.parametrize("hour, en, es", [
    (9, "by noon", "antes del mediodía"), (10, "by 1 PM", "antes de la 1 p. m."),
    (14, "by 5 PM", "antes de las 5 p. m."), (21, "by midnight", "antes de la medianoche"),
    (22, "by 1 AM", "antes de la 1 a. m."),
])
def test_the_forecast_window_ends_at_a_clock_time(hour, en, es):
    """Someone may read the email hours later: "in the next 3 hours" would then be wrong."""
    _, _, text, _ = render("both", as_of=datetime(2026, 12, 24, hour))
    assert f"unhealthy for sensitive groups {en}\n" in text and f"insalubre para grupos sensibles {es}\n" in text
    assert f"Possible {en}: orange" in text and f"Posible {es}: nivel naranja" in text
    spanish = render("es", as_of=datetime(2026, 12, 24, hour))[0]
    assert spanish == f"West Dallas: posible aire naranja (40%) {es}"


@pytest.mark.parametrize("hour, en, es", [(12, "at noon", "al mediodía"), (13, "at 1 PM", "a la 1 p. m."),
                                          (0, "at midnight", "a la medianoche"), (17, "at 5 PM", "a las 5 p. m.")])
def test_the_reading_has_a_clock_time(hour, en, es):
    _, _, text, _ = render("both", "sensor_first", "red", as_of=datetime(2026, 12, 24, hour))
    assert f"AQI 154 {en}\n" in text and f"ICA 154 {es}\n" in text


# ── Colours ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("chance, pct", [(0.14, 15), (0.41, 40), (0.5, 50), (0.97, 95), (0.0, 5)])
def test_the_bar_is_as_long_as_the_chance(chance, pct):
    _, html, text, _ = render("en", chance=chance)
    assert f"\n{pct}% chance the air becomes" in text
    cells = re.findall(r'<td width="(\d+)%" height="18" bgcolor="(#[0-9A-Fa-f]{6})"', html)
    assert cells == [(str(pct), COLOR["usg"]), (str(100 - pct), "#ffffff")]


@pytest.mark.parametrize("level, key", [("orange", "usg"), ("red", "unhealthy"), ("purple", "very_unhealthy")])
def test_bad_air_now_is_framed_in_the_official_colour(level, key):
    _, html, _, _ = render("both", "sensor_first", level)
    assert html.count(f'bgcolor="{COLOR[key]}"') == 2                              # once per language
    assert [c for k, c in COLOR.items() if k != key and c in html] == []


@pytest.mark.parametrize("language", ["en", "both"])
@pytest.mark.parametrize("kind, level", CASES)
def test_no_words_stand_on_a_level_colour(language, kind, level):
    """A mail program's dark mode may change the colour and not the words, or the other way round."""
    _, html, _, _ = render(language, kind, level)
    levels = {c.lower() for c in COLOR.values()}
    assert not re.search(r"(?<!background-)color:(?:%s)" % "|".join(levels), html.lower())
    for color, rest in re.findall(r'<td[^>]*bgcolor="(#[0-9A-Fa-f]{6})"[^>]*>(.{0,40})', html, re.S):
        if color.lower() in levels:
            assert rest.startswith("</td>") or rest.startswith("<table")        # empty, or the white box inside the frame


def test_categories_match_alerts_aqi():
    assert [row[0] for row in R.CATEGORIES] == list(aqi.CATEGORY_KEYS)
    assert [row[2] for row in R.CATEGORIES] == [bp[5] for bp in aqi.BREAKPOINTS]
    assert [row[1] for row in R.CATEGORIES][:-1] == [bp[1] for bp in aqi.BREAKPOINTS][:-1]
    assert [(r[0], r[2], r[3], r[4]) for r in R.CATEGORIES] == OFFICIAL
    for tenth in range(0, 4000):
        x = tenth / 10 + 0.03
        assert R.category_index({"nowcast": x}) == aqi.CATEGORY_KEYS.index(aqi.category(x)["key"]), x


def test_category_index_edge_cases():
    assert R.category_index(None) is None
    assert R.category_index({}) is None
    assert R.category_index({"category": {"key": "usg"}}) == 2
    assert R.category_index({"key": "unhealthy", "name": "Unhealthy"}) == 3          # alerts.aqi.category()'s shape
    assert R.category_index({"nowcast": float("nan")}) is None
    assert R.category_index({"nowcast": True}) is None
    assert R.category_index({"nowcast": -3.0}) == 0


# ── Links and headers ────────────────────────────────────────────────────────
@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_the_links_are_the_alerts_tab_epas_guide_and_unsubscribe(language):
    """The Spanish button opens the site in Spanish."""
    _, html, _, _ = render(language)
    links = {"en": [TAB, T.GUIDE_URL["en"], UNSUB], "es": [TAB_ES, T.GUIDE_URL["es"], UNSUB]}
    assert [unescape(url) for url in re.findall(r'href="([^"]*)"', html)] == [
        url for lang in R.languages(language) for url in links[lang]]
    _, html, text, _ = render(language, alerts_url="https://x.example/a")
    assert 'href="https://x.example/a"' in html and "https://x.example/a" in text and TAB not in text


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_every_unsubscribe_address_is_one_where_opening_deletes_nothing(language):
    """Anti-spam software opens the links in an email on its own. one_click_url_for's address deletes
    only on a POST: what a mail program's own button sends (RFC 8058), or the button on its page."""
    _, html, text, headers = render(language)
    assert headers.pop("X-Entity-Ref-ID")
    assert headers == {"List-Unsubscribe": f"<{ONE_CLICK}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    assert R.one_click_url_for("UnsubToken_0123456789-abc") == ONE_CLICK
    assert text.count(ONE_CLICK) == html.count(f'href="{ONE_CLICK}"') == len(R.languages(language))


def test_without_a_one_click_address_an_email_has_no_list_unsubscribe_headers():
    """A --force-test-alert sample for an inbox with no confirmed subscription has nothing to
    unsubscribe: its link leads to the Alerts tab and it has no List-Unsubscribe headers."""
    _, _, text, headers = render("en", unsubscribe_url=TAB, one_click_url=None)
    assert set(headers) == {"X-Entity-Ref-ID"} and f"Unsubscribe: {TAB}" in text
    assert R.unsubscribe_headers(None) == {} and R.unsubscribe_headers("") == {}


def test_every_email_has_its_own_reference():
    """Gmail groups emails that look alike and folds away the lines they share, 911 included. The
    reference is random: it says nothing about the subscriber."""
    refs = [render("en")[3]["X-Entity-Ref-ID"] for _ in range(5)]
    refs += [R.confirmation_email("en", ZIPS, CONFIRM, ONE_CLICK)[3]["X-Entity-Ref-ID"],
             R.already_signed_up_email("en", ZIPS, ONE_CLICK)[3]["X-Entity-Ref-ID"]]
    assert len(set(refs)) == len(refs)
    assert all(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", r) for r in refs)


# ── Escaping and markup ──────────────────────────────────────────────────────
def test_every_inserted_value_is_escaped():
    evil = {"en": 'Air alert for <b>"X" & Y</b> <img src=x onerror=alert(1)>',
            "es": "Alerta <script>alert(1)</script>"}
    for kind, level in CASES:
        _, html, text, _ = render("both", kind, level, core=evil, place={"en": "<i>P</i>", "es": "<i>P</i>"},
                                  label="<script>", unsubscribe_url=UNSUB + '"><script>', alerts_url='https://x/"><img>')
        assert "<script" not in html and "<img" not in html and "<i>" not in html and '"X"' not in html
        assert "&lt;img src=x onerror=alert(1)&gt;" in html and "&lt;script&gt;" in html
        assert 'token=UnsubToken_0123456789-abc&quot;&gt;&lt;script&gt;"' in html and 'href="https://x/&quot;&gt;&lt;img&gt;"' in html
        assert "<img src=x onerror=alert(1)>" in text               # plain text stays plain


def every_email():
    for language in ("en", "es", "both"):
        for kind, level in CASES:
            yield render(language, kind, level)
        yield render(language, "sensor_first", "purple", status=NOW["hazardous"], as_of=datetime(2026, 7, 1, 15))
        yield R.confirmation_email(language, ZIPS, CONFIRM, ONE_CLICK)
        yield R.already_signed_up_email(language, ZIPS, ONE_CLICK)


def test_the_markup_follows_the_rules_that_mail_programs_need():
    for _, html, _, _ in every_email():
        assert html.startswith("<!DOCTYPE html>") and html.endswith("</html>")
        assert not re.search(r"<(style|script|link|img|svg|form|button)\b| class=| id=|url\(", html)
        assert len(html.encode()) < 20_000                                      # Gmail cuts an email at about 102 kB
        assert '<meta name="color-scheme" content="light only">' in html
        # Classic Outlook: every table is only layout, no margin on a table, padding only on a cell or a link.
        for tag in re.findall(r"<table[^>]*>", html):
            assert 'role="presentation" cellpadding="0" cellspacing="0" border="0"' in tag and "margin" not in tag
            assert "padding:" not in tag
        assert html.count("<table") == html.count("</table>") and html.count("<td") == html.count("</td>")
        # Six-digit colours only: some programs do not read the short form or rgb().
        assert re.findall(r"#[0-9A-Fa-f]{3}(?![0-9A-Fa-f])", re.sub(r"&#x?\w+;", "", html)) == [] and "rgb" not in html


def test_no_dash_that_the_style_rules_forbid():
    outputs = [part for email in every_email() for part in email[:3]]
    assert not any("\u2014" in o or "\u2013" in o for o in outputs)
    alerts_dir = Path(R.__file__).resolve().parent
    mine = ["api.py", "db.py", "crypto.py", "emailer.py", "email_render.py", "sql/schema_postgres.sql",
            "tests/test_db.py", "tests/test_crypto.py", "tests/test_emailer.py", "tests/test_email_render.py",
            "tests/test_api.py"]
    for name in mine:
        assert "\u2014" not in (alerts_dir / name).read_text(encoding="utf-8"), name


def test_an_alert_is_short():
    """People asked for less to read. The words a reader sees, the template's long core sentence included."""
    def words(language, kind, level):
        return len(visible(render(language, kind, level, place=ZIP_PLACE)[1]).split())
    for kind, level, en, both in (("forecast", "orange", 152, 365), ("sensor_first", "purple", 175, 420),
                                  ("improving", "orange", 110, 260)):
        assert words("en", kind, level) <= en and words("both", kind, level) <= both, (kind, level)


# ── The confirmation email ───────────────────────────────────────────────────
ZIPS = [{"zip": "75212", "label": "Home"}, {"zip": "75216", "label": None}, {"zip": "75001", "label": "Other"}]


def test_confirmation_email_english():
    subject, html, text, headers = R.confirmation_email("en", ZIPS, CONFIRM, ONE_CLICK)
    assert subject == "Confirm your air alerts"
    assert text == (
        "Shared Skies Alerts\n\nConfirm your air alerts\n\nOne last step to get air alerts for:\n"
        f"- ZIP 75212 (Home)\n- ZIP 75216\n- ZIP 75001\n\nConfirm my alerts: {CONFIRM}\n\n"
        "Didn't sign up? Ignore this email. We delete unconfirmed sign-ups after 7 days.\n\n"
        "We keep your email address, your alert choices and which alerts we send you.\n")
    assert re.findall(r'href="([^"]*)"', html) == [CONFIRM]
    assert headers["List-Unsubscribe"] == f"<{ONE_CLICK}>"


def test_confirmation_email_spanish():
    subject, html, text, _ = R.confirmation_email("es", ZIPS, CONFIRM, ONE_CLICK)
    assert subject == "Confirme sus alertas del aire"
    assert "- Código postal 75212 (Casa)\n- Código postal 75216\n- Código postal 75001\n" in text
    assert f"Confirmar mis alertas: {CONFIRM}" in text
    assert "¿No se inscribió? Ignore este correo. Borramos las inscripciones sin confirmar después de 7 días." in text
    assert "Guardamos su correo electrónico, sus opciones de alerta y qué alertas le enviamos." in text
    assert html.startswith('<!DOCTYPE html><html lang="es"')


@pytest.mark.parametrize("make", [
    lambda language: R.confirmation_email(language, ZIPS, CONFIRM, ONE_CLICK),
    lambda language: R.already_signed_up_email(language, ZIPS, ONE_CLICK),
], ids=["confirmation", "notice"])
@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_the_sign_up_emails_say_the_same_in_html_and_text(make, language):
    _, html, text, _ = make(language)
    lines = [re.sub(r"^(- |\d\. )|: https?://\S+$", "", line) for line in text.splitlines()]
    assert in_order(visible(html), [line for line in lines if line and line != R.TEXT_RULE])
    assert not any(color in html for color in COLOR.values())          # no level colour: there is no reading


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_confirmation_email_has_no_visible_unsubscribe_link(language):
    """Nothing is on yet, and a sign-up that is never confirmed is deleted. The address is only in the
    List-Unsubscribe headers."""
    _, html, text, headers = R.confirmation_email(language, ZIPS, CONFIRM, ONE_CLICK)
    for body in (html, text):
        assert "UnsubToken" not in body and "/unsubscribe" not in body
    assert headers["List-Unsubscribe"] == f"<{ONE_CLICK}>"
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_confirmation_email_both():
    subject, html, text, _ = R.confirmation_email("both", ZIPS, CONFIRM, ONE_CLICK)
    assert subject == "Confirm your air alerts / Confirme sus alertas del aire"
    order = ["One last step", "ZIP 75212 (Home)", "Confirm my alerts", "Falta un paso", "Código postal 75212 (Casa)",
             "Confirmar mis alertas"]
    assert in_order(text, order) and in_order(visible(html), order)
    assert text.count(R.TEXT_RULE) == 1
    # The subject starts in English, so the inbox preview is in Spanish.
    assert preheader(html).startswith("Falta un paso para recibir alertas del aire para: Código postal 75212 (Casa)")


def test_confirmation_email_accepts_plain_zip_lists_and_escapes():
    _, _, text, _ = R.confirmation_email("en", ["75212", ("75216", "Work")], CONFIRM, ONE_CLICK)
    assert "- ZIP 75212\n- ZIP 75216 (Work)" in text
    _, html, _, _ = R.confirmation_email("en", [{"zip": "<i>75212</i>", "label": "<i>"}], CONFIRM, ONE_CLICK)
    assert "<i>" not in html and "&lt;i&gt;75212&lt;/i&gt; (&lt;i&gt;)" in html


# ── The "already signed up" notice ───────────────────────────────────────────
# A sign-up with an address that is already confirmed changes nothing; the address gets this notice
# instead, with the subscription's stored choices (the API passes those, never the new sign-up's).
def test_already_signed_up_email_english():
    subject, html, text, headers = R.already_signed_up_email("en", ZIPS, ONE_CLICK)
    assert subject == "You are already signed up for air alerts"
    assert text == (
        "Shared Skies Alerts\n\nYou are already signed up for air alerts\n\nYour air alerts are on for:\n"
        "- ZIP 75212 (Home)\n- ZIP 75216\n- ZIP 75001\n\n"
        "Someone, maybe you, signed up again with this address. Nothing was changed.\n\n"
        "Not you? Ignore this email.\n\n"
        f"To change your ZIP codes, language or alert level:\n1. Unsubscribe: {ONE_CLICK}\n2. Sign up again: {TAB}\n")
    assert headers["List-Unsubscribe"] == f"<{ONE_CLICK}>"
    assert html.startswith('<!DOCTYPE html><html lang="en"') and f"<title>{subject}</title>" in html


def test_already_signed_up_email_spanish_and_both():
    subject, _, text, _ = R.already_signed_up_email("es", ZIPS, ONE_CLICK)
    assert subject == "Su correo ya está inscrito en las alertas del aire"
    assert "Sus alertas del aire están activas para:\n- Código postal 75212 (Casa)\n- Código postal 75216\n" in text
    assert f"1. Cancele la suscripción: {ONE_CLICK}\n2. Vuelva a inscribirse: {TAB_ES}" in text
    both, html, text_both, _ = R.already_signed_up_email("both", ZIPS, ONE_CLICK)
    assert both == f"You are already signed up for air alerts / {subject}"
    assert in_order(text_both, ["Not you?", R.TEXT_RULE, "¿No fue usted?"]) and text_both.count(R.TEXT_RULE) == 1
    assert preheader(html).startswith("Su correo ya está inscrito en las alertas del aire. Alguien, tal vez usted,")


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_already_signed_up_email_links_only_where_opening_changes_nothing(language):
    """Anyone can type a subscriber's address into the sign-up form, and a mail scanner may open every
    link: the unsubscribe page deletes only when its button is pressed. There is no confirm link: the
    subscription is already confirmed."""
    _, html, text, _ = R.already_signed_up_email(language, ZIPS, ONE_CLICK)
    links = [url for lang in R.languages(language) for url in (ONE_CLICK, TAB_ES if lang == "es" else TAB)]
    assert [unescape(url) for url in re.findall(r'href="([^"]*)"', html)] == links
    assert re.findall(r"https?://\S+", text) == links


def test_already_signed_up_email_escapes_every_stored_value():
    stored = [{"zip": "<i>75212</i>", "label": '<b onclick="x">Home & "Co"</b>'}]
    _, html, text, headers = R.already_signed_up_email("both", stored, ONE_CLICK + '"><script>')
    assert "<i>" not in html and "<b onclick" not in html and "<script" not in html
    shown = "&lt;i&gt;75212&lt;/i&gt; (&lt;b onclick=&quot;x&quot;&gt;Home &amp; &quot;Co&quot;&lt;/b&gt;)"
    assert html.count(shown) == 2                                          # in each language
    assert html.count('href="https://site.example/?tab=alerts&amp;zip=%3Ci%3E75212%3C/i%3E') == 2
    assert text.count('<i>75212</i> (<b onclick="x">Home & "Co"</b>)') == 2     # plain text stays plain
    assert headers["List-Unsubscribe"] == f"<{ONE_CLICK}\"><script>>"


def test_already_signed_up_email_accepts_the_same_zip_forms_and_needs_a_known_language():
    _, _, text, _ = R.already_signed_up_email("en", ["75212", ("75216", "Work")], ONE_CLICK)
    assert "- ZIP 75212\n- ZIP 75216 (Work)" in text
    assert "Sign up again: https://site.example/?tab=alerts\n" in R.already_signed_up_email("en", [], ONE_CLICK)[2]
    with pytest.raises(ValueError):
        R.already_signed_up_email("fr", ZIPS, ONE_CLICK)


# ── URL helpers ──────────────────────────────────────────────────────────────
def test_url_helpers_follow_the_settings():
    assert R.confirm_url_for("abc_-1") == "https://api.example/api/alerts/confirm?token=abc_-1"
    assert R.one_click_url_for("abc_-1") == "https://api.example/api/alerts/unsubscribe/one-click?token=abc_-1"
    assert R.alerts_tab_url("75212") == "https://site.example/?tab=alerts&zip=75212"
    assert R.alerts_tab_url() == "https://site.example/?tab=alerts"
    assert R.alerts_tab_url("75212", "es") == TAB_ES and R.alerts_tab_url(language="es").endswith("?tab=alerts&lang=es")
    assert R.alerts_tab_url("75212", "both") == R.alerts_tab_url("75212", "en") == TAB      # the browser's own choice


def test_api_links_default_to_the_public_site(monkeypatch):
    monkeypatch.delenv("ALERTS_API_BASE_URL")
    assert R.one_click_url_for("t") == "https://site.example/api/alerts/unsubscribe/one-click?token=t"
