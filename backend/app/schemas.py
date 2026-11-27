import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator

# Mirrors frontend/src/lib/validation.ts (the server is the source of truth).
FREE_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com", "msn.com",
    "aol.com", "icloud.com", "me.com", "proton.me", "protonmail.com", "gmx.com", "mail.com", "rediffmail.com", "zoho.com", "yandex.com",
}

Name = Annotated[str, StringConstraints(min_length=2, max_length=120)]
Company = Annotated[str, StringConstraints(min_length=2, max_length=160)]
Message = Annotated[str, StringConstraints(min_length=20, max_length=500)]

_PHONE = re.compile(r"\+?\(?[0-9][0-9 ().-]*")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class EnquiryIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    kind: Literal["demo"]  # the form is a demo request; "project" and "general" enquiries were removed
    name: Name
    email: EmailStr
    company: Company
    phone: str = Field(max_length=32)
    interest: Literal["anviksha", "sitevision", "digi-reco", "parichay", "custom-ai", "other"]
    message: Message
    consent: Literal[True]
    # anti-abuse signals
    website: str = Field(default="", max_length=200)  # honeypot: must stay empty
    form_elapsed_ms: int = Field(ge=0, le=7 * 24 * 3600 * 1000)
    turnstile_token: str | None = Field(default=None, max_length=4096)
    # proof that the address was verified with a one-time code (POST /api/email-verification/verify); single use
    email_token: str = Field(min_length=20, max_length=200)

    @field_validator("name", "company", "message")
    @classmethod
    def _clean(cls, v: str) -> str:
        return _CONTROL.sub("", v)

    @field_validator("name")
    @classmethod
    def _name_has_letters(cls, v: str) -> str:
        if len(re.findall(r"[^\W\d_]", v)) < 2:
            raise ValueError("Please enter your full name")
        return v

    @field_validator("company")
    @classmethod
    def _company_has_letters_or_digits(cls, v: str) -> str:
        if len(re.findall(r"[^\W_]", v)) < 2:
            raise ValueError("Please enter your company name")
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        """Digits with an optional leading +, and the usual spaces, dashes, dots and brackets: 7 to 15 digits in all."""
        v = " ".join(v.split())
        if not _PHONE.fullmatch(v) or not 7 <= len(re.sub(r"\D", "", v)) <= 15:
            raise ValueError("Please enter a valid phone number, for example +91 98765 43210")
        return v

    @field_validator("message")
    @classmethod
    def _links(cls, v: str) -> str:
        if len(re.findall(r"https?://|www\.", v, flags=re.I)) > 3:
            raise ValueError("Please remove some of the links from your message.")
        return v

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()


class CodeRequestIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: EmailStr

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()


class CodeRequestOut(BaseModel):
    challenge_id: str
    expires_in: int
    resend_after: int


class CodeVerifyIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    challenge_id: str = Field(min_length=32, max_length=32, pattern=r"^[0-9a-f]{32}$")
    code: str = Field(pattern=r"^[0-9]{6}$")


class CodeVerifyOut(BaseModel):
    email: str
    verification_token: str
    valid_for: int


class EnquiryOut(BaseModel):
    id: str
    status: Literal["received"] = "received"
    message: str


class EnquiryAdminOut(BaseModel):
    id: str
    created_at: str
    kind: str
    name: str
    email: str
    company: str
    phone: str
    interest: str
    message: str
    notified: bool
