"""Preflight pronunciation for optional pilot backends before issuing a link."""

from __future__ import annotations

from functools import lru_cache
import re
import unicodedata
from pathlib import Path

_NUMBER = re.compile(
    r"(?P<phone>0\d{1,2}-\d{3}-?\d{4})(?!\d)"
    r"|(?P<hour>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)(?!\d)"
    r"|(?P<prefix>[₪$]\s*)?(?P<sign>(?<![\w-])[-−])?(?P<whole>\d{1,3}(?:,\d{3})+|\d+)"
    r"(?:\.(?P<fraction>\d+))?(?P<suffix>\s*[%₪$])?"
)
_UNITS = {"₪": ("שקל", "שקלים"), "$": ("דולר", "דולרים"), "%": ("אחוז", "אחוזים")}


def _say_number(match):
    from num2words import num2words

    def cardinal(value, gender="f"):
        return num2words(int(value), lang="he", gender=gender)

    def digits(value):
        return " ".join(cardinal(c) for c in value)

    if match["phone"]:
        return " " + digits(match["phone"].replace("-", "")) + " "
    if match["hour"]:
        minute = int(match["minute"])
        return (
            " "
            + cardinal(match["hour"])
            + (" ו" + cardinal(minute) if minute else " בדיוק")
            + " "
        )
    unit = (match["prefix"] or match["suffix"] or "").strip()
    whole = match["whole"].replace(",", "")
    if len(whole) > 9 or (len(whole) > 1 and whole.startswith("0")):
        spoken = digits(whole)
    else:
        spoken = cardinal(whole, "m" if unit else "f")
    if match["fraction"]:
        spoken += " נקודה " + digits(match["fraction"])
    if unit:
        singular, plural = _UNITS[unit]
        if whole == "1" and not match["fraction"]:
            spoken = singular + " אחד"
        elif whole == "2" and not match["fraction"]:
            spoken = "שני " + plural
        else:
            spoken += " " + plural
    return " " + ("מינוס " if match["sign"] else "") + spoken + " "


def hebrew_text(text: str) -> str:
    # ReNikud takes unpointed text and passes digits and symbols through unchanged.
    # A Hebrew prefix (ב-10) is not a minus sign. Preserve hyphenated
    # phone numbers and calendar dates when expanding ordinary short ranges.
    text = re.sub(r"(?<=[א-ת])[-־](?=\d)", " ", text)
    text = re.sub(r"(?<![\d-])([1-9]\d?)[–-](\d{1,2})(?![\d-])", r"\1 עד \2", text)
    text = _NUMBER.sub(_say_number, text)
    text = text.translate(
        str.maketrans(
            {
                "—": ",",
                "–": ",",
                "…": "...",
                "־": "-",
                "׳": "'",
                "״": '"',
                "’": "'",
                "“": '"',
                "”": '"',
                "/": " חלקי ",
                "+": " פלוס ",
                "=": " שווה ",
            }
        )
    )
    out = []
    for char in unicodedata.normalize("NFD", text):
        if unicodedata.combining(char) or unicodedata.category(char) in {"Cf", "Mn"}:
            continue
        if "א" <= char <= "ת" or char in " !'(),-.:;?\"":
            out.append(char)
        elif char.isspace() or unicodedata.category(char) in {
            "So",
            "Ps",
            "Pe",
            "Po",
            "Pc",
        }:
            if char in "%#":
                raise ValueError("Spell out standalone numeric symbols in Hebrew")
            out.append(" ")
        else:
            raise ValueError("Spell out unsupported symbols in Hebrew")
    return re.sub(r" +([.,?!:;])", r"\1", " ".join("".join(out).split()))


@lru_cache(maxsize=1)
def _processor(root: Path):
    from supertonic.core import UnicodeProcessor

    return UnicodeProcessor(str(root / "super/onnx/unicode_indexer.json"))


def check_supertonic(text: str, root: Path):
    if not _processor(root).validate_text(text)[0]:
        raise ValueError("Unsupported character for Supertonic")
