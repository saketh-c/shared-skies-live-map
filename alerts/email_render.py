"""The emails of Shared Skies Alerts: an alert for one subscriber, and the two sign-up emails (the
confirmation, and the "already signed up" notice that a sign-up with an already confirmed address
gets instead).

All of them have HTML and plain-text versions, the AQI colour bar, and links to the Alerts tab and
the map (spec Phase 4: "Each email has ..."). Each function returns (subject, html, text, headers):
* subject: in the subscriber's language; for "both", the English subject, " / ", the Spanish one.
  Alert subjects come from templates.subject.
* html: simple inline-styled markup (tables, no <style> block, no images, no scripts) that Gmail and
  other clients show as intended. Every inserted value is escaped with html.escape.
* text: the plain-text version, with the same words.
* headers: List-Unsubscribe and List-Unsubscribe-Post (RFC 2369 and RFC 8058), which mail clients
  use for their own unsubscribe button. Their address is one_click_url_for(token), not the footer's
  link: a POST there, which is what a mail program sends, deletes the subscription at once, but a
  GET deletes nothing and only shows a page with one button that POSTs. Anti-spam software often
  fetches the URLs in mail headers on its own (RFC 8058, section 1), and that must not unsubscribe
  anyone.

The two sign-up emails have these headers but no unsubscribe link in their bodies: mail security
scanners open every link in an email, and GET /unsubscribe deletes at once, so a visible link could
delete a sign-up before the person confirms it, or delete a subscription because someone else
typed its address into the sign-up form. Alert emails keep the visible link (unsubscribe_url_for,
which deletes on GET, as the spec says): it is part of the spec's footer.

An alert in each language is templates.compose(...) word for word: the core sentences, EPA's
protective steps, the distance note when the nearest sensor is more than 2 km away, and the footer
with the unsubscribe link. Each language block also gets the subscriber's ZIP code and label, the
air now, and links to the Alerts tab and the map (just before the footer). The HTML starts with the
AQI colour bar: EPA's six categories in their official colours, the current one marked. For "both",
the English block comes first, then a rule, then the Spanish block.

The web service imports this module: standard library and alerts.templates only (no numpy).
"""
from __future__ import annotations

import math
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
LEVEL_COLORS = {"orange": "#FF7E00", "red": "#FF0000", "purple": "#8F3F97"}
ZIP_LABELS_ES = {"Home": "Casa", "School": "Escuela", "Work": "Trabajo", "Other": "Otro"}

FONT = "Arial,Helvetica,sans-serif"
INK, MUTED, LINK = "#0f172a", "#475569", "#0369a1"
PAGE_BG, BAND_BG, BOX_BG, RULE = "#f1f5f9", "#0a1020", "#f8fafc", "#cbd5e1"
TEXT_RULE = "-" * 40

# Stands in for the unsubscribe link while a block is escaped, then becomes the <a> tag.
_UNSUB = "\ue000unsubscribe-link\ue000"

WORDS = {
    "en": {
        "zip_line": "Your ZIP code: {zip}",
        "now": "Now: {name}",
        "aqi": "AQI {aqi}",
        "nowcast": "PM2.5 NowCast {nowcast} µg/m³",
        "see": "See the air near you:",
        "alerts_tab": "Alerts tab",
        "map": "Map",
        "confirm_subject": "Confirm your Shared Skies air alerts",
        "confirm_heading": "Confirm your air alerts",
        "confirm_intro": ("Thank you for signing up for Shared Skies Alerts. Please confirm your email "
                          "address to start getting air alerts for these ZIP codes:"),
        "confirm_button": "Confirm my alerts",
        "confirm_fallback": "If the button does not work, open this link:",
        "confirm_wait": ("We will not send you anything else until you confirm. If you did not sign up, "
                         "you can ignore this email: sign-ups that are never confirmed are deleted "
                         "after 7 days."),
        "privacy": ("We only keep your email and ZIP codes. No account, no password. Unsubscribe "
                    "anytime and your info is deleted."),
        "notice_subject": "You are already signed up for Shared Skies Alerts",
        "notice_intro": "This email address is already signed up for air alerts for:",
        "notice_again": "Someone, maybe you, asked to sign it up again, so nothing was changed.",
        "notice_change": ("To change your ZIP codes, language or alert level, unsubscribe and then sign up "
                          "again: use your mail program's Unsubscribe button, or the unsubscribe link at "
                          "the bottom of any alert email."),
        "notice_ignore": "If this was not you, you can ignore this email.",
    },
    "es": {
        "zip_line": "Su código postal: {zip}",
        "now": "Ahora: {name}",
        "aqi": "ICA {aqi}",
        "nowcast": "NowCast de PM2.5: {nowcast} µg/m³",
        "see": "Vea el aire cerca de usted:",
        "alerts_tab": "Pestaña de alertas",
        "map": "Mapa",
        "confirm_subject": "Confirme sus alertas del aire de Shared Skies",
        "confirm_heading": "Confirme sus alertas del aire",
        "confirm_intro": ("Gracias por inscribirse en Shared Skies Alerts. Confirme su correo electrónico "
                          "para empezar a recibir alertas del aire para estos códigos postales:"),
        "confirm_button": "Confirmar mis alertas",
        "confirm_fallback": "Si el botón no funciona, abra este enlace:",
        "confirm_wait": ("No le enviaremos nada más hasta que confirme. Si usted no se inscribió, puede "
                         "ignorar este correo: las inscripciones que no se confirman se borran después "
                         "de 7 días."),
        "privacy": ("Solo guardamos su correo electrónico y sus códigos postales. Sin cuenta y sin "
                    "contraseña. Cancele su suscripción cuando quiera y su información se borrará."),
        "notice_subject": "Su correo ya está inscrito en Shared Skies Alerts",
        "notice_intro": "Su correo ya está inscrito para recibir alertas del aire para:",
        "notice_again": "Alguien, tal vez usted, pidió inscribirlo de nuevo, así que no se cambió nada.",
        "notice_change": ("Para cambiar sus códigos postales, el idioma o el nivel de alerta, cancele la "
                          "suscripción y luego inscríbase de nuevo: use el botón para cancelar la "
                          "suscripción de su programa de correo, o el enlace para cancelar la suscripción "
                          "al final de cualquier correo de alerta."),
        "notice_ignore": "Si no fue usted, puede ignorar este correo.",
    },
}


# ── URLs ─────────────────────────────────────────────────────────────────────
def alerts_tab_url(zip: str) -> str:
    """The Alerts tab opened on one ZIP code."""
    return f"{C.public_base_url()}/?tab=alerts&zip={quote(str(zip))}"


def map_page_url() -> str:
    """The map (the site's home page)."""
    return f"{C.public_base_url()}/"


def confirm_url_for(token: str) -> str:
    return f"{C.api_base_url()}/api/alerts/confirm?token={quote(token)}"


def unsubscribe_url_for(token: str) -> str:
    """The unsubscribe link in an alert email's footer: a GET deletes the subscription at once
    (the spec's one-click rule)."""
    return f"{C.api_base_url()}/api/alerts/unsubscribe?token={quote(token)}"


def one_click_url_for(token: str) -> str:
    """The address in the List-Unsubscribe headers: a POST deletes the subscription at once (what
    a mail program sends, RFC 8058); a GET deletes nothing and shows a page with one button that
    POSTs."""
    return f"{C.api_base_url()}/api/alerts/unsubscribe/one-click?token={quote(token)}"


def unsubscribe_headers(one_click_url: Optional[str]) -> dict:
    """One-click unsubscribe headers (RFC 2369 and RFC 8058) for one_click_url_for(token), or no
    headers without one (a test email with no subscription behind it)."""
    if not one_click_url:
        return {}
    return {"List-Unsubscribe": f"<{one_click_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


# ── Small helpers ────────────────────────────────────────────────────────────
def languages(language: str) -> tuple[str, ...]:
    """("en",), ("es",) or ("en", "es") for a subscriber's language preference."""
    if language == "both":
        return ("en", "es")
    if language in ("en", "es"):
        return (language,)
    raise ValueError(f"unknown language preference {language!r}")


def _per_language(value: Union[str, dict]) -> dict:
    return {"en": value, "es": value} if isinstance(value, str) else value


def _label(label: Optional[str], lang: str) -> Optional[str]:
    if not label:
        return None
    return ZIP_LABELS_ES.get(label, label) if lang == "es" else label


def _truncate1(x: float) -> float:
    return math.floor(round(x * 10.0, 6)) / 10.0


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
    nowcast = status.get("nowcast")
    if isinstance(nowcast, (int, float)) and not isinstance(nowcast, bool) and math.isfinite(nowcast):
        c = _truncate1(max(float(nowcast), 0.0))
        return next(i for i, row in enumerate(CATEGORIES) if c <= row[1])
    return None


def _now_line(status: Optional[dict], index: Optional[int], lang: str) -> Optional[str]:
    """'Now: Moderate, AQI 64 (PM2.5 NowCast 18.2 µg/m³).' or None when the category is unknown."""
    if index is None:
        return None
    w = WORDS[lang]
    line = w["now"].format(name=CATEGORIES[index][3 if lang == "en" else 4])
    aqi = status.get("aqi")
    if isinstance(aqi, (int, float)) and not isinstance(aqi, bool) and math.isfinite(aqi):
        line += ", " + w["aqi"].format(aqi=int(round(aqi)))
    nowcast = status.get("nowcast")
    if isinstance(nowcast, (int, float)) and not isinstance(nowcast, bool) and math.isfinite(nowcast):
        # Truncated like the category (EPA truncates the NowCast to 0.1); rounding could show 35.5
        # next to "Moderate" for a NowCast of 35.46.
        shown = _truncate1(max(float(nowcast), 0.0))
        line += " (" + w["nowcast"].format(nowcast=f"{shown:.1f}") + ")"
    return line + "."


def _zip_line(zip: str, label: Optional[str], lang: str) -> str:
    line = WORDS[lang]["zip_line"].format(zip=zip)
    shown = _label(label, lang)
    return f"{line} ({shown})" if shown else line


# ── HTML pieces (inline styles only) ─────────────────────────────────────────
def _a(url: str, label: str, extra_style: str = "") -> str:
    return (f'<a href="{escape(url)}" style="color:{LINK};text-decoration:underline;{extra_style}">'
            f"{escape(label)}</a>")


def _p(inner_html: str, style: str = "") -> str:
    return f'<p style="margin:0 0 16px 0;{style}">{inner_html}</p>'


def _rule_html() -> str:
    return f'<hr style="border:0;border-top:1px solid {RULE};margin:24px 0;">'


def _box(inner_html: str, color: str) -> str:
    return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            'style="margin:0 0 16px 0;"><tr>'
            f'<td style="padding:12px 16px;background-color:{BOX_BG};border-left:4px solid {color};'
            f'font-family:{FONT};font-size:15px;line-height:22px;color:{INK};">{inner_html}</td>'
            "</tr></table>")


def _footer_html(footer_text: str, unsubscribe_url: str) -> str:
    """The footer escaped, with the unsubscribe placeholder turned into a link."""
    inner = escape(footer_text).replace(
        escape(_UNSUB), _a(unsubscribe_url, unsubscribe_url, "word-break:break-all;"))
    return f'<p style="margin:16px 0 0 0;font-size:13px;line-height:20px;color:{MUTED};">{inner}</p>'


def aqi_bar_html(index: Optional[int], langs: tuple[str, ...] = ("en",)) -> str:
    """A horizontal bar of the six AQI colours; the current category (if known) gets a dark
    border and a triangle under it."""
    bar, marks = [], []
    for i, (_key, _top, color, name_en, name_es) in enumerate(CATEGORIES):
        title = " / ".join(name_en if lang == "en" else name_es for lang in langs)
        current = i == index
        border = f"border:3px solid {INK};" if current else ""
        bar.append(f'<td width="16%" title="{escape(title)}" style="background-color:{color};height:16px;'
                   f'font-size:0;line-height:0;{border}">&nbsp;</td>')
        marks.append(f'<td align="center" style="font-family:{FONT};font-size:14px;line-height:16px;'
                     f'color:{INK};padding-top:2px;">{"&#9650;" if current else "&nbsp;"}</td>')
    return ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            'style="table-layout:fixed;border-collapse:collapse;margin:0 0 16px 0;">'
            f'<tr>{"".join(bar)}</tr><tr>{"".join(marks)}</tr></table>')


def _document(lang: str, title: str, preheader: str, body_html: str) -> str:
    """The whole HTML email around the inner content: a dark band with the name, a white card."""
    return (
        "<!DOCTYPE html>"
        f'<html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">'
        f"<title>{escape(title)}</title></head>"
        f'<body style="margin:0;padding:0;background-color:{PAGE_BG};">'
        f'<div style="display:none;max-height:0;overflow:hidden;">{escape(preheader)}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="background-color:{PAGE_BG};"><tr><td align="center" style="padding:24px 12px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="max-width:600px;background-color:#ffffff;">'
        f'<tr><td style="background-color:{BAND_BG};color:#ffffff;padding:16px 24px;font-family:{FONT};'
        'font-size:18px;line-height:24px;font-weight:bold;">Shared Skies Alerts</td></tr>'
        f'<tr><td style="padding:24px;font-family:{FONT};font-size:16px;line-height:24px;color:{INK};">'
        f"{body_html}</td></tr>"
        "</table></td></tr></table></body></html>"
    )


# ── The alert email ──────────────────────────────────────────────────────────
def _compose_parts(core: str, lang: str, kind: str, level: str, unsubscribe_link: str,
                   distance_km: Optional[float]) -> tuple[list[str], Optional[str], Optional[str], str]:
    """templates.compose(...) taken apart into (core paragraphs, steps or None, distance note or
    None, footer), so each part can be styled on its own. compose's order is core, steps, note,
    footer, so the footer, the note and the steps are taken off the end in that order."""
    parts = T.compose(core, lang, kind, level, unsubscribe_link, distance_km).split("\n\n")
    footer = parts.pop()
    expected = {
        "note": (T.DISTANCE_NOTE[lang].format(km=T.format_km(distance_km))
                 if distance_km is not None and distance_km > C.DISTANCE_NOTE_KM else None),
        "steps": T.STEPS[level][lang] if kind != "improving" else None,
    }
    found: dict[str, str] = {}
    for name, known in expected.items():
        if known is not None and parts and parts[-1] == known:
            found[name] = parts.pop()
    return parts, found.get("steps"), found.get("note"), footer


def alert_email(language: str, kind: str, level: str, core: dict, place: Union[str, dict],
                label: Optional[str], zip: str, distance_km: Optional[float], status: Optional[dict],
                unsubscribe_url: str, one_click_url: Optional[str], alerts_url: Optional[str] = None,
                map_url: Optional[str] = None) -> tuple[str, str, str, dict]:
    """One alert email for one subscriber.

    language: the subscriber's preference, "en", "es" or "both".
    kind: "forecast", "sensor_first" or "improving"; level: "orange", "red" or "purple".
    core: the filled core sentences, {"en": ..., "es": ...} (from the model or the template).
    place: the place label, {"en": "West Dallas", "es": "West Dallas"} (or one string for both).
    label: the subscriber's label for this ZIP ("Home", "School", "Work", "Other") or None.
    zip: the ZIP code. distance_km: distance to the nearest sensor when the ZIP uses it, else None.
    status: the ZIP's status now (an alert_status payload, or any dict with "category" or
    "nowcast", and optionally "aqi"), or None.
    unsubscribe_url: unsubscribe_url_for(token), the footer's link. one_click_url:
    one_click_url_for(token), for the List-Unsubscribe headers, or None for no such headers (a test
    email with no subscription behind it). alerts_url and map_url default to the Alerts tab on this
    ZIP and the map, under PUBLIC_BASE_URL.
    """
    langs = languages(language)
    places = _per_language(place)
    alerts_url = alerts_url or alerts_tab_url(zip)
    map_url = map_url or map_page_url()
    subject = " / ".join(T.subject(kind, places[lang], lang) for lang in langs)
    index = category_index(status)
    box_color = LEVEL_COLORS.get(level, RULE)

    text_blocks, html_blocks = [], []
    for lang in langs:
        w = WORDS[lang]
        core_parts, steps, note, footer = _compose_parts(core[lang], lang, kind, level, unsubscribe_url,
                                                         distance_km)
        footer_marked = _compose_parts(core[lang], lang, kind, level, _UNSUB, distance_km)[3]
        info = [_zip_line(zip, label, lang)]
        now_line = _now_line(status, index, lang)
        if now_line:
            info.append(now_line)

        text = [*core_parts, "\n".join(info)]
        text += [steps] if steps else []
        text += [note] if note else []
        text += [f"{w['alerts_tab']}: {alerts_url}\n{w['map']}: {map_url}", footer]
        text_blocks.append("\n\n".join(text))

        parts = [_p(escape(c), "font-size:18px;line-height:26px;font-weight:bold;") for c in core_parts]
        parts.append(_p("<br>".join(escape(x) for x in info), f"font-size:14px;line-height:20px;color:{MUTED};"))
        if steps:
            parts.append(_box(escape(steps), box_color))
        if note:
            parts.append(_p(escape(note), f"color:{MUTED};"))
        parts.append(_p(f"{escape(w['see'])} {_a(alerts_url, w['alerts_tab'])} &middot; {_a(map_url, w['map'])}"))
        parts.append(_footer_html(footer_marked, unsubscribe_url))
        html_blocks.append(f'<div lang="{lang}">{"".join(parts)}</div>')

    text = f"\n\n{TEXT_RULE}\n\n".join(text_blocks)
    body = aqi_bar_html(index, langs) + _rule_html().join(html_blocks)
    html = _document(langs[0], subject, core[langs[0]].strip()[:140], body)
    return subject, html, text, unsubscribe_headers(one_click_url)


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


def _zip_item_text(zip: str, label: Optional[str], lang: str) -> str:
    shown = _label(label, lang)
    return f"{zip} ({shown})" if shown else zip


def _button(url: str, label: str) -> str:
    return ('<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 16px 0;">'
            f'<tr><td style="background-color:{LINK};border-radius:6px;">'
            f'<a href="{escape(url)}" style="display:inline-block;padding:12px 20px;font-family:{FONT};'
            f'font-size:16px;line-height:20px;font-weight:bold;color:#ffffff;text-decoration:none;">'
            f"{escape(label)}</a></td></tr></table>")


def _heading_html(text: str) -> str:
    return (f'<h1 style="margin:0 0 16px 0;font-family:{FONT};font-size:22px;line-height:28px;color:{INK};">'
            f"{escape(text)}</h1>")


def _zip_list_text(intro: str, zip_texts: list[str]) -> str:
    """The intro line, then one "- 75212 (Home)" line per ZIP code."""
    return intro + "\n" + "\n".join(f"- {t}" for t in zip_texts)


def _zip_list_html(zip_texts: list[str]) -> str:
    items = "".join(f'<li style="margin:0 0 4px 0;">{escape(t)}</li>' for t in zip_texts)
    return f'<ul style="margin:0 0 16px 0;padding-left:24px;">{items}</ul>'


def _signup_links(items: list[tuple[str, Optional[str]]]) -> tuple[str, str]:
    """(Alerts tab URL, map URL) for a sign-up email: the tab opens on the first ZIP code, or on
    no ZIP code when there is none."""
    alerts_url = alerts_tab_url(items[0][0]) if items else f"{C.public_base_url()}/?tab=alerts"
    return alerts_url, map_page_url()


def _links_text(w: dict, alerts_url: str, map_url: str) -> str:
    return f"{w['alerts_tab']}: {alerts_url}\n{w['map']}: {map_url}"


def _links_html(w: dict, alerts_url: str, map_url: str) -> str:
    return _p(f"{escape(w['see'])} {_a(alerts_url, w['alerts_tab'])} &middot; {_a(map_url, w['map'])}")


def _signup_email(langs: tuple[str, ...], subject: str, preheader: str, text_blocks: list[str],
                  html_blocks: list[str], one_click_url: str) -> tuple[str, str, str, dict]:
    """A sign-up email from its language blocks: in the text, the blocks with a rule between
    them; in the HTML, the AQI colour bar (nothing marked: there is no reading to show), then the
    blocks with a rule between them. The headers carry one_click_url, which the body never shows."""
    text = f"\n\n{TEXT_RULE}\n\n".join(text_blocks)
    body = aqi_bar_html(None, langs) + _rule_html().join(html_blocks)
    html = _document(langs[0], subject, preheader, body)
    return subject, html, text, unsubscribe_headers(one_click_url)


def confirmation_email(language: str, zips_with_labels, confirm_url: str,
                       one_click_url: str) -> tuple[str, str, str, dict]:
    """The email that asks a new subscriber to confirm: their ZIP codes and labels, the confirm
    link and the privacy note, in their language (or both). Like every email (spec Phase 4), it
    also has the AQI colour bar (nothing marked: there is no reading yet) and links to the Alerts
    tab (on the first ZIP code) and the map.

    It shows no unsubscribe link. Mail security scanners open every link in an email, and
    GET /unsubscribe deletes at once (the spec's one-click rule), so a visible link would let a
    scanner delete the sign-up before the person could confirm it. one_click_url
    (one_click_url_for(token)) goes only into the List-Unsubscribe headers: mail clients POST to it
    when the reader asks them to unsubscribe, and a GET there, such as anti-spam software fetching
    the header's URL, deletes nothing. Someone who never signed up can ignore the email: unconfirmed
    sign-ups are deleted after 7 days."""
    langs = languages(language)
    items = _zip_items(zips_with_labels)
    subject = " / ".join(WORDS[lang]["confirm_subject"] for lang in langs)
    alerts_url, map_url = _signup_links(items)

    text_blocks, html_blocks = [], []
    for lang in langs:
        w = WORDS[lang]
        zip_texts = [_zip_item_text(z, label, lang) for z, label in items]
        text_blocks.append("\n\n".join([
            w["confirm_heading"],
            _zip_list_text(w["confirm_intro"], zip_texts),
            f"{w['confirm_button']}: {confirm_url}",
            w["confirm_wait"],
            w["privacy"],
            _links_text(w, alerts_url, map_url),
        ]))
        html_blocks.append(
            f'<div lang="{lang}">'
            + _heading_html(w["confirm_heading"])
            + _p(escape(w["confirm_intro"]), "margin-bottom:8px;")
            + _zip_list_html(zip_texts)
            + _button(confirm_url, w["confirm_button"])
            + _p(f'{escape(w["confirm_fallback"])} {_a(confirm_url, confirm_url, "word-break:break-all;")}',
                 f"font-size:14px;line-height:20px;color:{MUTED};")
            + _p(escape(w["confirm_wait"]))
            + _p(escape(w["privacy"]), "font-weight:bold;")
            + _links_html(w, alerts_url, map_url)
            + "</div>")
    return _signup_email(langs, subject, WORDS[langs[0]]["confirm_intro"], text_blocks, html_blocks,
                         one_click_url)


def already_signed_up_email(language: str, zips_with_labels,
                            one_click_url: str) -> tuple[str, str, str, dict]:
    """The notice a sign-up sends, instead of a confirmation, when its address is already
    confirmed. Such a sign-up changes nothing, so the notice shows the subscription as it is
    stored: pass its stored language ("en", "es" or "both") and its stored ZIP codes and labels,
    never what the new sign-up asked for. It says that nothing was changed, and that the way to
    change the ZIP codes, language or level is to unsubscribe and then sign up again.

    Like the confirmation email it has the AQI colour bar (nothing marked) and links to the Alerts
    tab (on the first ZIP code) and the map, every inserted value is escaped, and it shows no
    unsubscribe link: anyone can type a subscriber's address into the sign-up form, and a mail
    scanner that opened a visible link would delete the subscription (GET /unsubscribe deletes at
    once). one_click_url, one_click_url_for(the subscription's own unsubscribe token), goes only
    into the List-Unsubscribe headers, where a GET deletes nothing. There is no confirm link
    either: the subscription is confirmed."""
    langs = languages(language)
    items = _zip_items(zips_with_labels)
    subject = " / ".join(WORDS[lang]["notice_subject"] for lang in langs)
    alerts_url, map_url = _signup_links(items)

    text_blocks, html_blocks = [], []
    for lang in langs:
        w = WORDS[lang]
        zip_texts = [_zip_item_text(z, label, lang) for z, label in items]
        text_blocks.append("\n\n".join([
            w["notice_subject"],
            _zip_list_text(w["notice_intro"], zip_texts),
            w["notice_again"],
            w["notice_change"],
            w["notice_ignore"],
            _links_text(w, alerts_url, map_url),
        ]))
        html_blocks.append(
            f'<div lang="{lang}">'
            + _heading_html(w["notice_subject"])
            + _p(escape(w["notice_intro"]), "margin-bottom:8px;")
            + _zip_list_html(zip_texts)
            + _p(escape(w["notice_again"]))
            + _p(escape(w["notice_change"]))
            + _p(escape(w["notice_ignore"]))
            + _links_html(w, alerts_url, map_url)
            + "</div>")
    return _signup_email(langs, subject, WORDS[langs[0]]["notice_again"], text_blocks, html_blocks,
                         one_click_url)
