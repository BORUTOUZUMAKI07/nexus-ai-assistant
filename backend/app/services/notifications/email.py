"""
Email delivery over the Gmail API (HTTPS), fail-open.

Render Free blocks outbound SMTP ports 25/465/587, so mail goes through Gmail's
documented HTTPS API instead:

  1. exchange a refresh token for a short-lived access token;
  2. POST a base64url RFC 2822 message to ``users.messages.send``.

The existing Google *login* OAuth consent is identity-only and is never used as
a mail access token. Only its client ID/secret are reused to refresh a separate
one-time grant scoped to ``gmail.send``.

When the Gmail sender is not configured the email is logged and the caller
receives a ``dev`` channel result (no credential is handed back unless the caller
separately asks for the dev link). Never raises: a configured provider that
fails returns a distinct ``failed`` channel (never ``dev``), so a degraded
production send cannot be confused with a local-development send. Provider error
text, recipient addresses, subjects and credentials stay out of the result.
"""

from __future__ import annotations

import base64
import html
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

import httpx
import structlog
from backend.app.core.config import settings
from backend.app.services.observability.fallbacks import count_fallback

logger = structlog.get_logger(__name__)

_USER_AGENT = "nexus-backend/1.0"
_TIMEOUT_SECONDS = 15.0
_REQUIRED_GMAIL_SETTINGS = (
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "GMAIL_REFRESH_TOKEN",
)


def _has_value(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _sender_email() -> str:
    value = getattr(settings, "GMAIL_FROM", None) or getattr(settings, "EMAIL_FROM", None)
    return value.strip() if isinstance(value, str) else ""


def gmail_configured() -> bool:
    """True only when the reused OAuth client, send grant and sender are set."""
    return bool(_sender_email()) and all(
        _has_value(getattr(settings, name, None)) for name in _REQUIRED_GMAIL_SETTINGS
    )


def escape_html(value: object) -> str:
    """Escape a user-supplied value for safe interpolation into an HTML body.

    Centralised on purpose: ``send()`` accepts an already-rendered ``body_html``
    from several callers, so a new caller that interpolates a raw username (or
    display name) would reintroduce stored HTML injection. Callers pass
    user-supplied values through here before building the string.
    """
    return html.escape("" if value is None else str(value), quote=True)


class EmailService:
    async def send(
        self,
        to: str,
        subject: str,
        body_html: str,
        body_text: str | None = None,
    ) -> dict[str, Any]:
        """Deliver an email over Gmail API, or the dev sink when unconfigured."""
        if not gmail_configured():
            # Dev sink: no provider configured.
            logger.info(
                "email_dev_sink",
                channel="dev",
                note="Gmail API credentials (OAuth client + GMAIL_REFRESH_TOKEN) not configured.",
            )
            count_fallback("email_dev_sink")
            return {
                "sent": False,
                "channel": "dev",
                "message": "Email delivery not configured; message logged instead.",
            }
        return await self._send_gmail(to, subject, body_html, body_text)

    def _raw_message(
        self, to: str, subject: str, body_html: str, body_text: str | None
    ) -> str:
        message = EmailMessage()
        sender = _sender_email()
        sender_name = (getattr(settings, "EMAIL_FROM_NAME", "") or "").strip()
        message["From"] = formataddr((sender_name, sender)) if sender_name else sender
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body_text or "This email contains HTML content.")
        message.add_alternative(body_html, subtype="html")
        return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")

    @staticmethod
    def _failed() -> dict[str, Any]:
        return {
            "sent": False,
            "channel": "failed",
            "message": "Email delivery failed.",
        }

    async def _send_gmail(
        self, to: str, subject: str, body_html: str, body_text: str | None
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                token_response = await client.post(
                    settings.GMAIL_TOKEN_URL,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": (settings.GOOGLE_OAUTH_CLIENT_ID or "").strip(),
                        "client_secret": (settings.GOOGLE_OAUTH_CLIENT_SECRET or "").strip(),
                        "refresh_token": (settings.GMAIL_REFRESH_TOKEN or "").strip(),
                    },
                )
                if not token_response.is_success:
                    logger.warning(
                        "email_gmail_token_failed",
                        status_code=token_response.status_code,
                    )
                    count_fallback("email_gmail")
                    return self._failed()

                try:
                    payload: Any = token_response.json()
                except Exception:
                    payload = None
                access_token = (
                    payload.get("access_token") if isinstance(payload, dict) else None
                )
                token = access_token.strip() if isinstance(access_token, str) else ""
                if not token:
                    logger.warning("email_gmail_token_invalid")
                    count_fallback("email_gmail")
                    return self._failed()

                raw = self._raw_message(to, subject, body_html, body_text)
                send_response = await client.post(
                    settings.GMAIL_API_URL,
                    json={"raw": raw},
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "User-Agent": _USER_AGENT,
                    },
                )
                if not send_response.is_success:
                    logger.warning(
                        "email_gmail_send_failed",
                        status_code=send_response.status_code,
                    )
                    count_fallback("email_gmail")
                    return self._failed()
        except Exception as exc:
            # Never log the request, its headers, recipient, subject or error
            # text: they may carry credentials or personal data.
            logger.warning("email_gmail_error", error=type(exc).__name__)
            count_fallback("email_gmail")
            return self._failed()

        logger.info("email_sent", channel="gmail")
        return {"sent": True, "channel": "gmail"}


email_service = EmailService()


def build_email_link(route: str, token: str) -> str:
    """Builds an absolute magic-link URL for the (then-typical) frontend route.

    ``APP_PUBLIC_URL`` is operator-supplied and commonly pasted with a trailing
    slash. Concatenating it verbatim produced ``https://host//reset-password``
    in real delivered mail; some proxies normalise that, some do not. Strip the
    trailing slashes here so the link is canonical regardless of the env value.
    """
    origin = (settings.APP_PUBLIC_URL or "http://localhost:3000").rstrip("/")
    return f"{origin}{route}{token}"
