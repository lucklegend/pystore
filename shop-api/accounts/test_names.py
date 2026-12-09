import hashlib
import sys

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from accounts.names import (
    BLANK_CHARACTERS,
    BLANK_MESSAGE,
    FULL_NAME_MAX_LENGTH,
    HIDDEN_CHARACTER_MESSAGE,
    TOO_LONG_MESSAGE,
    clean_full_name,
    set_full_name,
    split_full_name,
)
from store.tests.factories import make_user

User = get_user_model()

BIDI_CONTROLS = [*"‪‫‬‭‮", *"⁦⁧⁨⁩"]
# Every C0 and C1 control except the five collapsed as whitespace.
REJECTED_CONTROLS = [chr(code) for code in [*range(0x20), 0x7F, *range(0x80, 0xA0)] if chr(code) not in "\t\n\v\f\r"]
# The ticket's six, then one from each other range the old rule (whitespace, Cc, Cf, Cs) let through as visible:
# Khmer inherent vowel, Mongolian free variation selector, variation selector-16 and -17, and reserved
# default-ignorables (U+2065, U+FFF0, U+E01F0), then the hieroglyph blanks and the Khitan filler.
BLANK_LOOKING_LETTERS = [
    "\u3164", "\u115f", "\u1160", "\uffa0", "\u2800", "\u034f",
    "\u17b4", "\u180b", "\u180f", "\ufe0f", "\U000e0100", "\u2065", "\ufff0", "\U000e01f0",
    "\U00013441", "\U00013442", "\U00016fe4",
]

# The same digest is pinned in shop-web's storefront/tests/test_forms.py. Change both together.
BLANK_CHARACTERS_DIGEST = "27563911a40878f67e45260e50ae15b569f3b471513e842e2585bfebffdabc33"

NAMES = [
    "Cher",
    "Ana Reyes",
    "Mary Jane Smith",
    "  Ana \t Maria\nReyes ",
    "José Rizal",
    "李小龍",
    "Nguyễn Văn A",
    "O'Brien-Smith",
    "محمد بن سلمان",
    "Ana Reyes",
    "Ana　 Reyes",
    "क्‍ष",
    "a" * FULL_NAME_MAX_LENGTH,
]


class CleanFullNameTests(SimpleTestCase):
    def assert_rejected(self, value: str, message: str):
        with self.assertRaises(ValidationError) as caught:
            clean_full_name(value)
        self.assertEqual(caught.exception.messages, [message])

    def test_trims_and_collapses_whitespace(self):
        self.assertEqual(clean_full_name("  Ana \t Maria\nReyes "), "Ana Maria Reyes")
        self.assertEqual(clean_full_name("Ana\r\n\v\fReyes"), "Ana Reyes")

    def test_unicode_spaces_become_plain_spaces(self):
        self.assertEqual(clean_full_name("Ana  Maria　Reyes "), "Ana Maria Reyes")

    def test_rejects_blank_and_whitespace_only(self):
        for value in ["", " ", "   ", "\t\n", " 　"]:
            with self.subTest(value=value):
                self.assert_rejected(value, BLANK_MESSAGE)

    def test_names_with_nothing_visible_get_the_blank_message(self):
        # CR-1: controls (Cc), lone surrogates (Cs) and format characters (Cf) draw nothing, so a name made
        # only of them, with or without spaces around them, is blank rather than "hidden character".
        surrogate = chr(0xD800)
        cases = ["\x1c", "\x00", "\x7f", "\x85", surrogate, "​", "‍", "⁠", "﻿",
                 " ​ ", "​‍﻿", f"\x1c ​ {surrogate}"]
        for value in cases:
            with self.subTest(code=[f"U+{ord(char):04X}" for char in value]):
                self.assert_rejected(value, BLANK_MESSAGE)

    def test_a_visible_letter_next_to_hidden_characters_is_not_blank(self):
        self.assert_rejected("a\x00", HIDDEN_CHARACTER_MESSAGE)
        self.assertEqual(clean_full_name("​Ana​"), "​Ana​")

    def test_the_blank_set_is_unicode_default_ignorables_plus_blank_symbols(self):
        self.assertEqual(len(BLANK_CHARACTERS), 4178)
        self.assertIn("\u2800", BLANK_CHARACTERS)

    def test_blank_looking_letters_alone_get_the_blank_message(self):
        cases = [*BLANK_LOOKING_LETTERS, "\u115f\u1160", " \u3164 ", "\u3164 \u2800"]
        for value in cases:
            with self.subTest(code=[f"U+{ord(char):04X}" for char in value]):
                self.assert_rejected(value, BLANK_MESSAGE)

    def test_every_blank_character_alone_is_blank(self):
        for char in sorted(BLANK_CHARACTERS):
            with self.assertRaises(ValidationError, msg=f"U+{ord(char):04X}") as caught:
                clean_full_name(char)
            self.assertEqual(caught.exception.messages, [BLANK_MESSAGE], f"U+{ord(char):04X}")

    def test_blank_looking_letters_inside_a_visible_name_are_accepted(self):
        for char in BLANK_LOOKING_LETTERS:
            with self.subTest(code=f"U+{ord(char):04X}"):
                self.assertEqual(clean_full_name(f"Ana{char}Reyes"), f"Ana{char}Reyes")
        # U+3164 is not whitespace, so it stays put and the space after it is kept.
        self.assertEqual(clean_full_name("Ana\u3164 Reyes"), "Ana\u3164 Reyes")
        self.assertEqual(clean_full_name("\u2764\ufe0f Ana"), "\u2764\ufe0f Ana")

    def test_the_blank_set_has_the_same_members_as_the_storefront_copy(self):
        # shop-web cannot import this module, so each app pins a digest of its sorted code points. A mistyped or
        # missing range in either copy breaks its own test, and the count alone would miss a swapped range.
        members = ",".join(str(ord(char)) for char in sorted(BLANK_CHARACTERS))

        self.assertEqual(hashlib.sha256(members.encode()).hexdigest(), BLANK_CHARACTERS_DIGEST)

    def test_a_blank_letter_with_a_hidden_character_gets_the_blank_message(self):
        # Nothing visible is checked before hidden characters, so these stay "blank", not "hidden character".
        for value in ["\u3164\x00", "\u3164\u202e", "\u2800\U00013441\ud800", "\u034f \u2067"]:
            with self.subTest(code=[f"U+{ord(char):04X}" for char in value]):
                self.assert_rejected(value, BLANK_MESSAGE)

    def test_a_visible_letter_with_a_blank_letter_and_a_hidden_character_gets_the_hidden_message(self):
        self.assert_rejected("Ana\u3164\x00", HIDDEN_CHARACTER_MESSAGE)

    def test_length_cap_counts_the_cleaned_name(self):
        self.assertEqual(clean_full_name("a" * FULL_NAME_MAX_LENGTH), "a" * FULL_NAME_MAX_LENGTH)
        self.assertEqual(clean_full_name(f"  {'a' * 50}   {'b' * 49}  "), f"{'a' * 50} {'b' * 49}")
        self.assert_rejected("a" * (FULL_NAME_MAX_LENGTH + 1), TOO_LONG_MESSAGE)

    def test_rejects_control_characters(self):
        for char in REJECTED_CONTROLS:
            with self.subTest(code=f"U+{ord(char):04X}"):
                self.assert_rejected(f"Ana{char}Reyes", HIDDEN_CHARACTER_MESSAGE)

    def test_rejects_separators_python_counts_as_whitespace(self):
        # str.isspace() is true for these, so they must not be collapsed into a space and let through.
        for char in "\x1c\x1d\x1e\x1f\x85":
            with self.subTest(code=f"U+{ord(char):04X}"):
                self.assertTrue(char.isspace())
                self.assert_rejected(f"Ana{char}Reyes", HIDDEN_CHARACTER_MESSAGE)

    def test_rejects_bidi_overrides_and_isolates(self):
        for char in BIDI_CONTROLS:
            with self.subTest(code=f"U+{ord(char):04X}"):
                self.assert_rejected(f"Ana{char}Reyes", HIDDEN_CHARACTER_MESSAGE)
                self.assert_rejected(char, BLANK_MESSAGE)

    def test_rejects_lone_surrogates(self):
        # A JSON body can carry "\ud800", which the database can't store as UTF-8.
        self.assert_rejected("Ana\ud800Reyes", HIDDEN_CHARACTER_MESSAGE)

    def test_accepts_zero_width_joiners(self):
        for char in "‌‍":
            with self.subTest(code=f"U+{ord(char):04X}"):
                self.assertEqual(clean_full_name(f"Ana{char}Reyes"), f"Ana{char}Reyes")

    def test_accepts_names_in_any_script(self):
        for name in ["José Rizal", "李小龍", "Nguyễn Văn A", "O'Brien-Smith", "محمد بن سلمان", "Анна Рейес"]:
            with self.subTest(name=name):
                self.assertEqual(clean_full_name(name), name)

    def test_every_whitespace_character_is_collapsed_or_rejected(self):
        # get_full_name() strips str.isspace() characters, so any that survived cleaning at an edge
        # of first_name or last_name would break the round trip.
        for char in map(chr, range(sys.maxunicode + 1)):
            if not char.isspace():
                continue
            with self.subTest(code=f"U+{ord(char):04X}"):
                try:
                    cleaned = clean_full_name(f"Ana{char}Reyes")
                except ValidationError:
                    continue
                self.assertEqual(cleaned, "Ana Reyes")


class SplitFullNameTests(SimpleTestCase):
    def test_splits_at_the_first_space(self):
        self.assertEqual(split_full_name("Mary Jane Smith"), ("Mary", "Jane Smith"))
        self.assertEqual(split_full_name("Ana Reyes"), ("Ana", "Reyes"))

    def test_single_word_has_no_last_name(self):
        self.assertEqual(split_full_name("Cher"), ("Cher", ""))

    def test_round_trips_through_get_full_name(self):
        for name in NAMES:
            with self.subTest(name=name):
                cleaned = clean_full_name(name)
                first_name, last_name = split_full_name(cleaned)
                self.assertEqual(User(first_name=first_name, last_name=last_name).get_full_name(), cleaned)


class SetFullNameTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def stored(self) -> tuple[str, str]:
        self.user.refresh_from_db()
        return self.user.first_name, self.user.last_name

    def test_stores_the_cleaned_name_split(self):
        set_full_name(self.user, "  Mary   Jane Smith ")

        self.assertEqual(self.stored(), ("Mary", "Jane Smith"))
        self.assertEqual(self.user.get_full_name(), "Mary Jane Smith")

    def test_replaces_an_existing_name(self):
        set_full_name(self.user, "Ana Reyes")
        set_full_name(self.user, "Cher")

        self.assertEqual(self.stored(), ("Cher", ""))

    def test_unchanged_name_keeps_an_existing_split(self):
        User.objects.filter(pk=self.user.pk).update(first_name="Mary Jane", last_name="Smith")
        self.user.refresh_from_db()

        with self.assertNumQueries(0):
            set_full_name(self.user, " Mary  Jane\tSmith ")

        self.assertEqual(self.stored(), ("Mary Jane", "Smith"))

    def test_rejects_an_invalid_name_without_writing(self):
        set_full_name(self.user, "Ana Reyes")

        for value in ["   ", "a" * (FULL_NAME_MAX_LENGTH + 1), "Ana‮Reyes"]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                set_full_name(self.user, value)
            self.assertEqual(self.stored(), ("Ana", "Reyes"))

    def test_overwrites_a_stored_name_holding_a_hidden_character(self):
        User.objects.filter(pk=self.user.pk).update(first_name="Ana‮", last_name="Reyes")
        self.user.refresh_from_db()

        set_full_name(self.user, "Ana Reyes")

        self.assertEqual(self.stored(), ("Ana", "Reyes"))

    def test_writes_only_the_name_columns(self):
        # Unsaved changes on the instance must not ride along with the name.
        self.user.is_staff = True
        self.user.email = "attacker@example.com"

        set_full_name(self.user, "Ana Reyes")

        row = User.objects.get(pk=self.user.pk)
        self.assertFalse(row.is_staff)
        self.assertEqual(row.email, f"{self.user.username}@example.com")
        self.assertEqual((row.first_name, row.last_name), ("Ana", "Reyes"))
