"""GitHub OAuth sign-in routes for the local AI SDLC demo."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from os import getenv
from urllib.parse import urlencode

import requests
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse


# Read local OAuth settings from .env. The client secret stays on the backend.
load_dotenv()

router = APIRouter(prefix="/auth", tags=["authentication"])

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
GITHUB_REDIRECT_URI = getenv(
    "GITHUB_OAUTH_REDIRECT_URI",
    "http://127.0.0.1:8000/auth/github/callback",
)


@dataclass
class GitHubToken:
    access_token: str
    refresh_token: str | None
    expires_at: float | None


# Local-demo token storage. Tokens stay on the backend, not in the browser cookie.
# Restarting the server clears this store, so you will need to sign in again.
_github_tokens: dict[str, GitHubToken] = {}


def _oauth_settings() -> tuple[str, str]:
    """Return required OAuth settings without exposing them in error messages."""
    client_id = getenv("GITHUB_OAUTH_CLIENT_ID")
    client_secret = getenv("GITHUB_OAUTH_CLIENT_SECRET")

    if not client_id or not client_secret:
        raise HTTPException(
            status_code=500,
            detail="GitHub OAuth is not configured. Check the local .env file.",
        )

    return client_id, client_secret


def _post_for_token(form_data: dict[str, str]) -> dict:
    """Exchange an OAuth code or refresh token for a GitHub access token."""
    try:
        response = requests.post(
            GITHUB_TOKEN_URL,
            data=form_data,
            headers={"Accept": "application/json"},
            timeout=20,
        )
        response.raise_for_status()
        token_data = response.json()
    except (requests.RequestException, ValueError) as error:
        raise HTTPException(
            status_code=502,
            detail="GitHub could not complete the sign-in request.",
        ) from error

    if token_data.get("error") or not token_data.get("access_token"):
        # Do not include token data or credentials in the error sent to the browser.
        raise HTTPException(
            status_code=502,
            detail="GitHub did not return a usable access token.",
        )

    return token_data


def _save_token_record(token_data: dict) -> str:
    """Keep token credentials in server memory and return a random session key."""
    session_key = secrets.token_urlsafe(32)
    expires_in = token_data.get("expires_in")
    expires_at = time.time() + int(expires_in) if expires_in else None

    _github_tokens[session_key] = GitHubToken(
        access_token=token_data["access_token"],
        refresh_token=token_data.get("refresh_token"),
        expires_at=expires_at,
    )
    return session_key


def get_github_access_token(request: Request) -> str:
    """Get a valid signed-in user's token for later repository/API routes."""
    session_key = request.session.get("github_session_key")
    token = _github_tokens.get(session_key) if session_key else None

    if token is None:
        raise HTTPException(status_code=401, detail="Sign in with GitHub first.")

    # GitHub access tokens expire. Refresh shortly before expiry when possible.
    if token.expires_at is None or token.expires_at > time.time() + 60:
        return token.access_token

    if not token.refresh_token:
        _github_tokens.pop(session_key, None)
        request.session.clear()
        raise HTTPException(
            status_code=401,
            detail="Your GitHub sign-in expired. Please sign in again.",
        )

    client_id, client_secret = _oauth_settings()
    refreshed = _post_for_token(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": token.refresh_token,
        }
    )

    new_session_key = _save_token_record(refreshed)
    _github_tokens.pop(session_key, None)
    request.session["github_session_key"] = new_session_key
    return refreshed["access_token"]


@router.get("/github/login")
def github_login(request: Request):
    """Send the browser to GitHub's authorization page."""
    client_id, _ = _oauth_settings()
    state = secrets.token_urlsafe(32)
    request.session["github_oauth_state"] = state

    # public_repo supports public-repository operations; read:user lets the app
    # show the signed-in GitHub account.
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": GITHUB_REDIRECT_URI,
            "scope": "public_repo read:user",
            "state": state,
        }
    )
    return RedirectResponse(f"{GITHUB_AUTHORIZE_URL}?{query}", status_code=302)


@router.get("/github/callback")
def github_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Check GitHub's return, exchange its code, and establish a local session."""
    if error:
        raise HTTPException(
            status_code=400,
            detail="GitHub sign-in was cancelled or denied.",
        )

    expected_state = request.session.pop("github_oauth_state", None)
    if (
        not expected_state
        or not state
        or not secrets.compare_digest(expected_state, state)
    ):
        raise HTTPException(
            status_code=400,
            detail="The sign-in check did not match. Please try again.",
        )

    if not code:
        raise HTTPException(
            status_code=400,
            detail="GitHub did not return an authorization code.",
        )

    client_id, client_secret = _oauth_settings()
    token_data = _post_for_token(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": GITHUB_REDIRECT_URI,
        }
    )

    try:
        user_response = requests.get(
            GITHUB_USER_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token_data['access_token']}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=20,
        )
        user_response.raise_for_status()
        github_user = user_response.json()
    except (requests.RequestException, ValueError) as error:
        raise HTTPException(
            status_code=502,
            detail="GitHub sign-in worked, but the account profile could not be loaded.",
        ) from error

    # Remove a previous local token if this browser signs in as another account.
    old_session_key = request.session.get("github_session_key")
    if old_session_key:
        _github_tokens.pop(old_session_key, None)

    session_key = _save_token_record(token_data)
    request.session.clear()
    request.session["github_session_key"] = session_key
    request.session["github_user"] = {
        "id": github_user.get("id"),
        "login": github_user.get("login"),
        "avatar_url": github_user.get("avatar_url"),
        "html_url": github_user.get("html_url"),
    }

    return RedirectResponse("/", status_code=302)


@router.get("/me")
def current_user(request: Request) -> dict:
    """Tell the frontend whether this browser has a valid GitHub session."""
    user = request.session.get("github_user")
    if not user:
        return {"authenticated": False, "user": None}

    try:
        get_github_access_token(request)
    except HTTPException:
        request.session.clear()
        return {"authenticated": False, "user": None}

    return {"authenticated": True, "user": user}


@router.post("/logout")
def logout(request: Request) -> dict:
    """End this browser's local sign-in session."""
    session_key = request.session.get("github_session_key")
    if session_key:
        _github_tokens.pop(session_key, None)

    request.session.clear()
    return {"authenticated": False}

@router.get("/repos")
def list_github_repositories(request: Request) -> dict:
    """Return the signed-in user's public repositories for the UI picker."""
    access_token = get_github_access_token(request)

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {access_token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    url = "https://api.github.com/user/repos"
    params = {
        "visibility": "public",
        "sort": "updated",
        "per_page": 100,
    }

    repositories = []

    try:
        # Follow GitHub's pagination links so accounts with many repos are covered.
        while url:
            response = requests.get(
                url,
                headers=headers,
                params=params,
                timeout=20,
            )
            response.raise_for_status()

            repositories.extend(response.json())
            url = response.links.get("next", {}).get("url")
            params = None  # The next URL already contains its page parameters.

    except requests.HTTPError as error:
        status_code = error.response.status_code if error.response else 502

        if status_code == 401:
            raise HTTPException(
                status_code=401,
                detail="GitHub authorization expired. Please sign in again.",
            ) from error

        raise HTTPException(
            status_code=502,
            detail="GitHub could not return the repository list.",
        ) from error

    except (requests.RequestException, ValueError) as error:
        raise HTTPException(
            status_code=502,
            detail="Could not connect to GitHub to load repositories.",
        ) from error

    return {
        "repositories": [
            {
                "id": repo["id"],
                "name": repo["name"],
                "full_name": repo["full_name"],
                "default_branch": repo.get("default_branch"),
                "html_url": repo["html_url"],
                "description": repo.get("description"),
            }
            for repo in repositories
            if not repo.get("private", True)
        ]
    }