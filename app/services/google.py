"""
External REST service #3: Google's OAuth 2.0 / OpenID Connect endpoints ("Continue with Google").

Authorization-code flow, done entirely on the server, so the page loads no
third-party script and its Content-Security-Policy stays `default-src 'self'`:

    1. browser -> https://accounts.google.com/o/oauth2/v2/auth  (the user signs in at Google)
    2. Google  -> /api/v1/auth/google/callback?code=...&state=...
    3. server  -> POST https://oauth2.googleapis.com/token       (code + client secret -> access token)
    4. server  -> GET  https://openidconnect.googleapis.com/v1/userinfo  (who is it?)

The profile is read from Google directly over TLS with the access token, so no
ID-token signature has to be checked. GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET
come from an OAuth client of type "Web application" in the Google Cloud
console; without them the feature is switched off.
"""

import logging
from urllib.parse import urlencode

import httpx

from app.config import get_settings
from app.errors import UpstreamError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
TIMEOUT = httpx.Timeout(10.0)

logger = logging.getLogger(__name__)


def is_configured() -> bool:
    """True if an OAuth client is configured."""
    settings = get_settings()
    return bool(settings.google_client_id and settings.google_client_secret)


def authorization_url(redirect_uri: str, state: str) -> str:
    """The Google sign-in page to send the browser to. `state` protects the callback against CSRF."""
    query = {
        "client_id": get_settings().google_client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    return f"{AUTH_URL}?{urlencode(query)}"


def fetch_profile(code: str, redirect_uri: str, transport: httpx.BaseTransport | None = None) -> dict:
    """Exchange the authorization `code` and return {"sub", "email"} of the Google account.

    Raises UpstreamError (502/504) if Google rejects the code, is unreachable or
    the account has no verified e-mail address. `transport` is for the tests.
    """
    settings = get_settings()
    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport) as client:
            token = client.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            token.raise_for_status()
            profile = client.get(USERINFO_URL, headers={"Authorization": f"Bearer {token.json()['access_token']}"})
            profile.raise_for_status()
            data = profile.json()
    except httpx.TimeoutException:
        raise UpstreamError(504, "Google sign-in timed out") from None
    except (httpx.HTTPError, ValueError, LookupError, TypeError) as exc:
        logger.warning("Google sign-in failed: %s", exc)
        raise UpstreamError(502, "Google sign-in failed") from None

    if not isinstance(data, dict) or not data.get("sub") or not data.get("email") or data.get("email_verified") not in (True, "true"):
        raise UpstreamError(502, "Google did not return a verified e-mail address")
    return {"sub": str(data["sub"]), "email": str(data["email"]).lower()}
