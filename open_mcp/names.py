"""Text that other people typed, such as names, without what nobody can see.

An assistant reads characters that no screen shows. So a name could carry hidden
text to it, or look like another name. What a person can see stays, but a few
characters lose the sign that picks their form: some variants of Japanese
characters and Mongolian letters, rare joined letters, and joined emoji. Those
signs can carry hidden text, so they go. So do letters newer than Python's own
Unicode, except ideographs, because nothing here can tell if they can be seen.
"""

import re
import unicodedata

_ZWNJ, _ZWJ = "\u200c", "\u200d"
_JOINERS = re.compile(f"[{_ZWNJ}{_ZWJ}]+")
# Canonical_Combining_Class of the signs that take a letter's vowel away.
_VIRAMA = 9

# Python knows no property for these. Their categories are those of letters,
# marks, and symbols, but a font shows nothing for them.
_UNSEEN = re.compile(
    "["
    "\u034f"  # combining grapheme joiner
    "\u115f\u1160\u3164\uffa0"  # Hangul fillers
    "\u17b4\u17b5"  # Khmer inherent vowels
    "\u180b-\u180d\u180f"  # Mongolian variation selectors
    "\ufe00-\ufe0f\U000e0100-\U000e01ef"  # variation selectors
    "\u2800\U0001d159"  # blank braille, and a musical note with no head
    "\U00013441\U00013442\U00016fe4"  # blanks of hieroglyphs and Khitan
    "]"
)


def clean(text: str) -> str:
    """Take out invisible and text-direction characters, and extra spaces.

    Never normalize here: that changes how some names are written.
    """
    seen = "".join(
        " " if character.isspace() else character
        for character in _UNSEEN.sub("", text)
        if character.isspace()
        or character in _ZWNJ + _ZWJ
        or unicodedata.category(character)[0] != "C"
        or _is_ideograph(character)
    )
    return " ".join(_JOINERS.sub(_needed_joiner, seen).split())


def _needed_joiner(found: re.Match[str]) -> str:
    """The first joiner of a run, if the letters around it need one, else nothing.

    Indic scripts use both beside a virama, and Persian and its neighbours use
    ZWNJ between two letters that would else join.
    """
    joiner = found[0][0]
    before, after = found.string[: found.start()], found.string[found.end() :]
    if _is_virama(before[-1:]):
        # Malayalam also writes ZWJ at the end of a word.
        needed = joiner == _ZWJ or _is_letter_or_mark(after[:1])
    elif _is_virama(after[:1]):
        needed = _is_letter_or_mark(before[-1:])
    else:
        letter = next((c for c in reversed(before) if not _is_mark(c)), "")
        needed = joiner == _ZWNJ and _joins(letter) and _joins(after[:1])
    return joiner if needed else ""


def _is_ideograph(character: str) -> bool:
    """Is it in the two planes that Unicode keeps for ideographs?

    It adds some nearly every year, which Python does not know at first. The last
    two of each plane are never characters.
    """
    return ord(character) >> 16 in (2, 3) and ord(character) & 0xFFFF < 0xFFFE


def _is_virama(character: str) -> bool:
    return character != "" and unicodedata.combining(character) == _VIRAMA


def _is_mark(character: str) -> bool:
    return unicodedata.category(character)[0] == "M"


def _is_letter_or_mark(character: str) -> bool:
    return character != "" and unicodedata.category(character)[0] in "LM"


def _joins(character: str) -> bool:
    """Is it a letter of the Arabic script, or of one like it?"""
    return (
        character != ""
        and unicodedata.category(character)[0] == "L"
        and unicodedata.bidirectional(character) == "AL"
    )
