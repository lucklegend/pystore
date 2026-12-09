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

# Unicode's Default_Ignorable_Code_Point property, from DerivedCoreProperties.txt (Unicode 15.0, the
# version Python 3.12's unicodedata ships; unchanged in 16.0). A renderer draws these as nothing. Most are
# category Cf, but the Hangul fillers are Lo, the grapheme joiner, Khmer inherent vowels and variation
# selectors are Mn, and some are reserved (Cn), so no category test catches them all. unicodedata does not
# expose the property, so the ranges are copied here.
DEFAULT_IGNORABLE_RANGES = (
    (0x00AD, 0x00AD),  # SOFT HYPHEN
    (0x034F, 0x034F),  # COMBINING GRAPHEME JOINER
    (0x061C, 0x061C),  # ARABIC LETTER MARK
    (0x115F, 0x1160),  # HANGUL CHOSEONG FILLER..HANGUL JUNGSEONG FILLER
    (0x17B4, 0x17B5),  # KHMER VOWEL INHERENT AQ..KHMER VOWEL INHERENT AA
    (0x180B, 0x180D),  # MONGOLIAN FREE VARIATION SELECTOR ONE..THREE
    (0x180E, 0x180E),  # MONGOLIAN VOWEL SEPARATOR
    (0x180F, 0x180F),  # MONGOLIAN FREE VARIATION SELECTOR FOUR
    (0x200B, 0x200F),  # ZERO WIDTH SPACE..RIGHT-TO-LEFT MARK
    (0x202A, 0x202E),  # LEFT-TO-RIGHT EMBEDDING..RIGHT-TO-LEFT OVERRIDE
    (0x2060, 0x2064),  # WORD JOINER..INVISIBLE PLUS
    (0x2065, 0x2065),  # reserved
    (0x2066, 0x206F),  # LEFT-TO-RIGHT ISOLATE..NOMINAL DIGIT SHAPES
    (0x3164, 0x3164),  # HANGUL FILLER
    (0xFE00, 0xFE0F),  # VARIATION SELECTOR-1..16
    (0xFEFF, 0xFEFF),  # ZERO WIDTH NO-BREAK SPACE
    (0xFFA0, 0xFFA0),  # HALFWIDTH HANGUL FILLER
    (0xFFF0, 0xFFF8),  # reserved
    (0x1BCA0, 0x1BCA3),  # SHORTHAND FORMAT LETTER OVERLAP..UP STEP
    (0x1D173, 0x1D17A),  # MUSICAL SYMBOL BEGIN BEAM..END PHRASE
    (0xE0000, 0xE0000),  # reserved
    (0xE0001, 0xE0001),  # LANGUAGE TAG
    (0xE0002, 0xE001F),  # reserved
    (0xE0020, 0xE007F),  # TAG SPACE..CANCEL TAG
    (0xE0080, 0xE00FF),  # reserved
    (0xE0100, 0xE01EF),  # VARIATION SELECTOR-17..256
    (0xE01F0, 0xE0FFF),  # reserved
)

# Characters that draw nothing but sit outside any property that says so. None is default-ignorable or
# whitespace: U+2800 BRAILLE PATTERN BLANK is a braille cell with no dots raised, U+13441 and U+13442 are
# Egyptian hieroglyph full and half blanks (Lo), and U+16FE4 KHITAN SMALL SCRIPT FILLER is Mn.
BLANK_SYMBOLS = frozenset("\u2800\U00013441\U00013442\U00016fe4")

BLANK_CHARACTERS = BLANK_SYMBOLS | frozenset(
    chr(code) for start, end in DEFAULT_IGNORABLE_RANGES for code in range(start, end + 1)
)


def is_whitespace(char: str) -> bool:
    return char in WHITESPACE_CONTROLS or unicodedata.category(char) in {"Zs", "Zl", "Zp"}


def is_visible(char: str) -> bool:
    """A character a reader can see: not whitespace, not a control or lone surrogate, not a format character.

    Format characters (category Cf: zero-width space, joiners, word joiner, BOM, bidi marks) draw nothing on
    their own. Controls and surrogates are rejected as hidden anyway, so a name of only those is blank.
    Default-ignorable characters (fillers, the grapheme joiner, variation selectors) and the BLANK_SYMBOLS (the
    braille blank, the hieroglyph blanks, the Khitan filler) draw nothing either.
    """
    return (
        not is_whitespace(char)
        and char not in BLANK_CHARACTERS
        and unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    )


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
