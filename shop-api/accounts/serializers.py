from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from .names import BLANK_MESSAGE, FULL_NAME_MAX_LENGTH, TOO_LONG_MESSAGE, clean_full_name, split_full_name

User = get_user_model()

# Django's own wording names the attribute ("...too similar to the first name."), and the storefront
# asks for one full name, never a first or last one.
PASSWORD_TOO_SIMILAR_MESSAGE = "Your password is too similar to your name, username or email."


def full_name_field() -> serializers.CharField:
    """The required full-name input, worded like the storefront's own field.

    DRF trims the value and runs its blank and length checks before validate_full_name, so they need
    the same messages clean_full_name raises.
    """
    return serializers.CharField(
        max_length=FULL_NAME_MAX_LENGTH,
        write_only=True,
        error_messages={"required": BLANK_MESSAGE, "blank": BLANK_MESSAGE, "max_length": TOO_LONG_MESSAGE},
    )


class UserSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(source="get_full_name", read_only=True)

    class Meta:
        model = User
        fields = ["id", "username", "email", "full_name", "is_staff"]
        read_only_fields = fields


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    full_name = full_name_field()

    class Meta:
        model = User
        fields = ["username", "email", "password", "full_name"]
        extra_kwargs = {"email": {"required": True, "allow_blank": False}}

    def validate_full_name(self, value: str) -> str:
        return clean_full_name(value)

    def validate_email(self, value: str) -> str:
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return value

    def validate(self, attrs: dict) -> dict:
        first_name, last_name = split_full_name(attrs["full_name"])
        # The name is on the candidate so the similarity validator rejects a password built from it.
        candidate = User(username=attrs["username"], email=attrs["email"], first_name=first_name, last_name=last_name)
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            messages = [
                PASSWORD_TOO_SIMILAR_MESSAGE if error.code == "password_too_similar" else message
                for error in exc.error_list
                for message in error.messages
            ]
            raise serializers.ValidationError({"password": messages}) from exc
        return attrs

    def create(self, validated_data: dict):
        first_name, last_name = split_full_name(validated_data.pop("full_name"))
        return User.objects.create_user(**validated_data, first_name=first_name, last_name=last_name)


class ProfileUpdateSerializer(serializers.Serializer):
    """What a signed-in user may change about themselves: only their name."""

    full_name = full_name_field()

    def validate_full_name(self, value: str) -> str:
        return clean_full_name(value)


# Codes and states are 43-character tokens; the cap only stops oversized input reaching the hashing.
SSO_TOKEN_MAX_LENGTH = 128


class HandoffRequestSerializer(serializers.Serializer):
    state = serializers.CharField(max_length=SSO_TOKEN_MAX_LENGTH)


class HandoffRedeemSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=SSO_TOKEN_MAX_LENGTH)
    state = serializers.CharField(max_length=SSO_TOKEN_MAX_LENGTH)
