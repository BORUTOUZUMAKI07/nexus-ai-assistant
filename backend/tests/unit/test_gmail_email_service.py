"""Gmail API transport tests for outbound email.

Gmail's HTTPS API is the only provider: a refresh token granted the
``gmail.send`` scope is exchanged for a short-lived access token, then the
base64url RFC 2822 message is POSTed to ``users.messages.send``. These tests pin
the wire contract and the fail-open result shape without touching Google.
"""

from __future__ import annotations

import base64
from email import policy
from email.header import decode_header, make_header
from email.parser import BytesParser
from types import SimpleNamespace

import pytest
from backend.app.services.notifications import email as email_mod


class FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    @property
    def is_success(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeAsyncClient:
    def __init__(self, token_response: FakeResponse, send_response: FakeResponse) -> None:
        self.token_response = token_response
        self.send_response = send_response
        self.calls: list[tuple[str, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def post(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        if url == email_mod.settings.GMAIL_TOKEN_URL:
            return self.token_response
        return self.send_response


def _settings(**overrides) -> SimpleNamespace:
    values = {
        "GOOGLE_OAUTH_CLIENT_ID": "google-client-id",
        "GOOGLE_OAUTH_CLIENT_SECRET": "google-client-secret",
        "GMAIL_REFRESH_TOKEN": "gmail-refresh-token",
        "GMAIL_TOKEN_URL": "https://oauth2.googleapis.com/token",
        "GMAIL_API_URL": "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
        "EMAIL_FROM": "sender@example.com",
        "EMAIL_FROM_NAME": "Nexus AI Assistant",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _install_client(monkeypatch, client: FakeAsyncClient) -> None:
    monkeypatch.setattr(email_mod.httpx, "AsyncClient", lambda *a, **k: client)


@pytest.mark.asyncio
async def test_gmail_send_exchanges_refresh_token_and_posts_a_raw_message(monkeypatch):
    monkeypatch.setattr(email_mod, "settings", _settings())
    client = FakeAsyncClient(
        FakeResponse(200, {"access_token": "short-lived-access-token"}),
        FakeResponse(200, {"id": "message-123"}),
    )
    _install_client(monkeypatch, client)

    result = await email_mod.EmailService().send(
        "recipient@example.com", "Hello", "<p>HTML body</p>", "Plain body"
    )

    assert result == {"sent": True, "channel": "gmail"}
    assert [url for url, _ in client.calls] == [
        "https://oauth2.googleapis.com/token",
        "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
    ]

    token_data = client.calls[0][1]["data"]
    assert token_data == {
        "grant_type": "refresh_token",
        "client_id": "google-client-id",
        "client_secret": "google-client-secret",
        "refresh_token": "gmail-refresh-token",
    }

    send_call = client.calls[1][1]
    assert send_call["headers"]["Authorization"] == "Bearer short-lived-access-token"
    raw = send_call["json"]["raw"]
    decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    message = BytesParser(policy=policy.default).parsebytes(decoded)
    assert str(make_header(decode_header(message["To"]))) == "recipient@example.com"
    assert str(make_header(decode_header(message["Subject"]))) == "Hello"
    assert "sender@example.com" in str(make_header(decode_header(message["From"])))
    assert "HTML body" in message.get_body(preferencelist=("html",)).get_content()
    assert "Plain body" in message.get_body(preferencelist=("plain",)).get_content()


@pytest.mark.asyncio
async def test_gmail_rejection_is_failed_not_dev_and_never_leaks_the_provider(monkeypatch):
    monkeypatch.setattr(email_mod, "settings", _settings())
    client = FakeAsyncClient(
        FakeResponse(200, {"access_token": "short-lived-access-token"}),
        FakeResponse(500, text="gmail.googleapis.com rejected refresh-token-marker"),
    )
    _install_client(monkeypatch, client)
    counted: list[str] = []
    monkeypatch.setattr(email_mod, "count_fallback", counted.append)

    result = await email_mod.EmailService().send("a@b.com", "s", "<p>x</p>")

    assert result["sent"] is False
    assert result["channel"] == "failed"
    assert result["message"] == "Email delivery failed."
    assert "gmail.googleapis.com" not in result["message"]
    assert "refresh-token-marker" not in result["message"]
    assert counted == ["email_gmail"]


@pytest.mark.asyncio
async def test_gmail_token_rejection_is_failed_without_posting_the_message(monkeypatch):
    monkeypatch.setattr(email_mod, "settings", _settings())
    client = FakeAsyncClient(
        FakeResponse(401, text="invalid_grant refresh-token-marker"),
        FakeResponse(200, {"id": "never-sent"}),
    )
    _install_client(monkeypatch, client)

    result = await email_mod.EmailService().send("a@b.com", "s", "<p>x</p>")

    assert result["sent"] is False
    assert result["channel"] == "failed"
    assert "refresh-token-marker" not in result["message"]
    assert [url for url, _ in client.calls] == ["https://oauth2.googleapis.com/token"]


@pytest.mark.asyncio
async def test_unconfigured_gmail_keeps_the_dev_sink_contract(monkeypatch):
    monkeypatch.setattr(email_mod, "settings", _settings(GMAIL_REFRESH_TOKEN=""))
    created: list[bool] = []

    def _client(*_args, **_kwargs):
        created.append(True)
        raise AssertionError("dev sink must not attempt an HTTP request")

    monkeypatch.setattr(email_mod.httpx, "AsyncClient", _client)
    counted: list[str] = []
    monkeypatch.setattr(email_mod, "count_fallback", counted.append)

    result = await email_mod.EmailService().send("a@b.com", "s", "<p>x</p>")

    assert result["sent"] is False
    assert result["channel"] == "dev"
    assert created == []
    assert counted == ["email_dev_sink"]


def test_gmail_from_alias_can_supply_the_sender(monkeypatch):
    monkeypatch.setattr(
        email_mod,
        "settings",
        _settings(GMAIL_FROM="alias@example.com", EMAIL_FROM=""),
    )

    assert email_mod.gmail_configured() is True


@pytest.mark.asyncio
async def test_gmail_requires_the_oauth_client_and_sender_to_be_configured(monkeypatch):
    monkeypatch.setattr(
        email_mod,
        "settings",
        _settings(GOOGLE_OAUTH_CLIENT_SECRET="", EMAIL_FROM=""),
    )

    result = await email_mod.EmailService().send("a@b.com", "s", "<p>x</p>")

    assert result["channel"] == "dev"


def test_build_email_link_does_not_double_the_path_separator(monkeypatch):
    """A trailing slash in APP_PUBLIC_URL must not leak into delivered mail.

    Production had ``APP_PUBLIC_URL=https://host/`` and the reset email linked to
    ``https://host//reset-password?token=...``. It happened to resolve, but the
    non-canonical path is at the mercy of proxies and mail clients.
    """
    monkeypatch.setattr(
        email_mod,
        "settings",
        SimpleNamespace(APP_PUBLIC_URL="https://nexus.example.com/"),
    )

    assert (
        email_mod.build_email_link("/reset-password?token=", "abc123")
        == "https://nexus.example.com/reset-password?token=abc123"
    )


def test_build_email_link_keeps_a_clean_origin_unchanged(monkeypatch):
    monkeypatch.setattr(
        email_mod,
        "settings",
        SimpleNamespace(APP_PUBLIC_URL="https://nexus.example.com"),
    )

    assert (
        email_mod.build_email_link("/verify-email?token=", "abc123")
        == "https://nexus.example.com/verify-email?token=abc123"
    )
