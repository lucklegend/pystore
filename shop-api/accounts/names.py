"""A customer's full name: cleaning what they typed, and storing it on auth_user's first_name and last_name.

The name is kept in Django's own columns so Wagtail and /admin/ show it, and get_full_name() reads it back.
"""
import unicodedata
from itertools import groupby

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError

# Matches the storefront's recipient_name cap, so a pre-filled recipient always fits.
FULL_NAME_MAX_LENGTH = 100

BLANK_MESSAGE = "Enter your name."
TOO_LONG_MESSAGE = f"Keep your name to {FULL_NAME_MAX_LENGTH} characters or fewer."
HIDDEN_CHARACTER_MESSAGE = "Your name has a hidden character we can't accept. Try typing it instead of pasting it."

# The only control characters treated as whitespace. Python's str.isspace() also counts the
# separators U+001C-U+001F and U+0085, which are rejected instead.
WHITESPACE_CONTROLS = frozenset("\t\n\v\f\r")

# Bidi embeddings, overrides and isolates (U+202A-U+202E, U+2066-U+2069). They reorder the text around
# them, so a name shown to staff in the CMS or on an order could read as something else. ZWJ and ZWNJ
# are not here: some scripts need them.
BIDI_CONTROLS = frozenset(map(chr, [*range(0x202A, 0x202F), *range(0x2066, 0x206A)]))


def is_whitespace(char: str) -> bool:
    return char in WHITESPACE_CONTROLS or unicodedata.category(char) in {"Zs", "Zl", "Zp"}


def is_visible(char: str) -> bool:
    """A character a reader can see: not whitespace, not a control or lone surrogate, not a format character.

    Format characters (category Cf: zero-width space, joiners, word joiner, BOM, bidi marks) draw nothing on
    their own. Controls and surrogates are rejected as hidden anyway, so a name of only those is blank.
    """
    return not is_whitespace(char) and unicodedata.category(char) not in {"Cc", "Cf", "Cs"}


def is_hidden(char: str) -> bool:
    """Control characters, lone surrogates (which the database can't encode) and bidi controls."""
    return unicodedata.category(char) in {"Cc", "Cs"} or char in BIDI_CONTROLS


def collapse_whitespace(value: str) -> str:
    """Trim `value` and turn every run of whitespace inside it into one space."""
    return " ".join("".join(run) for space, run in groupby(value, key=is_whitespace) if not space)


def clean_full_name(value: str) -> str:
    """Return `value` tidied, or raise ValidationError if it is blank, too long or holds a hidden character."""
    cleaned = collapse_whitespace(value)
    if not any(is_visible(char) for char in cleaned):
        raise ValidationError(BLANK_MESSAGE, code="blank")
    if len(cleaned) > FULL_NAME_MAX_LENGTH:
        raise ValidationError(TOO_LONG_MESSAGE, code="max_length")
    if any(is_hidden(char) for char in cleaned):
        raise ValidationError(HIDDEN_CHARACTER_MESSAGE, code="hidden_character")
    return cleaned


def split_full_name(full_name: str) -> tuple[str, str]:
    """Split a cleaned name at its first space, so get_full_name() joins it back to the same string."""
    first_name, _, last_name = full_name.partition(" ")
    return first_name, last_name


def set_full_name(user: AbstractUser, full_name: str) -> None:
    """Clean `full_name` and save it on `user`, writing only the two name columns.

    A name equal to the current one is not written, so a split made in Wagtail ("Mary Jane" / "Smith")
    survives a save that changed nothing.
    """
    cleaned = clean_full_name(full_name)
    if cleaned == collapse_whitespace(user.get_full_name()):
        return
    user.first_name, user.last_name = split_full_name(cleaned)
    user.save(update_fields=["first_name", "last_name"])
