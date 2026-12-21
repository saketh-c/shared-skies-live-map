"""The alert email and the two sign-up emails, the confirmation and the "already signed up" notice
(alerts/email_render.py)."""
import re
from html import escape
from pathlib import Path

import pytest

from alerts import aqi
from alerts import email_render as R
from alerts import templates as T

UNSUB = "https://api.example/api/alerts/unsubscribe?token=UnsubToken_0123456789-abc"
ONE_CLICK = "https://api.example/api/alerts/unsubscribe/one-click?token=UnsubToken_0123456789-abc"
CONFIRM = "https://api.example/api/alerts/confirm?token=ConfirmToken_0123456789-xyz"
PLACE = {"en": "West Dallas", "es": "West Dallas"}
STATUS = {"nowcast": 18.2, "aqi": 64, "category": "moderate", "category_name": "Moderate", "color": "#FFFF00"}
OFFICIAL = [("good", "#00E400", "Good", "Buena"),
            ("moderate", "#FFFF00", "Moderate", "Moderada"),
            ("usg", "#FF7E00", "Unhealthy for Sensitive Groups", "Insalubre para grupos sensibles"),
            ("unhealthy", "#FF0000", "Unhealthy", "Insalubre"),
            ("very_unhealthy", "#8F3F97", "Very Unhealthy", "Muy insalubre"),
            ("hazardous", "#7E0023", "Hazardous", "Peligrosa")]


@pytest.fixture(autouse=True)
def urls(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://site.example")
    monkeypatch.setenv("ALERTS_API_BASE_URL", "https://api.example")


def core_for(kind="forecast", level="orange", place="West Dallas", place_es="West Dallas"):
    t = T.fallback(kind, level)
    values = {"chance": "40%", "hours": 3, "since_time": "4 PM"}
    return {"en": T.fill(t["en"], {**values, "place": place}, "en"),
            "es": T.fill(t["es"], {**values, "place": place_es, "since_time": "4 p. m."}, "es")}


def render(language="both", kind="forecast", level="orange", distance_km=7.93, status=STATUS, label="Home",
           **kw):
    return R.alert_email(language, kind, level, core_for(kind, level), PLACE, label, "75212", distance_km,
                         status, UNSUB, ONE_CLICK, **kw)


def in_order(haystack: str, needles: list) -> bool:
    pos = 0
    for n in needles:
        i = haystack.find(n, pos)
        if i < 0:
            return False
        pos = i + len(n)
    return True


# ── The alert email ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("kind, level", [("forecast", "orange"), ("forecast", "red"),
                                         ("sensor_first", "orange"), ("sensor_first", "red"),
                                         ("sensor_first", "purple"), ("improving", "orange"),
                                         ("improving", "red")])
@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_text_holds_compose_word_for_word(language, kind, level):
    subject, html, text, headers = render(language, kind, level)
    langs = ["en", "es"] if language == "both" else [language]
    assert subject == " / ".join(T.subject(kind, "West Dallas", lang) for lang in langs)
    for lang in langs:
        body = T.compose(core_for(kind, level)[lang], lang, kind, level, UNSUB, 7.93)
        assert in_order(text, body.split("\n\n")), (lang, kind, level)
    if kind == "improving":
        assert T.STEPS[level]["en"] not in text and T.STEPS[level]["es"] not in text
    assert headers == {"List-Unsubscribe": f"<{ONE_CLICK}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


def test_both_is_english_then_a_rule_then_spanish():
    _, html, text, _ = render("both")
    en, es = text.split("\n\n" + R.TEXT_RULE + "\n\n")
    assert "Air alert for West Dallas" in en and "Alerta del aire para West Dallas" not in en
    assert "Alerta del aire para West Dallas" in es and "Your ZIP code" not in es
    assert in_order(html, ['<div lang="en">', "<hr", '<div lang="es">'])
    assert html.count("<hr") == 1


def test_single_language_has_only_that_language():
    _, html_en, text_en, _ = render("en")
    _, html_es, text_es, _ = render("es")
    assert "Su código postal" not in text_en and "Cancelar suscripción" not in html_en
    assert "Your ZIP code" not in text_es and "Unsubscribe:" not in html_es
    assert html_en.startswith('<!DOCTYPE html><html lang="en">')
    assert html_es.startswith('<!DOCTYPE html><html lang="es">')


def test_zip_label_and_status_lines():
    _, _, text, _ = render("both")
    assert "Your ZIP code: 75212 (Home)\nNow: Moderate, AQI 64 (PM2.5 NowCast 18.2 µg/m³)." in text
    assert "Su código postal: 75212 (Casa)\nAhora: Moderada, ICA 64 (NowCast de PM2.5: 18.2 µg/m³)." in text
    _, _, text, _ = render("en", label=None, status={"nowcast": 40.0})
    assert "Your ZIP code: 75212\nNow: Unhealthy for Sensitive Groups (PM2.5 NowCast 40.0 µg/m³)." in text
    _, html, text, _ = render("en", status=None)
    assert "Now:" not in text and "&#9650;" not in html          # no data: no line, nothing marked
    _, _, text, _ = render("en", status={"status": "no_data", "nowcast": None, "aqi": None, "category": None})
    assert "Now:" not in text
    # The number shown agrees with the category: both truncate to 0.1, nothing rounds up.
    _, _, text, _ = render("en", status={"nowcast": 35.46})
    assert "Now: Moderate (PM2.5 NowCast 35.4 µg/m³)." in text


def test_distance_note_only_beyond_two_km():
    note = "The closest sensor is about 8 km away, so the air where you are may be different."
    assert note in render("en", distance_km=7.93)[2]
    assert "The closest sensor" not in render("en", distance_km=1.4)[2]
    assert "The closest sensor" not in render("en", distance_km=None)[2]
    assert "El sensor más cercano está a unos 8 km" in render("es", distance_km=7.93)[1]


def test_links_to_the_alerts_tab_the_map_and_unsubscribe():
    _, html, text, _ = render("both")
    assert 'href="https://site.example/?tab=alerts&amp;zip=75212"' in html
    assert 'href="https://site.example/"' in html
    assert f'href="{UNSUB}"' in html and html.count(f'href="{UNSUB}"') == 2     # each footer
    assert "Alerts tab: https://site.example/?tab=alerts&zip=75212\nMap: https://site.example/" in text
    assert "Pestaña de alertas: https://site.example/?tab=alerts&zip=75212\nMapa: https://site.example/" in text
    _, html, _, _ = render("en", alerts_url="https://x.example/a", map_url="https://x.example/m")
    assert 'href="https://x.example/a"' in html and 'href="https://x.example/m"' in html


def test_footer_and_steps_word_for_word_in_html():
    _, html, _, _ = render("both", level="red")
    for lang in ("en", "es"):
        footer = T.FOOTER[lang].format(unsubscribe_link=UNSUB)
        assert re.sub(r"<[^>]+>", "", footer) in re.sub(r"<[^>]+>", "", html)
        assert T.STEPS["red"][lang].replace("'", "&#x27;") in html


# ── The AQI colour bar ───────────────────────────────────────────────────────
def _bar_cells(html: str) -> list:
    return re.findall(r'<td width="16%" title="([^"]*)" style="background-color:(#[0-9A-F]{6});[^"]*"', html)


@pytest.mark.parametrize("status, current", [
    ({"category": "good"}, 0), ({"category": "moderate"}, 1), ({"category": "usg"}, 2),
    ({"category": "unhealthy"}, 3), ({"category": "very_unhealthy"}, 4), ({"category": "hazardous"}, 5),
    ({"nowcast": 35.4}, 1), ({"nowcast": 35.5}, 2), ({"nowcast": 300.0}, 5),
    ({"key": "unhealthy", "name": "Unhealthy"}, 3),                      # alerts.aqi.category() shape
])
def test_bar_has_six_official_colours_and_marks_the_current_one(status, current):
    _, html, _, _ = render("both", status=status)
    cells = _bar_cells(html)
    assert [c for _, c in cells] == [c for _, c, _, _ in OFFICIAL]
    assert [t for t, _ in cells] == [f"{en} / {es}" for _, _, en, es in OFFICIAL]
    assert html.count("&#9650;") == 1
    marked = re.findall(r'style="background-color:(#[0-9A-F]{6});[^"]*border:3px solid', html)
    assert marked == [OFFICIAL[current][1]]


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
    assert R.category_index({"nowcast": float("nan")}) is None
    assert R.category_index({"nowcast": True}) is None
    assert R.category_index({"nowcast": -3.0}) == 0


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_the_headers_carry_the_one_click_address_and_the_footer_the_specs_link(language):
    """List-Unsubscribe carries one_click_url_for(token), where a GET deletes nothing (anti-spam
    software often fetches the URLs in mail headers, RFC 8058); only a POST, what a mail program
    sends, deletes. The footer keeps the spec's link, whose GET deletes at once. The body never
    shows the header's address."""
    _, html, text, headers = render(language)
    assert headers == {"List-Unsubscribe": f"<{ONE_CLICK}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    assert "one-click" not in html and "one-click" not in text
    assert text.count(UNSUB) == html.count(f'href="{UNSUB}"') == len(R.languages(language))


def test_without_a_one_click_address_an_email_has_no_list_unsubscribe_headers():
    """A --force-test-alert sample for an inbox with no confirmed subscription has nothing to
    unsubscribe: its footer links to the Alerts tab and it has no List-Unsubscribe headers."""
    tab = "https://site.example/?tab=alerts&zip=75212"
    _, html, text, headers = R.alert_email("en", "forecast", "orange", core_for(), PLACE, None, "75212", None,
                                           STATUS, tab, None)
    assert headers == {} and tab in text
    assert R.unsubscribe_headers(None) == {} and R.unsubscribe_headers("") == {}


# ── Escaping and markup ──────────────────────────────────────────────────────
def test_every_inserted_value_is_escaped():
    evil = {"en": 'Air alert for <b>"X" & Y</b> <img src=x onerror=alert(1)>',
            "es": "Alerta <script>alert(1)</script>"}
    subject, html, text, _ = R.alert_email("both", "forecast", "orange", evil, {"en": "<i>P</i>", "es": "<i>P</i>"},
                                           "<script>", "75212", None, STATUS, UNSUB + '"><script>', ONE_CLICK)
    assert "<script>" not in html and "<img" not in html and "<b>" not in html and "<i>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html and "&lt;script&gt;" in html
    assert 'token=UnsubToken_0123456789-abc&quot;&gt;&lt;script&gt;"' in html
    assert "<img src=x onerror=alert(1)>" in text                   # plain text stays plain


def test_html_uses_inline_styles_only():
    for language in ("en", "es", "both"):
        _, html, _, _ = render(language)
        _, chtml, _, _ = R.confirmation_email(language, [{"zip": "75212", "label": "Home"}], CONFIRM, ONE_CLICK)
        _, nhtml, _, _ = R.already_signed_up_email(language, [{"zip": "75212", "label": "Home"}], ONE_CLICK)
        for markup in (html, chtml, nhtml):
            assert "<style" not in markup and "<script" not in markup and "<link" not in markup
            assert " class=" not in markup and "<img" not in markup
            assert markup.startswith("<!DOCTYPE html>") and markup.endswith("</html>")


def test_no_em_dash_anywhere():
    outputs, signup_outputs = [], []
    for language in ("en", "es", "both"):
        for kind, level in (("forecast", "orange"), ("sensor_first", "purple"), ("improving", "red")):
            outputs += list(render(language, kind, level)[:3])
        signup_outputs += list(R.confirmation_email(language, [{"zip": "75212", "label": "School"}], CONFIRM,
                                                    ONE_CLICK)[:3])
        signup_outputs += list(R.already_signed_up_email(language, [{"zip": "75212", "label": "School"}], ONE_CLICK)[:3])
    assert not any("\u2014" in o for o in outputs + signup_outputs)
    assert not any("\u2013" in o for o in signup_outputs)          # no en dash in the sign-up emails' prose either
    alerts_dir = Path(R.__file__).resolve().parent
    mine = ["api.py", "db.py", "crypto.py", "emailer.py", "email_render.py", "sql/schema_postgres.sql",
            "tests/test_db.py", "tests/test_crypto.py", "tests/test_emailer.py", "tests/test_email_render.py",
            "tests/test_api.py"]
    for name in mine:
        assert "\u2014" not in (alerts_dir / name).read_text(encoding="utf-8"), name


def test_unknown_language_is_an_error():
    with pytest.raises(ValueError):
        render("fr")
    assert R.languages("both") == ("en", "es") and R.languages("es") == ("es",)


# ── The confirmation email ───────────────────────────────────────────────────
ZIPS = [{"zip": "75212", "label": "Home"}, {"zip": "75216", "label": None}, {"zip": "75001", "label": "Other"}]
PRIVACY_EN = ("We only keep your email and ZIP codes. No account, no password. Unsubscribe anytime and your "
              "info is deleted.")
PRIVACY_ES = ("Solo guardamos su correo electrónico y sus códigos postales. Sin cuenta y sin contraseña. "
              "Cancele su suscripción cuando quiera y su información se borrará.")
WAIT_EN = ("We will not send you anything else until you confirm. If you did not sign up, you can ignore "
           "this email: sign-ups that are never confirmed are deleted after 7 days.")
WAIT_ES = ("No le enviaremos nada más hasta que confirme. Si usted no se inscribió, puede ignorar este "
           "correo: las inscripciones que no se confirman se borran después de 7 días.")


def test_confirmation_email_english():
    subject, html, text, headers = R.confirmation_email("en", ZIPS, CONFIRM, ONE_CLICK)
    assert subject == "Confirm your Shared Skies air alerts"
    assert "- 75212 (Home)\n- 75216\n- 75001 (Other)" in text
    assert f"Confirm my alerts: {CONFIRM}" in text
    assert WAIT_EN in text and WAIT_EN in html and WAIT_ES not in text
    assert PRIVACY_EN in text and PRIVACY_EN in html and PRIVACY_ES not in text
    assert html.count(f'href="{CONFIRM}"') == 2                     # the button and the plain link
    assert headers == R.unsubscribe_headers(ONE_CLICK)


def test_confirmation_email_spanish():
    subject, html, text, _ = R.confirmation_email("es", ZIPS, CONFIRM, ONE_CLICK)
    assert subject == "Confirme sus alertas del aire de Shared Skies"
    assert "- 75212 (Casa)\n- 75216\n- 75001 (Otro)" in text
    assert f"Confirmar mis alertas: {CONFIRM}" in text
    assert WAIT_ES in text and WAIT_ES in html and WAIT_EN not in text
    assert PRIVACY_ES in text and PRIVACY_ES in html and PRIVACY_EN not in text
    assert html.startswith('<!DOCTYPE html><html lang="es">')


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_confirmation_email_has_no_visible_unsubscribe_link(language):
    """Mail security scanners open every link in an email, and GET /unsubscribe deletes at once,
    so a visible link would delete the sign-up before the person confirms. The address is only in
    the List-Unsubscribe headers, which mail clients POST to."""
    _, html, text, headers = R.confirmation_email(language, ZIPS, CONFIRM, ONE_CLICK)
    for body in (html, text):
        assert "UnsubToken" not in body and "/unsubscribe" not in body
        assert "Unsubscribe:" not in body and "Cancelar suscripción:" not in body
    assert headers == {"List-Unsubscribe": f"<{ONE_CLICK}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    # Alert emails keep the spec's footer with the link, word for word.
    _, alert_html, alert_text, _ = render(language)
    assert alert_text.count(UNSUB) == alert_html.count(f'href="{UNSUB}"') == len(R.languages(language))
    assert "one-click" not in alert_text and "one-click" not in alert_html


def test_confirmation_email_both():
    subject, html, text, _ = R.confirmation_email("both", ZIPS, CONFIRM, ONE_CLICK)
    assert subject == "Confirm your Shared Skies air alerts / Confirme sus alertas del aire de Shared Skies"
    assert in_order(text, [PRIVACY_EN, R.TEXT_RULE, PRIVACY_ES])
    assert in_order(html, ['<div lang="en">', "75212 (Home)", "<hr", '<div lang="es">', "75212 (Casa)"])


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_confirmation_email_has_the_colour_bar_and_the_links_like_every_email(language):
    """Spec Phase 4: "Each email has HTML and plain-text versions, an AQI color bar, and links to
    the Alerts tab and the map." The bar marks nothing: there is no reading to show yet."""
    _, html, text, _ = R.confirmation_email(language, ZIPS, CONFIRM, ONE_CLICK)
    langs = ["en", "es"] if language == "both" else [language]
    cells = _bar_cells(html)
    assert [c for _, c in cells] == [c for _, c, _, _ in OFFICIAL]
    assert [t for t, _ in cells] == [" / ".join(en if lang == "en" else es for lang in langs)
                                     for _, _, en, es in OFFICIAL]
    assert "&#9650;" not in html and "border:3px solid" not in html
    assert html.count('href="https://site.example/?tab=alerts&amp;zip=75212"') == len(langs)
    assert html.count('href="https://site.example/"') == len(langs)
    for lang in langs:
        w = R.WORDS[lang]
        assert f"{w['alerts_tab']}: https://site.example/?tab=alerts&zip=75212\n{w['map']}: https://site.example/" in text
    _, html, text, _ = R.confirmation_email("en", [], CONFIRM, ONE_CLICK)       # no ZIP: the tab itself
    assert "Alerts tab: https://site.example/?tab=alerts\n" in text


def test_confirmation_email_accepts_plain_zip_lists_and_escapes():
    _, html, text, _ = R.confirmation_email("en", ["75212", ("75216", "Work")], CONFIRM, ONE_CLICK)
    assert "- 75212\n- 75216 (Work)" in text
    _, html, _, _ = R.confirmation_email("en", [{"zip": "<b>75212</b>", "label": "<i>"}], CONFIRM, ONE_CLICK)
    assert "<b>" not in html and "&lt;b&gt;75212&lt;/b&gt; (&lt;i&gt;)" in html


# ── The "already signed up" notice ───────────────────────────────────────────
# A sign-up with an address that is already confirmed changes nothing; the address gets this notice
# instead, with the subscription's stored choices (the API passes those, never the new sign-up's).
NOTICE_SUBJECT_EN = "You are already signed up for Shared Skies Alerts"
NOTICE_SUBJECT_ES = "Su correo ya está inscrito en Shared Skies Alerts"
NOTICE_EN = [
    "This email address is already signed up for air alerts for:",
    "Someone, maybe you, asked to sign it up again, so nothing was changed.",
    ("To change your ZIP codes, language or alert level, unsubscribe and then sign up again: use your mail "
     "program's Unsubscribe button, or the unsubscribe link at the bottom of any alert email."),
    "If this was not you, you can ignore this email.",
]
NOTICE_ES = [
    "Su correo ya está inscrito para recibir alertas del aire para:",
    "Alguien, tal vez usted, pidió inscribirlo de nuevo, así que no se cambió nada.",
    ("Para cambiar sus códigos postales, el idioma o el nivel de alerta, cancele la suscripción y luego "
     "inscríbase de nuevo: use el botón para cancelar la suscripción de su programa de correo, o el enlace "
     "para cancelar la suscripción al final de cualquier correo de alerta."),
    "Si no fue usted, puede ignorar este correo.",
]


def test_already_signed_up_email_english():
    subject, html, text, headers = R.already_signed_up_email("en", ZIPS, ONE_CLICK)
    assert subject == NOTICE_SUBJECT_EN
    assert text.startswith(NOTICE_SUBJECT_EN + "\n\n" + NOTICE_EN[0] + "\n- 75212 (Home)\n- 75216\n- 75001 (Other)\n\n")
    assert in_order(text, NOTICE_EN) and in_order(html, [escape(s) for s in NOTICE_EN])
    assert "program&#x27;s Unsubscribe button" in html                # every inserted text is escaped
    assert not any(s in text or escape(s) in html for s in NOTICE_ES)
    assert html.startswith('<!DOCTYPE html><html lang="en">') and f"<title>{NOTICE_SUBJECT_EN}</title>" in html
    assert headers == R.unsubscribe_headers(ONE_CLICK)


def test_already_signed_up_email_spanish():
    subject, html, text, headers = R.already_signed_up_email("es", ZIPS, ONE_CLICK)
    assert subject == NOTICE_SUBJECT_ES
    assert text.startswith(NOTICE_SUBJECT_ES + "\n\n" + NOTICE_ES[0] + "\n- 75212 (Casa)\n- 75216\n- 75001 (Otro)\n\n")
    assert in_order(text, NOTICE_ES) and in_order(html, [escape(s) for s in NOTICE_ES])
    assert not any(s in text or escape(s) in html for s in NOTICE_EN)
    assert html.startswith('<!DOCTYPE html><html lang="es">')
    assert headers == R.unsubscribe_headers(ONE_CLICK)


def test_already_signed_up_email_both():
    subject, html, text, _ = R.already_signed_up_email("both", ZIPS, ONE_CLICK)
    assert subject == f"{NOTICE_SUBJECT_EN} / {NOTICE_SUBJECT_ES}"
    assert in_order(text, [*NOTICE_EN, R.TEXT_RULE, *NOTICE_ES])
    assert in_order(html, ['<div lang="en">', escape(NOTICE_EN[0]), "75212 (Home)", *map(escape, NOTICE_EN[1:]),
                           "<hr", '<div lang="es">', escape(NOTICE_ES[0]), "75212 (Casa)",
                           *map(escape, NOTICE_ES[1:])])
    assert html.count("<hr") == 1 and text.count(R.TEXT_RULE) == 1


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_already_signed_up_email_has_no_unsubscribe_or_confirm_link(language):
    """Anyone can type a subscriber's address into the sign-up form, and a mail scanner that opened
    a visible unsubscribe link would delete the subscription (GET /unsubscribe deletes at once). So,
    as in the confirmation email, the unsubscribe address is only in the List-Unsubscribe headers.
    There is no confirm link either: the subscription is already confirmed."""
    _, html, text, headers = R.already_signed_up_email(language, ZIPS, ONE_CLICK)
    for body in (html, text):
        assert "UnsubToken" not in body and "/unsubscribe" not in body and "/confirm" not in body
        assert "token=" not in body and "Unsubscribe:" not in body and "Cancelar suscripción:" not in body
    # The only links are the Alerts tab and the map, once per language.
    assert re.findall(r'href="([^"]*)"', html) == (
        ["https://site.example/?tab=alerts&amp;zip=75212", "https://site.example/"] * len(R.languages(language)))
    assert headers == {"List-Unsubscribe": f"<{ONE_CLICK}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


@pytest.mark.parametrize("language", ["en", "es", "both"])
def test_already_signed_up_email_has_the_colour_bar_and_the_links_like_every_email(language):
    _, html, text, _ = R.already_signed_up_email(language, ZIPS, ONE_CLICK)
    langs = ["en", "es"] if language == "both" else [language]
    cells = _bar_cells(html)
    assert [c for _, c in cells] == [c for _, c, _, _ in OFFICIAL]
    assert [t for t, _ in cells] == [" / ".join(en if lang == "en" else es for lang in langs)
                                     for _, _, en, es in OFFICIAL]
    assert "&#9650;" not in html and "border:3px solid" not in html      # nothing marked
    for lang in langs:
        w = R.WORDS[lang]
        assert (f"{w['alerts_tab']}: https://site.example/?tab=alerts&zip=75212\n"
                f"{w['map']}: https://site.example/") in text
    _, _, text, _ = R.already_signed_up_email("en", [], ONE_CLICK)            # no ZIP: the tab itself
    assert "Alerts tab: https://site.example/?tab=alerts\n" in text


def test_already_signed_up_email_escapes_every_stored_value():
    stored = [{"zip": "<i>75212</i>", "label": '<b onclick="x">Home & "Co"</b>'}]
    _, html, text, headers = R.already_signed_up_email("both", stored, ONE_CLICK + '"><script>')
    assert "<i>" not in html and "<b onclick" not in html and "<script" not in html
    shown = "&lt;i&gt;75212&lt;/i&gt; (&lt;b onclick=&quot;x&quot;&gt;Home &amp; &quot;Co&quot;&lt;/b&gt;)"
    assert html.count(shown) == 2                                          # in each language
    assert html.count('href="https://site.example/?tab=alerts&amp;zip=%3Ci%3E75212%3C/i%3E"') == 2
    assert text.count('- <i>75212</i> (<b onclick="x">Home & "Co"</b>)') == 2   # plain text stays plain
    assert headers["List-Unsubscribe"] == f"<{ONE_CLICK}\"><script>>"           # only in the header, never the body


def test_already_signed_up_email_accepts_the_same_zip_forms_and_needs_a_known_language():
    _, _, text, _ = R.already_signed_up_email("en", ["75212", ("75216", "Work")], ONE_CLICK)
    assert "- 75212\n- 75216 (Work)" in text
    with pytest.raises(ValueError):
        R.already_signed_up_email("fr", ZIPS, ONE_CLICK)


# ── URL helpers ──────────────────────────────────────────────────────────────
def test_url_helpers_follow_the_settings():
    assert R.confirm_url_for("abc_-1") == "https://api.example/api/alerts/confirm?token=abc_-1"
    assert R.unsubscribe_url_for("abc_-1") == "https://api.example/api/alerts/unsubscribe?token=abc_-1"
    assert R.one_click_url_for("abc_-1") == "https://api.example/api/alerts/unsubscribe/one-click?token=abc_-1"
    assert R.alerts_tab_url("75212") == "https://site.example/?tab=alerts&zip=75212"
    assert R.map_page_url() == "https://site.example/"


def test_api_links_default_to_the_public_site(monkeypatch):
    monkeypatch.delenv("ALERTS_API_BASE_URL")
    assert R.unsubscribe_url_for("t") == "https://site.example/api/alerts/unsubscribe?token=t"
    assert R.one_click_url_for("t") == "https://site.example/api/alerts/unsubscribe/one-click?token=t"
