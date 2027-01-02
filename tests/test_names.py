"""Text that other people typed loses what nobody can see, and no more.

The odd characters are escapes, so that a reader of this file can see them.
"""

import sys
import unicodedata

import pytest

from open_mcp.names import clean

ZWNJ, ZWJ = "\u200c", "\u200d"

# Unicode's own list of what a font shows nothing for: the property
# Default_Ignorable_Code_Point in DerivedCoreProperties.txt.
IGNORABLE = [
    *(0x00AD, 0x034F, 0x061C, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x3164, 0xFEFF),
    *range(0x180B, 0x1810),
    *range(0x200B, 0x2010),
    *range(0x202A, 0x202F),
    *range(0x2060, 0x2070),
    *range(0xFE00, 0xFE10),
    *(0xFFA0, *range(0xFFF0, 0xFFF9)),
    *range(0x1BCA0, 0x1BCA4),
    *range(0x1D173, 0x1D17B),
    *range(0xE0000, 0xE1000),
]
# Characters with ink in no font: braille, music, hieroglyphs, and Khitan.
BLANK = [0x2800, 0x1D159, 0x13441, 0x13442, 0x16FE4]
# Unicode keeps these planes for ideographs, and adds some nearly every year, so
# Python may not know the newest. The last two of a plane are never characters.
IDEOGRAPHS = {*range(0x20000, 0x2FFFE), *range(0x30000, 0x3FFFE)}


def test_every_character_is_kept_dropped_or_a_space() -> None:
    dropped = {*IGNORABLE, *BLANK}
    wrong = []
    for number in range(sys.maxunicode + 1):
        character = chr(number)
        if character.isspace():
            expected = "a b"
        elif number in IDEOGRAPHS:
            expected = f"a{character}b"
        elif number in dropped or unicodedata.category(character)[0] == "C":
            expected = "ab"
        else:
            expected = f"a{character}b"
        if clean(f"a{character}b") != expected:
            wrong.append(f"{number:04X}")
    assert wrong == []


NAMES = {
    "Persian with ZWNJ": "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
    "Persian with a vowel mark before ZWNJ": "\u0645\u06cc\u0650\u200c\u062e\u0648",
    "Sinhala with ZWJ": "\u0dc1\u0dca\u200d\u0dbb\u0dd3",
    "Bengali with ZWJ before the virama": "\u09b0\u200d\u09cd\u09af\u09be",
    "Bengali with ZWNJ": "\u0989\u09a6\u09cd\u200c\u09af\u09cb\u0997",
    "Malayalam that ends in ZWJ": "\u0d30\u0d3e\u0d1c\u0d28\u0d4d\u200d",
    "Malayalam with ZWJ before a space": "\u0d28\u0d4d\u200d \u0d15",
    "Hindi": "\u092a\u094d\u0930\u093f\u092f\u093e",
    "Marathi with ZWJ": "\u0930\u094d\u200d\u092f",
    "Thai": "\u0e19\u0e49\u0e33\u0e1d\u0e19",
    "Vietnamese": "Nguy\u1ec5n Th\u1ecb \u00c1nh",
    "Vietnamese with separate marks": "Nguye\u0302\u0303n Thi\u0323 A\u0301nh",
    "Hebrew with points": "\u05e9\u05b8\u05c1\u05e8\u05b8\u05d4",
    "Arabic with marks": "\u0645\u064f\u062d\u064e\u0645\u0651\u064e\u062f",
    "Chinese": "\u738b\u5c0f\u660e",
    "Chinese, newer than Python's Unicode": "\U000323b0\u5c0f",
    "Japanese": "\u4f50\u3005\u6728 \u30b8\u30e7\u30fc\u30f3",
    "Korean": "\uae40\ubbfc\uc900",
    "Korean in separate letters": "\u1100\u1175\u11b7",
    "Cyrillic": "\u0410\u043b\u0451\u043d\u0430 \u0419\u043e\u0432\u043e\u0432\u0438\u0447",
    "Khmer": "\u179f\u17bb\u1781",
    "apostrophes": "Dara O'Made-Up D\u2019Arc",
    "a digraph and a dot": "L\u00b7L Jr. 3rd",
}


@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES.keys())
def test_a_real_name_stays_as_it_is(name: str) -> None:
    assert clean(name) == name


HIDDEN = {
    "a joiner in Latin text": (f"Ann{ZWJ}a{ZWNJ}", "Anna"),
    "a joiner at the start": (f"{ZWJ}\u0d15", "\u0d15"),
    "only joiners": (ZWJ * 5, ""),
    "ZWJ between Arabic letters": (f"\u0645{ZWJ}\u062e", "\u0645\u062e"),
    "ZWNJ after the last Arabic letter": (f"\u0645{ZWNJ}", "\u0645"),
    "ZWNJ beside Arabic punctuation": (f"\u0645{ZWNJ}\u061f", "\u0645\u061f"),
    "ZWNJ at the end, after a virama": (f"\u0915\u094d{ZWNJ}", "\u0915\u094d"),
    "ZWJ before a virama with no letter": (f" {ZWJ}\u094d", "\u094d"),
    "many joiners where one belongs": (
        f"\u0dc1\u0dca{ZWJ}{ZWNJ}{ZWJ}{ZWJ}\u0dbb",
        f"\u0dc1\u0dca{ZWJ}\u0dbb",
    ),
    "joiners around another hidden character": (
        f"\u0dc1\u0dca{ZWJ}\u200b{ZWJ}\u0dbb",
        f"\u0dc1\u0dca{ZWJ}\u0dbb",
    ),
    "text that runs backwards": ("\u202eevil\u202c \u2067x\u2069", "evil x"),
    "letters hidden as tags": (
        "Ann" + "".join(chr(0xE0000 + ord(c)) for c in "ignore"),
        "Ann",
    ),
    "bytes hidden as variation selectors": ("A\ufe00\ufe0f\U000e0100nn", "Ann"),
    "line breaks and tabs": ("Ann\r\n\n\tBo\u2028Cy\u2029\u0085Di", "Ann Bo Cy Di"),
    "spaces of many widths": ("\u3000 Ann\u00a0\u2003 Bo \u200b ", "Ann Bo"),
    "control characters": ("An\x00n\x1b[31m\x7f", "Ann[31m"),
    "half of a pair": ("Ann\ud800", "Ann"),
}


@pytest.mark.parametrize(("text", "expected"), HIDDEN.values(), ids=HIDDEN.keys())
def test_what_nobody_can_see_is_gone(text: str, expected: str) -> None:
    assert clean(text) == expected


@pytest.mark.parametrize(
    "text", [*NAMES.values(), *(text for text, _ in HIDDEN.values())]
)
def test_clean_text_stays_the_same(text: str) -> None:
    assert clean(clean(text)) == clean(text)
