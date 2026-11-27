import hmac
import logging
import math
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..db import EmailVerification
from ..errors import ApiError
from ..notify import send_verification_email
from ..schemas import FREE_EMAIL_DOMAINS, CodeRequestIn, CodeRequestOut, CodeVerifyIn, CodeVerifyOut
from ..security import client_ip, hash_ip
from ..verification import hash_code, hash_token, new_challenge_id, new_code, new_token
from .enquiries import get_db

log = logging.getLogger("app.verification")
router = APIRouter(prefix="/api/email-verification", tags=["email-verification"])

_WRONG_OR_OLD = "That code is not valid or has expired. Please request a new one."


def _limit(request: Request, bucket: str, limit: int, window: int, ip_hash: str) -> None:
    wait = request.app.state.limiter.hit(f"{bucket}:{ip_hash}", limit, window)
    if wait is not None:
        raise ApiError(429, "rate_limited", "Too many attempts. Please wait a little and try again.", headers={"Retry-After": str(wait)})


def _mask(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


@router.post("/request", response_model=CodeRequestOut)
def request_code(data: CodeRequestIn, request: Request, db: Session = Depends(get_db)) -> CodeRequestOut:
    """E-mail a 6-digit code to the address. At most one a minute, five an hour per address."""
    settings = request.app.state.settings
    ip_hash = hash_ip(client_ip(request, settings), settings)
    _limit(request, "otp-request", settings.otp_requests_per_ip, settings.otp_ip_window_seconds, ip_hash)

    email = data.email
    if settings.require_business_email and email.split("@")[-1] in FREE_EMAIL_DOMAINS:
        raise ApiError(422, "validation_error", "Please use your business email address.", fields={"email": "Please use your business email address"})

    now = datetime.now(timezone.utc)
    db.execute(delete(EmailVerification).where(EmailVerification.created_at < now - timedelta(days=1)))  # tidy up

    last = db.scalar(select(EmailVerification).where(EmailVerification.email == email).order_by(EmailVerification.created_at.desc()).limit(1))
    if last is not None:
        remaining = settings.otp_resend_seconds - (now - last.created_at).total_seconds()
        if remaining > 0:
            wait = math.ceil(remaining)
            raise ApiError(429, "too_soon", f"Please wait {wait} seconds before asking for another code.", headers={"Retry-After": str(wait)})
    in_hour = db.scalar(select(func.count()).select_from(EmailVerification).where(EmailVerification.email == email, EmailVerification.created_at > now - timedelta(hours=1)))
    if (in_hour or 0) >= settings.otp_max_per_hour:
        raise ApiError(429, "rate_limited", "Too many codes have been requested for this address. Please try again in an hour.", headers={"Retry-After": "3600"})

    if not settings.smtp_host and settings.is_production:
        log.error("email verification needs SMTP_HOST (and NOTIFY_FROM) to be configured")
        raise ApiError(503, "verification_unavailable", "We cannot send verification codes right now. Please email us instead.")

    # A newer code replaces any older one that was never used (the old row stays, expired, so it still counts towards the hourly limit).
    db.execute(update(EmailVerification).where(EmailVerification.email == email, EmailVerification.verified_at.is_(None)).values(expires_at=now - timedelta(seconds=1)))

    code = new_code()
    challenge = EmailVerification(
        id=new_challenge_id(), email=email, code_hash="", ip_hash=ip_hash,
        created_at=now, expires_at=now + timedelta(seconds=settings.otp_ttl_seconds),
    )
    challenge.code_hash = hash_code(challenge.id, code, settings)
    db.add(challenge)
    db.commit()

    if settings.smtp_host:
        try:
            send_verification_email(email, code, settings)
            # Handed to the SMTP server (Amazon SES), which only means accepted. If a visitor says the mail never came, this
            # line tells apart "we never sent it" from "it was sent and the visitor's mail system filtered it".
            log.info("verification e-mail accepted by the SMTP server", extra={"ctx": {"to": _mask(email), "challenge": challenge.id[:8]}})
        except Exception:  # noqa: BLE001 - any SMTP failure: the visitor can try again, nothing was sent
            log.exception("could not send the verification e-mail")
            db.delete(challenge)
            db.commit()
            raise ApiError(503, "verification_unavailable", "We could not send the code. Please try again in a moment.") from None
    else:
        # Local development without an SMTP server: the code goes to the log. Never reached in production (503 above).
        log.warning("DEV ONLY - verification code for %s is %s", email, code)

    return CodeRequestOut(challenge_id=challenge.id, expires_in=settings.otp_ttl_seconds, resend_after=settings.otp_resend_seconds)


@router.post("/verify", response_model=CodeVerifyOut)
def verify_code(data: CodeVerifyIn, request: Request, db: Session = Depends(get_db)) -> CodeVerifyOut:
    """Check the code. A correct one returns a single-use token for the address; wrong ones are counted and limited."""
    settings = request.app.state.settings
    ip_hash = hash_ip(client_ip(request, settings), settings)
    _limit(request, "otp-verify", settings.otp_verifies_per_ip, settings.otp_ip_window_seconds, ip_hash)

    now = datetime.now(timezone.utc)
    ch = db.get(EmailVerification, data.challenge_id)
    if ch is None or ch.verified_at is not None or ch.expires_at <= now:
        raise ApiError(400, "code_expired", _WRONG_OR_OLD)
    if ch.attempts >= settings.otp_max_attempts:
        raise ApiError(400, "too_many_attempts", "Too many wrong codes. Please request a new one.")

    if not hmac.compare_digest(ch.code_hash, hash_code(ch.id, data.code, settings)):
        ch.attempts += 1
        db.commit()
        left = settings.otp_max_attempts - ch.attempts
        if left <= 0:
            raise ApiError(400, "too_many_attempts", "Too many wrong codes. Please request a new one.")
        raise ApiError(400, "invalid_code", f"That code is not correct. {left} {'attempt' if left == 1 else 'attempts'} left.")

    token = new_token()
    ch.verified_at = now
    ch.token_hash = hash_token(token)
    db.commit()
    return CodeVerifyOut(email=ch.email, verification_token=token, valid_for=settings.verified_token_ttl_seconds)
