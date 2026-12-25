"""The emails of Shared Skies Alerts: an alert for one subscriber, and the two sign-up emails (the
confirmation, and the "already signed up" notice that a sign-up with an already confirmed address
gets instead).

Each function returns (subject, html, text, headers):
* subject: place, level and chance first, because a phone cuts it after 32 to 40 characters. For
  "both" languages an alert has the English subject, and the inbox preview says the same in Spanish.
* html: tables with inline styles (no <style> block, no images, no scripts), so Gmail, Apple Mail
  and Outlook show it as intended. Every inserted value is escaped.
* text: the plain-text version: the same words in the same order.
* headers: List-Unsubscribe and List-Unsubscribe-Post (RFC 2369 and RFC 8058), which mail programs
  use for their own unsubscribe button, and a new X-Entity-Ref-ID, which keeps Gmail from grouping
  two alerts and folding away the lines they share, 911 included.

An alert answers, from top to bottom: is this my place, how likely or how bad, when, what do I do.
* A forecast: the chance and the clock time as the headline, a bar whose coloured part is as long as
  the chance, and the button to the Alerts tab.
* Bad air now: what the air is (EPA's name for the level) as the headline, inside a frame in the
  level's official AQI colour.
Then one line per reader that starts with who it is for (templates.ADVICE and CONDITIONS), 911, for bad
air now the button, and last a box with the core sentences (the model's, word for word, or a fixed
text), the sensor's distance and the note on AI: they say the headline again in a sentence, so what to
do comes before them.
* Over: here the core sentences are the news, so they come first, then the air's category now beside a
  small square in its colour, who can be active outside, and the button.
At the end the small print, EPA's guide and the unsubscribe link. For "both", the top has both headlines
and one button, then come the English and the Spanish parts.

Words never stand on a level colour: a mail program's dark mode changes one and not the other.

Every unsubscribe link, visible or in the headers, is one_click_url_for(token): a POST there, which
is what a mail program's own button sends, deletes the subscription at once, but a GET only shows a
page with one button that POSTs. Anti-spam software opens links in emails on its own, and that must
not unsubscribe anyone.

The web service imports this module: standard library and alerts.templates only (no numpy).
"""
from __future__ import annotations

import math
import re
import uuid
from datetime import datetime
from html import escape
from typing import Optional, Union
from urllib.parse import quote

from . import config as C
from . import templates as T

# EPA's AQI categories for PM2.5 (2024 breakpoints): key, top of the band in µg/m³ (the NowCast
# truncated to 0.1), official colour, English name, Spanish name. Keys and colours match alerts.aqi.
CATEGORIES = (
    ("good", 9.0, "#00E400", "Good", "Buena"),
    ("moderate", 35.4, "#FFFF00", "Moderate", "Moderada"),
    ("usg", 55.4, "#FF7E00", "Unhealthy for Sensitive Groups", "Insalubre para grupos sensibles"),
    ("unhealthy", 125.4, "#FF0000", "Unhealthy", "Insalubre"),
    ("very_unhealthy", 225.4, "#8F3F97", "Very Unhealthy", "Muy insalubre"),
    ("hazardous", math.inf, "#7E0023", "Hazardous", "Peligrosa"),
)
HAZARDOUS = 5
LEVEL_CATEGORY = {"orange": 2, "red": 3, "purple": 4, "hazardous": HAZARDOUS}
COLOR_WORDS = {
    "orange": {"en": "orange", "es": "naranja"},
    "red": {"en": "red", "es": "rojo"},
    "purple": {"en": "purple", "es": "morado"},
    "hazardous": {"en": "maroon", "es": "granate"},
}
ZIP_LABELS_ES = {"Home": "Casa", "School": "Escuela", "Work": "Trabajo", "Other": "Otro"}

BRAND = "Shared Skies Alerts"
FONT = "font-family:Arial,Helvetica,sans-serif;"
INK, MUTED, LINK, RULE = "#0f172a", "#475569", "#075985", "#cbd5e1"
PAPER, BRAND_BG, BOX_BG, LANGUAGE_BG = "#ffffff", "#0a1020", "#f1f5f9", "#e2e8f0"
SIDE = 16                                         # px at both sides of the text
TEXT_RULE = "-" * 40

WORDS = {
    "en": {
        "language": "English",
        "alert": "Air alert",
        "zip": "ZIP {zip}",
        "forecast": "{chance} chance of {color} air by {until}",
        "level_means": "{color}: {name}",
        "if_heading": "If it turns {color}",
        "check": "Going out? Check the air",
        "now": "The air is {name} now",
        "now_hazardous": "The air is hazardous now",
        "color_now": "{color}",
        "highest": "The highest level",
        "aqi": "AQI {aqi} at {at}",
        "do_heading": "What to do",
        "see": "See the air now",
        "over": "The air alert is over",
        "reading": "Air at {at}: {name}",
        "guide": "EPA's health advice",
        "unsubscribe": "Unsubscribe",
        "pre_forecast": "{name}. Check the air before you go out.",
        "pre_forecast_low": "{rest} chance it stays below {color}. Check the air before you go out.",
        "confirm_subject": "Confirm your air alerts",
        "confirm_intro": "One last step to get air alerts for:",
        "confirm_button": "Confirm my alerts",
        "confirm_ignore": ("Didn't sign up?", "Ignore this email. We delete unconfirmed sign-ups after 7 days."),
        "privacy": "We keep your email address, your alert choices and which alerts we send you.",
        "notice_subject": "You are already signed up for air alerts",
        "notice_intro": "Your air alerts are on for:",
        "notice_again": "Someone, maybe you, signed up again with this address. Nothing was changed.",
        "notice_change": "To change your ZIP codes, language or alert level:",
        "notice_steps": ("Unsubscribe", "Sign up again"),
        "notice_ignore": ("Not you?", "Ignore this email."),
    },
    "es": {
        "language": "Español",
        "alert": "Alerta del aire",
        "zip": "Código postal {zip}",
        "forecast": "{chance} de probabilidad de aire en nivel {color} antes {until}",
        "level_means": "{color}: {name}",
        "if_heading": "Si el aire llega al nivel {color}",
        "check": "Vea cómo está el aire antes de salir",
        "now": "El aire es {name} ahora",
        "now_hazardous": "El aire es peligroso ahora",
        "color_now": "Nivel {color}",
        "highest": "El nivel más alto",
        "aqi": "ICA {aqi} {at}",
        "do_heading": "Qué hacer",
        "see": "Vea cómo está el aire ahora",
        "over": "La alerta del aire terminó",
        "reading": "Calidad del aire {at}: {name}",
        "guide": "Consejos de salud de la EPA",
        "unsubscribe": "Cancelar suscripción",
        "pre_forecast": "{chance} de probabilidad antes {until}. {name}.",
        "pre_forecast_low": "{chance} de probabilidad antes {until}. {name}.",
        "pre_forecast_both": "Posible aire {color} ({chance}) antes {until}. {name}.",
        "confirm_subject": "Confirme sus alertas del aire",
        "confirm_intro": "Falta un paso para recibir alertas del aire para:",
        "confirm_button": "Confirmar mis alertas",
        "confirm_ignore": ("¿No se inscribió?",
                           "Ignore este correo. Borramos las inscripciones sin confirmar después de 7 días."),
        "privacy": "Guardamos su correo electrónico, sus opciones de alerta y qué alertas le enviamos.",
        "notice_subject": "Su correo ya está inscrito en las alertas del aire",
        "notice_intro": "Sus alertas del aire están activas para:",
        "notice_again": "Alguien, tal vez usted, volvió a inscribir este correo. No se cambió nada.",
        "notice_change": "Para cambiar sus códigos postales, el idioma o el nivel de alerta:",
        "notice_steps": ("Cancele la suscripción", "Vuelva a inscribirse"),
        "notice_ignore": ("¿No fue usted?", "Ignore este correo."),
    },
}
MORE_IN_SPANISH = "Más en español abajo"          # in the top part of a two-language email


# ── URLs ─────────────────────────────────────────────────────────────────────
def alerts_tab_url(zip: Optional[str] = None, language: Optional[str] = None) -> str:
    """The Alerts tab, opened on one ZIP code if given, and in Spanish for "es" (for "both" and "en" in
    the language the browser used last, English the first time)."""
    return (f"{C.public_base_url()}/?tab=alerts" + (f"&zip={quote(str(zip))}" if zip else "")
            + ("&lang=es" if language == "es" else ""))


def confirm_url_for(token: str) -> str:
    return f"{C.api_base_url()}/api/alerts/confirm?token={quote(token)}"


def one_click_url_for(token: str) -> str:
    """The unsubscribe address, in the email and in its List-Unsubscribe headers: a POST deletes the
    subscription at once (what a mail program sends, RFC 8058); a GET deletes nothing and shows a
    page with one button that POSTs."""
    return f"{C.api_base_url()}/api/alerts/unsubscribe/one-click?token={quote(token)}"


def unsubscribe_headers(one_click_url: Optional[str]) -> dict:
    """One-click unsubscribe headers (RFC 2369 and RFC 8058) for one_click_url_for(token), or no
    headers without one (a test email with no subscription behind it)."""
    if not one_click_url:
        return {}
    return {"List-Unsubscribe": f"<{one_click_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


def _headers(one_click_url: Optional[str]) -> dict:
    return {**unsubscribe_headers(one_click_url), "X-Entity-Ref-ID": str(uuid.uuid4())}


# ── Words with values in them ────────────────────────────────────────────────
def languages(language: str) -> tuple[str, ...]:
    """("en",), ("es",) or ("en", "es") for a subscriber's language preference."""
    if language == "both":
        return ("en", "es")
    if language in ("en", "es"):
        return (language,)
    raise ValueError(f"unknown language preference {language!r}")


def _per_language(value: Union[str, dict]) -> dict:
    return {"en": value, "es": value} if isinstance(value, str) else value


def _upper1(text: str) -> str:
    return text[:1].upper() + text[1:]


def clock(t: datetime, lang: str) -> str:
    """'5 PM', 'noon', 'midnight' / '5 p. m.', 'mediodía', 'medianoche' (12 PM and 12 AM get mixed up)."""
    if t.hour in (0, 12):
        return {"en": ("midnight", "noon"), "es": ("medianoche", "mediodía")}[lang][t.hour == 12]
    return T.format_hour(t, lang)


def _clock_after(t: datetime, lang: str, preposition: str) -> str:
    """The clock time after a Spanish 'a' or 'de', with its article: 'a las 5 p. m.', 'a la 1 p. m.',
    'al mediodía', 'del mediodía', 'de la medianoche'. In English just the clock time."""
    if lang == "en":
        return clock(t, lang)
    if t.hour == 12:
        return f"{preposition}l {clock(t, lang)}"
    return f"{preposition} {'la' if t.hour in (0, 1, 13) else 'las'} {clock(t, lang)}"


def _place_name(place: str, lang: str) -> str:
    """The place at the start of a line: 'West Dallas', 'ZIP 75052', 'Código postal 75052'."""
    return _upper1(place.removeprefix("el ") if lang == "es" else place)


def _with_label(name: str, label: Optional[str], langs: tuple[str, ...]) -> str:
    """'West Dallas (Home)', 'West Dallas (Casa)', or 'West Dallas (Home / Casa)' for both. "Other"
    says nothing about the place, so it is not shown."""
    if not label or label == "Other":
        return name
    shown = dict.fromkeys(ZIP_LABELS_ES.get(label, label) if lang == "es" else label for lang in langs)
    return f"{name} ({' / '.join(shown)})"


def _number(x) -> Optional[float]:
    """x as a finite number, else None."""
    ok = isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    return float(x) if ok else None


def category_index(status: Optional[dict]) -> Optional[int]:
    """Which of the six categories the status is in: from its category key ("category" in an
    alert_status payload, or "key" as alerts.aqi.category gives it), else from its NowCast."""
    if not status:
        return None
    key = status.get("category")
    if isinstance(key, dict):
        key = key.get("key")
    key = key or status.get("key")
    for i, row in enumerate(CATEGORIES):
        if key == row[0]:
            return i
    nowcast = _number(status.get("nowcast"))
    if nowcast is None:
        return None
    c = math.floor(round(max(nowcast, 0.0) * 10.0, 6)) / 10.0          # EPA truncates to 0.1
    return next(i for i, row in enumerate(CATEGORIES) if c <= row[1])


def _category_name(index: int, lang: str) -> str:
    return CATEGORIES[index][3 if lang == "en" else 4]


# ── What an alert says, in one language ──────────────────────────────────────
def _alert_words(lang: str, kind: str, shown: str, core: str, distance_km: Optional[float],
                 status: Optional[dict], as_of: datetime, until: Optional[datetime], pct: Optional[int],
                 ai: bool) -> dict:
    """Every piece of text of one alert in one language, before any markup. `shown` is the level the
    email shows: the alert's own, or "hazardous"."""
    w = WORDS[lang]
    color = COLOR_WORDS[shown][lang]
    level_name = _category_name(LEVEL_CATEGORY[shown], lang)
    index, aqi = category_index(status), _number((status or {}).get("aqi"))
    at = _clock_after(as_of, lang, "a")
    # A forecast has the button above the advice: until the air changes, checking it is the thing to do.
    out = {"core": core.strip(), "notes": [], "lines": [], "heading": None, "rows": [], "reading": None,
           "button_first": kind == "forecast"}
    if distance := T.distance_note(distance_km, lang):
        out["notes"].append(distance)
    if ai:
        out["notes"].append(T.AI_NOTE[lang])

    if kind == "improving":
        out["headline"], out["button"] = w["over"], w["see"]
        if index is not None:
            out["reading"] = w["reading"].format(at=at, name=_category_name(index, lang))
        after = T.AFTER[lang]["good" if index == 0 else "moderate"]
        out["rows"] = [(who, what, None) for who, what in after]
    else:
        advice = [(who, f"{what} {more}".strip(), T.GROUPS[lang] if explain else None)
                  for who, what, more, explain in T.ADVICE[lang][shown]]
        first = T.ADVICE[lang][shown][0]
        out["first"] = first[:2]
        out["rows"] = advice + [(who, what, None) for who, what in T.CONDITIONS[lang]]
        if kind == "forecast":
            by = _clock_after(until, lang, "de")
            out["headline"] = w["forecast"].format(chance=f"{pct}%", color=color, until=by)
            out["lines"].append(w["level_means"].format(color=_upper1(color), name=level_name))
            out["heading"], out["button"] = w["if_heading"].format(color=color), w["check"]
        else:
            hazardous = shown == "hazardous"
            out["headline"] = w["now_hazardous"] if hazardous else w["now"].format(name=level_name.lower())
            line = w["highest"] if hazardous else _upper1(w["color_now"].format(color=color))
            if aqi is not None:
                line += ". " + w["aqi"].format(aqi=int(round(aqi)), at=at)
            out["lines"].append(line)
            out["heading"], out["button"] = w["do_heading"], w["see"]
            if shown != "orange" and as_of.month in T.HEAT_MONTHS:
                out["rows"].append((*T.HEAT[lang], None))
    out["rows"].append((T.CALL_911[lang], "", None))
    return out


def _alert_subject(lang: str, kind: str, shown: str, place: str, as_of: datetime, until: Optional[datetime],
                   pct: Optional[int]) -> str:
    place = _upper1(place.replace("el código postal ", "C.P. ") if lang == "es" else place)
    return T.SUBJECTS["hazardous" if shown == "hazardous" else kind][lang].format(
        place=place, chance=f"{pct}%", color=COLOR_WORDS[shown][lang], at=clock(as_of, lang),
        until=_clock_after(until, lang, "de") if until else "")


def _alert_preheader(langs: tuple[str, ...], kind: str, shown: str, words: dict, until: Optional[datetime],
                     pct: Optional[int]) -> str:
    """The grey line beside the subject in the inbox. For "both" the subject is English, so this line
    gives the whole message in Spanish."""
    lang, both = langs[-1], len(langs) == 2
    w, own = WORDS[lang], words[lang]
    name = _category_name(LEVEL_CATEGORY[shown], lang)
    if kind == "forecast":
        line = w["pre_forecast_both" if both else "pre_forecast" if pct >= 50 else "pre_forecast_low"].format(
            name=name, chance=f"{pct}%", rest=f"{100 - pct}%", color=COLOR_WORDS[shown][lang],
            until=_clock_after(until, lang, "de"))
    elif kind == "improving":
        line = f"{own['headline']}. {own['core']}" if both else own["core"]
    else:
        # The headline says what the air is. Without it, EPA's name does, except where the subject has it.
        start = f"{own['headline']}. " if both else "" if shown == "hazardous" else f"{name}. "
        who, action = own["first"]
        line = start + (_upper1(action) if shown == "orange" else f"{who} {action}")
    return line.replace("m..", "m.")                                  # "... las 5 p. m." ends a sentence


# ── HTML pieces: inline styles, tables for layout, padding only on td ────────
TABLE = '<table role="presentation" cellpadding="0" cellspacing="0" border="0"'
_KEEP = ((re.compile(r"\b(ZIP|postal|AQI|ICA|Call|al|by|at|las?) (\d)"), "\\1\u00a0\\2"),
         (re.compile(r"(\d) (AM|PM)\b"), "\\1\u00a0\\2"),
         (re.compile(r"(\d) ([ap])\. m\."), "\\1\u00a0\\2.\u00a0m."))


def _h(text: str) -> str:
    """Escaped text, with no line break inside "ZIP 75052", "by 5 PM", "las 5 p. m." or "Call 911"."""
    for pattern, keep in _KEEP:
        text = pattern.sub(keep, text)
    return escape(text).replace("\u00a0", "&nbsp;")


def _style(size: int, line: int, color: str = INK, bold: bool = False, margin: str = "0") -> str:
    return (f"margin:{margin};{FONT}font-size:{size}px;line-height:{line}px;"
            f"{'font-weight:bold;' if bold else ''}color:{color};")


def _p(inner: str, size: int = 16, line: int = 24, color: str = INK, bold: bool = False, margin: str = "0") -> str:
    return f'<p style="{_style(size, line, color, bold, margin)}">{inner}</p>'


def _heading(tag: str, text: str, size: int, line: int, margin: str = "0") -> str:
    # The word rules: at a very large text size a long word breaks instead of widening the page.
    return (f'<{tag} style="{_style(size, line, INK, True, margin)}word-wrap:break-word;word-break:break-word;">'
            f"{_h(text)}</{tag}>")


def _in(lang: str, inner: str) -> str:
    return f'<div lang="{lang}" dir="ltr">{inner}</div>'


def _row(inner: str, top: int = 0, bottom: int = 0) -> str:
    """One row of the email's column; the space around it is padding on the cell."""
    return f'<tr><td style="padding:{top}px {SIDE}px {bottom}px;">{inner}</td></tr>'


def _link(url: str, inner: str, padding: str = "10px 0") -> str:
    """A text link. The padding makes it easy to tap (44 px high at the small print's size)."""
    box = f"display:inline-block;padding:{padding};" if padding else ""
    return f'<a href="{escape(url)}" style="{box}color:{LINK};text-decoration:underline;"><u>{inner}</u></a>'


def _brand_row() -> str:
    return (f'<tr><td bgcolor="{BRAND_BG}" style="background-color:{BRAND_BG};padding:10px {SIDE}px;{FONT}'
            f'font-size:15px;line-height:20px;font-weight:bold;color:#ffffff;">{_h(BRAND)}</td></tr>')


def _language_row(lang: str) -> str:
    """The language's name on a grey band, easy to find while scrolling."""
    return (f'<tr><td bgcolor="{LANGUAGE_BG}" style="background-color:{LANGUAGE_BG};padding:8px {SIDE}px;">'
            + _in(lang, _heading("h2", WORDS[lang]["language"], 16, 22)) + "</td></tr>")


def _rule_row() -> str:
    return (f'<tr><td height="1" bgcolor="{RULE}" style="height:1px;background-color:{RULE};font-size:1px;'
            'line-height:1px;mso-line-height-rule:exactly;"></td></tr>')


def _frame_row(color: str, *parts: str) -> str:
    """Bad air now: the colour goes all the way round, the words stand on white inside it."""
    cells = "".join(f'<tr><td style="padding:12px 14px {14 if n == len(parts) else 0}px;">{part}</td></tr>'
                    for n, part in enumerate(parts, 1))
    return (f'<tr><td bgcolor="{color}" style="background-color:{color};padding:10px;">'
            f'{TABLE} width="100%" bgcolor="{PAPER}" style="width:100%;background-color:{PAPER};">{cells}</table></td></tr>')


def _bar(pct: int, color: str) -> str:
    """The chance as a bar: the coloured part is as long as the chance."""
    cell = "height:18px;font-size:1px;line-height:1px;mso-line-height-rule:exactly;"
    return (f'{TABLE} width="100%" style="width:100%;border:1px solid {MUTED};"><tr>'
            f'<td width="{pct}%" height="18" bgcolor="{color}" style="width:{pct}%;{cell}background-color:{color};"></td>'
            f'<td width="{100 - pct}%" height="18" bgcolor="{PAPER}" style="width:{100 - pct}%;{cell}'
            f'background-color:{PAPER};"></td></tr></table>')


def _swatch(color: str, inner: str) -> str:
    """A small square in an official colour, with its name beside it."""
    return (f'{TABLE}><tr><td valign="middle" style="vertical-align:middle;">{TABLE}><tr>'
            f'<td width="16" height="16" bgcolor="{color}" style="width:16px;height:16px;background-color:{color};'
            f'border:1px solid {MUTED};font-size:1px;line-height:1px;mso-line-height-rule:exactly;"></td></tr></table></td>'
            f'<td valign="middle" style="vertical-align:middle;padding:0 0 0 10px;">{inner}</td></tr></table>')


def _button(url: str, labels: dict) -> str:
    """At least 48 px high, one line per language. The cell has the colour and the link the padding;
    mso-padding-alt does the same for classic Outlook."""
    one = len(labels) == 1
    text = "<br>".join(_h(label) if one else f'<span lang="{lang}">{_h(label)}</span>' for lang, label in labels.items())
    pad = "14px 22px" if one else "10px 22px"
    return (f'{TABLE}><tr><td align="center" bgcolor="{LINK}" style="background-color:{LINK};border-radius:8px;'
            f'mso-padding-alt:{pad};"><a href="{escape(url)}" style="display:inline-block;padding:{pad};mso-padding-alt:0;'
            f"{FONT}font-size:16px;line-height:{20 if one else 24}px;font-weight:bold;color:#ffffff;"
            f'text-decoration:none;border-radius:8px;">{text}</a></td></tr></table>')


def _box(core: str, notes: list[str]) -> str:
    """The core sentences in a light box, with the note on AI and the sensor's distance under them."""
    inner = _p(_h(core), 16, 24)
    if notes:
        inner += _p(_h(" ".join(notes)), 14, 20, margin="6px 0 0")
    return (f'{TABLE} width="100%" bgcolor="{BOX_BG}" style="width:100%;background-color:{BOX_BG};border-radius:8px;">'
            f'<tr><td style="padding:12px 14px;">{inner}</td></tr></table>')


def _who_list(rows: list) -> str:
    """One item per reader, who it is for in bold. A real list without dots (role="list", because
    VoiceOver otherwise drops a list that has none)."""
    items = []
    for who, what, explain in rows:
        inner = f"<b>{_h(who)}</b>" + (f" {_h(what)}" if what else "")
        if explain:
            inner += f'<br><span style="font-size:14px;line-height:20px;color:{MUTED};">{_h(explain)}</span>'
        items.append(f'<li style="margin:0 0 10px;">{inner}</li>')
    return (f'<ul role="list" style="margin:0;padding:0;list-style-type:none;{FONT}font-size:16px;line-height:23px;'
            f'color:{INK};">{"".join(items)}</ul>')


def _document(lang: str, title: str, preheader: str, preheader_lang: str, aria: str, rows: str) -> str:
    """The whole HTML email: one white column, at most 600 px wide (a fixed table for classic Outlook,
    which ignores max-width). "light only" asks mail programs to leave the official colours alone."""
    return (
        "<!DOCTYPE html>"
        f'<html lang="{lang}" dir="ltr" xmlns:o="urn:schemas-microsoft-com:office:office"><head>'
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only">'
        '<meta name="format-detection" content="telephone=no, date=no, address=no, email=no, url=no">'
        '<meta name="x-apple-disable-message-reformatting" content="true">'
        f"<title>{escape(title)}</title>"
        "<!--[if mso]><noscript><xml><o:OfficeDocumentSettings><o:PixelsPerInch>96</o:PixelsPerInch>"
        "</o:OfficeDocumentSettings></xml></noscript><![endif]--></head>"
        f'<body xml:lang="{lang}" style="margin:0;padding:0;background-color:{PAPER};">'
        f'<div lang="{preheader_lang}" dir="ltr" style="display:none;max-height:0;overflow:hidden;mso-hide:all;'
        f'font-size:1px;line-height:1px;">{escape(preheader)}</div>'
        f'<div role="article" aria-label="{escape(aria)}" lang="{lang}" dir="ltr">'
        f'{TABLE} width="100%"><tr><td align="center">'
        f'<!--[if mso]>{TABLE} width="600"><tr><td><![endif]-->'
        f'{TABLE} width="100%" bgcolor="{PAPER}" style="width:100%;max-width:600px;background-color:{PAPER};'
        f'text-align:left;">{_brand_row()}{rows}</table>'
        "<!--[if mso]></td></tr></table><![endif]--></td></tr></table></div></body></html>")


# ── The alert email ──────────────────────────────────────────────────────────
def alert_email(language: str, kind: str, level: str, core: dict, place: Union[str, dict], label: Optional[str],
                zip: str, distance_km: Optional[float], status: Optional[dict], unsubscribe_url: str,
                one_click_url: Optional[str], as_of: datetime, until: Optional[datetime] = None,
                chance: Optional[float] = None, ai: bool = True,
                alerts_url: Optional[str] = None) -> tuple[str, str, str, dict]:
    """One alert email for one subscriber.

    language: the subscriber's preference, "en", "es" or "both".
    kind: "forecast", "sensor_first" or "improving"; level: "orange", "red" or "purple".
    core: the filled core sentences, {"en": ..., "es": ...}, shown word for word; ai: whether the
    model wrote them (then the email says so).
    place: the place label, {"en": "ZIP 75052", "es": "el código postal 75052"} (or one string).
    label: the subscriber's label for this ZIP ("Home", "School", "Work", "Other") or None.
    zip: the ZIP code. distance_km: distance to the nearest sensor when the ZIP uses it, else None.
    status: the ZIP's status now (an alert_status payload, or any dict with "category" or
    "nowcast", and optionally "aqi"), or None: a missing value leaves its words out.
    unsubscribe_url: the visible link, and one_click_url: the List-Unsubscribe headers' address, both
    one_click_url_for(token); a test email with no subscription behind it has another link and None.
    as_of: the local time of the latest readings. For a forecast also until, the local time its window
    ends, and chance, the calibrated probability.
    """
    langs = languages(language)
    both, first = len(langs) == 2, langs[0]
    places = _per_language(place)
    url = alerts_url or alerts_tab_url(zip, language)
    hazardous = kind == "sensor_first" and level == "purple" and category_index(status) == HAZARDOUS
    shown = "hazardous" if hazardous else level
    pct = int(T.format_chance(chance)[:-1]) if kind == "forecast" else None
    words = {lang: _alert_words(lang, kind, shown, core[lang], distance_km, status, as_of, until, pct, ai)
             for lang in langs}
    where = _with_label(_place_name(places[first], first), label, langs)
    subject = _alert_subject(first, kind, shown, places[first], as_of, until, pct)
    preheader = _alert_preheader(langs, kind, shown, words, until, pct)

    html = _document(first, subject, preheader, langs[-1], " / ".join(WORDS[x]["alert"] for x in langs),
                     _alert_rows(langs, kind, shown, status, words, where, url, pct, unsubscribe_url))
    text = _alert_text(langs, words, where, url, unsubscribe_url)
    return subject, html, text, _headers(one_click_url)


def _alert_rows(langs: tuple[str, ...], kind: str, shown: str, status: Optional[dict], words: dict, where: str,
                url: str, pct: Optional[int], unsubscribe_url: str) -> str:
    """The rows of the email's one column."""
    both, first = len(langs) == 2, langs[0]
    color = CATEGORIES[LEVEL_CATEGORY[shown]][2]

    def title(lang: str) -> str:
        """A headline and the lines below it. For bad air in both languages also the first thing to do:
        whoever reads the second language would otherwise have to scroll past the first."""
        own = words[lang]
        out = _heading("h1", own["headline"], 24 if both else 27, 30 if both else 33)
        out += "".join(_p(_h(line), 15, 21, MUTED, margin="4px 0 0") for line in own["lines"])
        if both and kind == "sensor_first":
            out += _p(f"<b>{_h(own['first'][0])}</b> {_h(own['first'][1])}", 16, 23, margin="6px 0 0")
        return _in(lang, out)

    def go(top: int, *which: str) -> str:
        return _row(_button(url, {x: words[x]["button"] for x in which}), top)

    def reading(lang: str) -> str:
        index = category_index(status)
        if words[lang]["reading"] is None:
            return ""
        return _row(_swatch(CATEGORIES[index][2], _in(lang, _p(_h(words[lang]["reading"]), 16, 23))), 14)

    def details(lang: str) -> str:
        own = words[lang]
        box = _row(_in(lang, _box(own["core"], own["notes"])), 14 if kind == "improving" or both else 10)
        heading = _heading("h3" if both else "h2", own["heading"], 18, 24, "0 0 6px") if own["heading"] else ""
        todo = _row(_in(lang, heading + _who_list(own["rows"])), 18)
        if kind == "improving":
            return box + reading(lang) + todo + ("" if both else go(6, lang))
        if both:
            return todo + box
        return go(16, lang) + todo + box if own["button_first"] else todo + go(6, lang) + _row("", 6) + box

    # 1. The top: where, how likely or how bad, when.
    place = _p(_h(where), 16, 22, bold=True, margin="0 0 4px")
    if kind == "forecast":
        rows = _row(place + title(first), 14) + _row(_bar(pct, color), 12)
    elif kind == "sensor_first":
        rows = _frame_row(color, place + title(first), *([title("es")] if both else []))
    else:
        rows = _row(place + title(first), 14)
    if both and kind != "sensor_first":
        rows += _row(title("es"), 12)
    # 2. The rest: for both languages one button, then all of it in English and all of it in Spanish.
    if both:
        rows += go(16, *langs) + _row(_in("es", _p(_h(MORE_IN_SPANISH), 14, 20, MUTED)), 10, 14)
        rows += "".join(_language_row(x) + details(x) + _row("", 6) for x in langs) + _rule_row()
    else:
        rows += details(first)
    # 3. The small print.
    small = "".join(_in(x, _p(_h(T.NOT_MEDICAL[x]), 14, 20, MUTED, margin="0 0 4px")) for x in langs)
    links = [_link(T.GUIDE_URL[x], f'<span lang="{x}">{_h(WORDS[x]["guide"])}</span>') for x in langs]
    links.append(_link(unsubscribe_url, " / ".join(f'<span lang="{x}">{_h(WORDS[x]["unsubscribe"])}</span>' for x in langs)))
    return rows + _row(small + _p("&nbsp;&nbsp; ".join(links), 14, 24, MUTED), 16, 10)


def _alert_text(langs: tuple[str, ...], words: dict, where: str, url: str, unsubscribe_url: str) -> str:
    """The plain-text version: the same words in the same order."""
    both = len(langs) == 2
    button = f"{' / '.join(words[x]['button'] for x in langs)}: {url}"

    def details(lang: str) -> list[str]:
        own = words[lang]
        rows = "\n".join(filter(None, [own["heading"], *(f"- {' '.join(filter(None, row))}" for row in own["rows"])]))
        box = "\n".join(filter(None, [own["core"], " ".join(own["notes"])]))
        if own["heading"] is None:                                     # the alert is over: the box is the news
            return [box, *([own["reading"]] if own["reading"] else []), rows, *([] if both else [button])]
        if both:
            return [rows, box]
        return [button, rows, box] if own["button_first"] else [rows, button, box]

    blocks = []
    for n, lang in enumerate(langs):
        own = words[lang]
        top = [*([where] if n == 0 else []), own["headline"], *own["lines"]]
        if both and own["heading"] and not own["button_first"]:
            top.append(" ".join(own["first"]))
        blocks.append("\n".join(top))
    if both:
        blocks += [button, MORE_IN_SPANISH]
        for lang in langs:
            blocks += [f"{TEXT_RULE}\n{WORDS[lang]['language']}", *details(lang)]
        blocks.append(TEXT_RULE)
    else:
        blocks += details(langs[0])
    blocks.append("\n".join(f"{BRAND}. {T.NOT_MEDICAL[x]}" if n == 0 else T.NOT_MEDICAL[x] for n, x in enumerate(langs)))
    blocks.append("\n".join([*(f"{WORDS[x]['guide']}: {T.GUIDE_URL[x]}" for x in langs),
                             f"{' / '.join(WORDS[x]['unsubscribe'] for x in langs)}: {unsubscribe_url}"]))
    return "\n\n".join(blocks) + "\n"


# ── The sign-up emails: the confirmation and the "already signed up" notice ─
def _zip_items(zips_with_labels) -> list[tuple[str, Optional[str]]]:
    """[(zip, label)] from [{"zip", "label"}], plain ZIP strings, or (zip, label) pairs."""
    items = []
    for z in zips_with_labels:
        if isinstance(z, dict):
            items.append((str(z.get("zip")), z.get("label")))
        elif isinstance(z, (tuple, list)):
            items.append((str(z[0]), z[1] if len(z) > 1 else None))
        else:
            items.append((str(z), None))
    return items


def _zip_names(items: list[tuple[str, Optional[str]]], lang: str) -> list[str]:
    """['ZIP 75212 (Home)'] or ['Código postal 75212 (Casa)']."""
    return [_with_label(WORDS[lang]["zip"].format(zip=z), label, (lang,)) for z, label in items]


def _zip_list(names: list[str]) -> str:
    items = "".join(f'<li style="margin:0 0 4px;">{_h(name)}</li>' for name in names)
    return (f'<ul style="margin:8px 0 0;padding:0 0 0 22px;{FONT}font-size:17px;line-height:24px;font-weight:bold;'
            f'color:{INK};">{items}</ul>')


def _bold_start(pair: tuple[str, str], margin: str = "0") -> str:
    return _p(f"<b>{_h(pair[0])}</b> {_h(pair[1])}", margin=margin)


def _signup_email(langs: tuple[str, ...], key: str, preheader: str, html_blocks: list[str], text_blocks: list[str],
                  one_click_url: str) -> tuple[str, str, str, dict]:
    """A sign-up email from its language blocks, with a rule between them. Someone who never signed up
    may read it, so it names the service and shows no level colour. For "both" the subject starts in
    English, so the preheader is in Spanish, as in an alert."""
    subject = " / ".join(WORDS[lang][key] for lang in langs)
    rows = "".join((_rule_row() if n else "") + _row(_in(lang, block), 16, 16)
                   for n, (lang, block) in enumerate(zip(langs, html_blocks)))
    html = _document(langs[0], subject, preheader, langs[-1], subject, rows)
    text = BRAND + "\n\n" + f"\n\n{TEXT_RULE}\n\n".join(text_blocks) + "\n"
    return subject, html, text, _headers(one_click_url)


def confirmation_email(language: str, zips_with_labels, confirm_url: str,
                       one_click_url: str) -> tuple[str, str, str, dict]:
    """The email that asks a new subscriber to confirm: their ZIP codes and labels, one button, what
    to do if it was not them, and the privacy note, in their language (or both).

    It shows no unsubscribe link: nothing is on yet, and a sign-up that is never confirmed is deleted
    after 7 days. one_click_url (one_click_url_for(token)) is only in the List-Unsubscribe headers."""
    langs = languages(language)
    items = _zip_items(zips_with_labels)
    html_blocks, text_blocks = [], []
    for lang in langs:
        w = WORDS[lang]
        names = _zip_names(items, lang)
        html_blocks.append(
            _heading("h1", w["confirm_subject"], 25, 31, "0 0 8px") + _p(_h(w["confirm_intro"])) + _zip_list(names)
            + f'{TABLE}><tr><td style="padding:12px 0 14px;">{_button(confirm_url, {lang: w["confirm_button"]})}</td></tr></table>'
            + _bold_start(w["confirm_ignore"]) + _p(_h(w["privacy"]), margin="10px 0 0"))
        text_blocks.append("\n\n".join([
            w["confirm_subject"], "\n".join([w["confirm_intro"], *(f"- {name}" for name in names)]),
            f"{w['confirm_button']}: {confirm_url}", " ".join(w["confirm_ignore"]), w["privacy"]]))
    return _signup_email(langs, "confirm_subject", WORDS[langs[-1]]["confirm_intro"] + " " + ", ".join(
        _zip_names(items, langs[-1])) + ".", html_blocks, text_blocks, one_click_url)


def already_signed_up_email(language: str, zips_with_labels,
                            one_click_url: str) -> tuple[str, str, str, dict]:
    """The notice a sign-up sends, instead of a confirmation, when its address is already
    confirmed. Such a sign-up changes nothing, so the notice shows the subscription as it is
    stored: pass its stored language ("en", "es" or "both") and its stored ZIP codes and labels,
    never what the new sign-up asked for. It says that nothing was changed, and how to change the
    ZIP codes, language or level: unsubscribe, then sign up again.

    one_click_url, one_click_url_for(the subscription's own unsubscribe token), is the link of the
    first step and the List-Unsubscribe headers' address. Anyone can type a subscriber's address into
    the sign-up form, and mail scanners open every link, but opening this one deletes nothing: only
    the button on its page does. There is no confirm link: the subscription is confirmed."""
    langs = languages(language)
    items = _zip_items(zips_with_labels)
    html_blocks, text_blocks = [], []
    for lang in langs:
        w = WORDS[lang]
        names = _zip_names(items, lang)
        again = alerts_tab_url(items[0][0] if items else None, lang)
        steps = list(zip(w["notice_steps"], (one_click_url, again)))
        html_steps = "".join(f'<li style="margin:0;">{_link(url, _h(step))}</li>' for step, url in steps)
        html_blocks.append(
            _heading("h1", w["notice_subject"], 25, 31, "0 0 8px") + _p(_h(w["notice_intro"])) + _zip_list(names)
            + _p(_h(w["notice_again"]), margin="10px 0 0") + _bold_start(w["notice_ignore"], "10px 0 0")
            + _p(_h(w["notice_change"]), margin="10px 0 0")
            + f'<ol style="margin:0;padding:0 0 0 24px;{FONT}font-size:16px;line-height:24px;color:{INK};">{html_steps}</ol>')
        text_blocks.append("\n\n".join([
            w["notice_subject"], "\n".join([w["notice_intro"], *(f"- {name}" for name in names)]), w["notice_again"],
            " ".join(w["notice_ignore"]),
            "\n".join([w["notice_change"], *(f"{n}. {step}: {url}" for n, (step, url) in enumerate(steps, 1))])]))
    preheader = (WORDS["es"]["notice_subject"] + ". " if len(langs) == 2 else "") + WORDS[langs[-1]]["notice_again"]
    return _signup_email(langs, "notice_subject", preheader, html_blocks, text_blocks, one_click_url)
