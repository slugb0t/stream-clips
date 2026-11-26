"""Twitch authentication (device code flow, public client) and Helix calls.

Token file layout (0600, owner clips): {"access_token", "refresh_token", "expires_at",
"scopes", "user_id", "user_login", "obtained_at"}. Only the monitor refreshes the token
(refresh tokens of public clients are single use); other processes re-read the file.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import requests

ID_BASE = "https://id.twitch.tv/oauth2"
HELIX = "https://api.twitch.tv/helix"
UA = "stream-clips/0.1 (self-hosted)"


class AuthError(RuntimeError):
    pass


def _write_token(path: str, data: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".token-")
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def read_token(path: str) -> dict | None:
    try:
        with open(path) as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def device_login(client_id: str, scopes: list[str], token_path: str, out=print) -> dict:
    """Interactive device code flow. Prints the code; polls until approved."""
    r = requests.post(f"{ID_BASE}/device", data={"client_id": client_id, "scopes": " ".join(scopes)}, timeout=15)
    r.raise_for_status()
    d = r.json()
    out(f"Open {d['verification_uri']} and enter code: {d['user_code']}")
    out(f"(code valid for {d['expires_in'] // 60} minutes; waiting for approval...)")
    deadline = time.time() + d["expires_in"]
    interval = d.get("interval", 5)
    while time.time() < deadline:
        time.sleep(interval)
        t = requests.post(
            f"{ID_BASE}/token",
            data={
                "client_id": client_id,
                "scopes": " ".join(scopes),
                "device_code": d["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            timeout=15,
        )
        body = t.json()
        if t.status_code == 200:
            tok = _token_from_response(body)
            who = helix_get(client_id, tok["access_token"], "users", {})
            if who.get("data"):
                tok["user_id"] = who["data"][0]["id"]
                tok["user_login"] = who["data"][0]["login"]
            _write_token(token_path, tok)
            out(f"Authorized as {tok.get('user_login')} (scopes: {', '.join(tok['scopes'])}). Token stored.")
            return tok
        msg = body.get("message", "")
        if msg == "authorization_pending":
            continue
        if msg == "slow_down":
            interval += 5
            continue
        raise AuthError(f"device login failed: {t.status_code} {msg}")
    raise AuthError("device code expired before approval")


def _token_from_response(body: dict, old: dict | None = None) -> dict:
    now = time.time()
    tok = dict(old or {})
    tok.update(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token", tok.get("refresh_token")),
        expires_at=now + float(body.get("expires_in", 3600)),
        scopes=body.get("scope", tok.get("scopes", [])),
        obtained_at=now,
    )
    return tok


def refresh(client_id: str, token_path: str) -> dict:
    tok = read_token(token_path)
    if not tok or not tok.get("refresh_token"):
        raise AuthError("no refresh token; run `clips auth login`")
    r = requests.post(
        f"{ID_BASE}/token",
        data={"client_id": client_id, "grant_type": "refresh_token", "refresh_token": tok["refresh_token"]},
        timeout=15,
    )
    if r.status_code != 200:
        raise AuthError(f"refresh failed: {r.status_code} {r.json().get('message', '')}")
    new = _token_from_response(r.json(), tok)
    _write_token(token_path, new)
    return new


def validate(access_token: str) -> dict | None:
    r = requests.get(f"{ID_BASE}/validate", headers={"Authorization": f"OAuth {access_token}"}, timeout=10)
    return r.json() if r.status_code == 200 else None


class TokenProvider:
    """Reads the token file; refreshes only if `owner` is True."""

    def __init__(self, client_id: str, token_path: str, owner: bool = False):
        self.client_id = client_id
        self.token_path = token_path
        self.owner = owner
        self._tok: dict | None = None
        self._mtime = 0.0

    def _load(self) -> dict | None:
        try:
            m = os.stat(self.token_path).st_mtime
        except FileNotFoundError:
            return None
        if self._tok is None or m != self._mtime:
            self._tok = read_token(self.token_path)
            self._mtime = m
        return self._tok

    def get(self, min_valid_s: float = 600) -> dict:
        tok = self._load()
        if not tok:
            raise AuthError("no token; run `clips auth login`")
        if tok["expires_at"] - time.time() < min_valid_s:
            if self.owner:
                self._tok = refresh(self.client_id, self.token_path)
                self._mtime = os.stat(self.token_path).st_mtime
                return self._tok
            if tok["expires_at"] - time.time() < 30:
                raise AuthError("token expired and this process does not refresh; is clips-monitor running?")
        return tok

    def force_reload(self) -> None:
        self._tok = None


def helix_get(client_id: str, access_token: str, endpoint: str, params, timeout: float = 10) -> dict:
    r = requests.get(
        f"{HELIX}/{endpoint}",
        params=params,
        headers={"Client-Id": client_id, "Authorization": f"Bearer {access_token}", "User-Agent": UA},
        timeout=timeout,
    )
    if r.status_code == 401:
        raise AuthError(f"helix 401 on {endpoint}")
    r.raise_for_status()
    return r.json()


class Helix:
    def __init__(self, tokens: TokenProvider, timeout: float = 10):
        self.tokens = tokens
        self.timeout = timeout

    def _get(self, endpoint, params):
        tok = self.tokens.get()
        try:
            return helix_get(self.tokens.client_id, tok["access_token"], endpoint, params, self.timeout)
        except AuthError:
            self.tokens.force_reload()
            tok = self.tokens.get(min_valid_s=10**9 if self.tokens.owner else 600)
            return helix_get(self.tokens.client_id, tok["access_token"], endpoint, params, self.timeout)

    def users(self, logins: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(logins), 100):
            out += self._get("users", [("login", l) for l in logins[i : i + 100]]).get("data", [])
        return out

    def games_by_name(self, names: list[str]) -> list[dict]:
        return self._get("games", [("name", n) for n in names]).get("data", [])

    def games_by_id(self, ids: list[str]) -> list[dict]:
        return self._get("games", [("id", i) for i in ids[:100]]).get("data", []) if ids else []

    def top_games(self, first: int = 50) -> list[dict]:
        """The categories with the most viewers right now (Twitch's Browse page order)."""
        return self._get("games/top", [("first", str(min(100, first)))]).get("data", [])

    def search_categories(self, query: str, first: int = 10) -> list[dict]:
        return self._get("search/categories", [("query", query), ("first", str(first))]).get("data", [])

    def channels(self, broadcaster_ids: list[str]) -> list[dict]:
        """Channel info: the current or last category (game_id, game_name) and title."""
        out = []
        for i in range(0, len(broadcaster_ids), 100):
            out += self._get("channels", [("broadcaster_id", b) for b in broadcaster_ids[i : i + 100]]).get("data", [])
        return out

    def streams(self, user_ids: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(user_ids), 100):
            params = [("user_id", u) for u in user_ids[i : i + 100]] + [("first", "100")]
            out += self._get("streams", params).get("data", [])
        return out

    def post(self, endpoint: str, body: dict) -> requests.Response:
        tok = self.tokens.get()
        return requests.post(
            f"{HELIX}/{endpoint}",
            json=body,
            headers={"Client-Id": self.tokens.client_id, "Authorization": f"Bearer {tok['access_token']}", "User-Agent": UA},
            timeout=self.timeout,
        )

    def delete(self, endpoint: str, params) -> requests.Response:
        tok = self.tokens.get()
        return requests.delete(
            f"{HELIX}/{endpoint}",
            params=params,
            headers={"Client-Id": self.tokens.client_id, "Authorization": f"Bearer {tok['access_token']}", "User-Agent": UA},
            timeout=self.timeout,
        )
