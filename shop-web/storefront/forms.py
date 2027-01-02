from __future__ import annotations

import unicodedata
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator

from .api import ApiError

# A mirror of the API's per-user cap, used only to hide the add entry points early.
# shop-api enforces the limit, and its 400 stays the backstop.
MAX_ADDRESSES = 20

# A mirror of the API's limit on a full name, so the form can say so before a request.
# shop-api enforces it, and its 400 stays the backstop.
FULL_NAME_MAX_LENGTH = 100
FULL_NAME_BLANK_MESSAGE = "Enter your name."

# A mirror of shop-api's accounts.names.BLANK_CHARACTERS. Keep the two in step; shop-api's 400 stays the backstop.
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


def apply_api_errors(form: forms.Form, error: ApiError) -> None:
    """Show a 400 from the API on the form fields whose names match the API's."""
    for field, messages in error.field_errors().items():
        target = field if field in form.fields else None
        for message in messages:
            form.add_error(target, message)
    for message in error.general_errors():
        form.add_error(None, message)


class LoginForm(forms.Form):
    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs={"autocomplete": "username"}))
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))


def is_visible(char: str) -> bool:
    return not char.isspace() and char not in BLANK_CHARACTERS and unicodedata.category(char) not in {"Cc", "Cf", "Cs"}


def validate_name_is_visible(value: str) -> None:
    """Reject a name with nothing a reader can see, such as one made only of zero-width characters.

    Mirrors the API's rule: whitespace, controls, lone surrogates and Unicode format characters
    (categories Cc, Cs, Cf) are not visible. Neither are the default-ignorable characters (Hangul
    fillers, the grapheme joiner, variation selectors) or the BLANK_SYMBOLS (the braille blank, the
    hieroglyph blanks, the Khitan filler), which draw nothing.
    """
    if not any(is_visible(char) for char in value):
        raise ValidationError(FULL_NAME_BLANK_MESSAGE, code="required")


def full_name_field() -> forms.CharField:
    return forms.CharField(
        label="Full name",
        max_length=FULL_NAME_MAX_LENGTH,
        validators=[validate_name_is_visible],
        error_messages={
            "required": FULL_NAME_BLANK_MESSAGE,
            "max_length": f"Keep your name to {FULL_NAME_MAX_LENGTH} characters or fewer.",
            "null_characters_not_allowed": (
                "Your name has a hidden character we can't accept. Try typing it instead of pasting it."
            ),
        },
        widget=forms.TextInput(attrs={"autocomplete": "name", "dir": "auto"}),
    )


class RegisterForm(forms.Form):
    full_name = full_name_field()
    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs={"autocomplete": "username"}))
    email = forms.EmailField(widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    password_confirm = forms.CharField(
        label="Confirm password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"})
    )

    def clean(self) -> dict:
        data = super().clean()
        if data.get("password") and data.get("password") != data.get("password_confirm"):
            self.add_error("password_confirm", "Passwords don't match.")
        return data


class AccountForm(forms.Form):
    full_name = full_name_field()


class ProductForm(forms.Form):
    name = forms.CharField(max_length=200)
    category = forms.TypedChoiceField(coerce=int, required=False, empty_value=None)
    description = forms.CharField(widget=forms.Textarea(attrs={"rows": 4}), required=False)
    price = forms.DecimalField(label="Price (PHP)", max_digits=10, decimal_places=2, min_value=Decimal("0.00"))
    price_sgd = forms.DecimalField(
        label="Price (SGD, optional)",
        required=False,
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.00"),
        help_text="Leave blank if this product isn't sold in Singapore.",
    )
    stock = forms.IntegerField(min_value=0)
    image_url = forms.URLField(required=False, label="Image URL")
    is_active = forms.BooleanField(required=False, initial=True, label="Visible to customers")

    def __init__(self, *args, categories: list[dict], **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [("", "— No category —")] + [
            (category["id"], category["name"]) for category in categories
        ]

    def to_payload(self) -> dict:
        data = self.cleaned_data
        return {
            "name": data["name"],
            "category": data["category"],
            "description": data["description"],
            "price": str(data["price"]),
            # Sent even when blank: shop-api keeps the saved price if the key is left out.
            "price_sgd": None if data["price_sgd"] is None else str(data["price_sgd"]),
            "stock": data["stock"],
            "image_url": data["image_url"],
            "is_active": data["is_active"],
        }


PHONE_VALIDATOR = RegexValidator(
    r"^\+?[0-9][0-9 ()\-]{5,19}$", message="Enter a valid phone number, for example +63 912 345 6789."
)


class AddressForm(forms.Form):
    label = forms.ChoiceField(
        choices=[("home", "Home"), ("office", "Office"), ("other", "Other")],
        widget=forms.RadioSelect,
        initial="home",
    )
    custom_label = forms.CharField(
        max_length=50,
        required=False,
        label="Name for this address",
        error_messages={"max_length": "Keep the name to 50 characters or fewer."},
        widget=forms.TextInput(attrs={"autocomplete": "off", "aria-describedby": "custom-label-hint"}),
    )
    recipient_name = forms.CharField(max_length=100, widget=forms.TextInput(attrs={"autocomplete": "name"}))
    phone = forms.CharField(
        max_length=20,
        validators=[PHONE_VALIDATOR],
        widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel", "inputmode": "tel"}),
    )
    line1 = forms.CharField(
        max_length=200, label="Address", widget=forms.TextInput(attrs={"autocomplete": "address-line1"})
    )
    line2 = forms.CharField(
        max_length=200,
        required=False,
        label="Address line 2 (optional)",
        widget=forms.TextInput(attrs={"autocomplete": "address-line2"}),
    )
    city = forms.CharField(max_length=100, widget=forms.TextInput(attrs={"autocomplete": "address-level2"}))
    region = forms.CharField(
        max_length=100,
        required=False,
        label="Region (optional)",
        widget=forms.TextInput(attrs={"autocomplete": "address-level1"}),
    )
    postcode = forms.CharField(
        max_length=20,
        required=False,
        label="Postcode (optional)",
        widget=forms.TextInput(attrs={"autocomplete": "postal-code"}),
    )
    country = forms.ChoiceField(
        error_messages={"required": "Choose a country.", "invalid_choice": "Choose a country from the list."},
        widget=forms.Select(attrs={"autocomplete": "country"}),
    )
    is_default = forms.BooleanField(required=False, label="Use as my default address")

    def __init__(self, *args, countries: list[tuple[str, str]], **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["country"].choices = [("", "Choose a country")] + countries

    def clean(self) -> dict:
        data = super().clean()
        if data.get("label") != "other" and "custom_label" in data:
            data["custom_label"] = ""
        return data

    def to_payload(self) -> dict:
        data = self.cleaned_data
        return {
            "label": data["label"],
            "custom_label": data["custom_label"],
            "is_default": data["is_default"],
            "recipient_name": data["recipient_name"],
            "phone": data["phone"],
            "line1": data["line1"],
            "line2": data["line2"],
            "city": data["city"],
            "region": data["region"],
            "postcode": data["postcode"],
            "country": data["country"],
        }


def address_initial(address: dict) -> dict:
    """Form values for editing a saved address."""
    return {name: address[name] for name in AddressForm.base_fields}


def new_address_initial(addresses: list[dict], full_name: str) -> dict:
    """Form values for a new address, given the user's saved ones in the API's order.

    The API lists the default first and the rest newest-updated first, so the first
    address is the default when there is one and the newest otherwise.
    """
    reference = next((address for address in addresses if address["is_default"]), None)
    if reference is None and addresses:
        reference = addresses[0]
    return {
        "recipient_name": reference["recipient_name"] if reference else full_name,
        "country": reference["country"] if reference else "",
        "is_default": not addresses,
    }


class AddToCartForm(forms.Form):
    quantity = forms.IntegerField(min_value=1, max_value=99, initial=1)
