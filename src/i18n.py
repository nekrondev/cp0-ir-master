#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""UI language support: Simplified Chinese (source language) and English.

The Chinese source string is the message id, so the Chinese UI needs no
catalog. Key names, categories and brands are also *identifiers* (saved files,
alias tables, code-library matching). They stay Chinese in memory and on disk
and are translated only when drawn. Saved remotes therefore survive a change
of system language.

Language choice, first match wins:
  0. the choice saved in the app (中文 / English); "auto" goes on with 1.
  1. CP0_IR_LANG=zh|en (manual override)
  2. LC_ALL, LC_MESSAGES, LANG from the environment (plus LANGUAGE)
  3. /etc/default/locale, /etc/locale.conf (launcher started without a locale)
  4. English
"""

import os
import re

from cp0_brands_en import BRANDS
from i18n_en import CHIPS, MESSAGES, NAMES

LOCALE_FILES = ("/etc/default/locale", "/etc/locale.conf")
_VARS = ("LC_ALL", "LC_MESSAGES", "LANG")

_HAN = re.compile("[㐀-鿿]")
_SEP = re.compile("([\\s·/#\"“”「」【】：:,，()（）…\\[\\]]+)")
_SINGULAR = re.compile(r"(?<![\d/.])1 (key|code|set|hit|type)s\b")
_PREFIX = {"键": "Key", "设备": "Device", "品牌": "Brand"}
_COUNT = re.compile(r"^(\d+)(键|段|码)$")
_NUMBERED = re.compile(r"^(键|设备|品牌)(\d+)$")


def _read_locale_file(path):
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, sep, value = line.strip().partition("=")
                if sep and not key.startswith("#"):
                    key = key.replace("export ", "").strip()
                    out[key] = value.strip().strip("\"'")
    except OSError:
        pass
    return out


def _is_chinese(tag):
    lang = re.split(r"[_.@-]", tag.strip().lower(), maxsplit=1)[0]
    return lang in ("zh", "cmn", "chinese")


def _from_settings(values):
    """'zh' / 'en', or None when no locale is configured at all."""
    locale = next((values[v] for v in _VARS if values.get(v)), "")
    if not locale:
        return None
    # As in gettext, LANGUAGE has priority unless the locale is C/POSIX.
    if locale.split(".")[0].upper() not in ("C", "POSIX"):
        preferred = (values.get("LANGUAGE") or "").split(":")[0]
        locale = preferred or locale
    return "zh" if _is_chinese(locale) else "en"


def detect(env=None, files=LOCALE_FILES):
    env = os.environ if env is None else env
    forced = (env.get("CP0_IR_LANG") or "").strip()
    if forced:
        return "zh" if _is_chinese(forced) else "en"
    found = _from_settings(env)
    for path in files:
        if found:
            break
        found = _from_settings(_read_locale_file(path))
    return found or "en"


LANG = detect()


def set_language(lang):
    global LANG
    LANG = "zh" if lang == "zh" else "en"


# Saved setting: "auto" follows the system, "zh" and "en" are fixed
CHOICES = ("auto", "zh", "en")


def apply(choice):
    """Use a saved choice; anything unknown counts as "auto". Returns the language now used."""
    set_language(choice if choice in ("zh", "en") else detect())
    return LANG


def choice_label(choice):
    """Name of a choice for the UI; the languages are named in their own language."""
    if choice == "zh":
        return "中文"
    if choice == "en":
        return "English"
    return tr("自动（%s）") % ("中文" if LANG == "zh" else "English")


def is_english():
    return LANG == "en"


def add_brand(name, english):
    """Remember the English name the code library supplies for a brand."""
    if name and english and _HAN.search(name) and not _HAN.search(english):
        BRANDS.setdefault(name, english)


def _name(text):
    """English for one identifier, or None if it is unknown."""
    hit = NAMES.get(text) or BRANDS.get(text)
    if hit:
        return hit
    m = _COUNT.match(text)
    if m:
        return "%s %s" % (m.group(1), NAMES[m.group(2)])
    m = _NUMBERED.match(text)
    if m:
        return "%s %s" % (_PREFIX[m.group(1)], m.group(2))
    return None


def _compose(text):
    """Translate the known names inside a composed label, longest run first.

    Only whole segments are replaced, never parts of an unknown word.
    """
    parts = _SEP.split(text)
    out, i = [], 0
    while i < len(parts):
        if _HAN.search(parts[i]):
            for end in range(len(parts), i, -1):
                hit = _name("".join(parts[i:end]))
                if hit:
                    out.append(hit)
                    i = end
                    break
            else:
                out.append(parts[i])
                i += 1
        else:
            out.append(parts[i])
            i += 1
    return "".join(out)


def tr(text):
    """Text for the active language. Safe to apply more than once."""
    if LANG != "en" or not isinstance(text, str) or not _HAN.search(text):
        return text
    hit = MESSAGES.get(text) or _name(text)
    if hit:
        return hit
    return " · ".join(MESSAGES.get(chunk) or _compose(chunk)
                      for chunk in text.split(" · "))


def polish(text):
    """"1 keys" -> "1 key" in finished English text."""
    return _SINGULAR.sub(r"1 \1", text) if isinstance(text, str) else text


def tr_chip(text):
    """Short form for the 26 px list chips."""
    return CHIPS.get(text) or tr(text) if LANG == "en" else text


def search_key(name):
    """Lower-case English name for type-to-search; empty in Chinese mode."""
    if LANG != "en":
        return ""
    english = tr(str(name or ""))
    return "" if _HAN.search(english) else english.lower()
