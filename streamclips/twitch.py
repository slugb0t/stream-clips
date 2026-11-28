"""Twitch authentication (device code flow, public client) and Helix calls.

Token file layout (0600, owner clips): {"access_token", "refresh_token", "expires_at",
"scopes", "user_id", "user_login", "obtained_at", "client_id"}. Only the monitor refreshes the
token (refresh tokens of public clients are single use); other processes re-read the file.

A token works only with the Client ID of the app it was issued to, so the file keeps that ID and
every call uses it. `twitch.client_id` in clips.toml picks the app for a new login; without it, the
review site asks for the Client ID and logs in from the browser (`SiteLogin`), no restart needed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path

import requests

log = logging.getLogger("clips.twitch")

ID_BASE = "https://id.twitch.tv/oauth2"
HELIX = "https://api.twitch.tv/helix"
UA = "stream-clips/0.1 (self-hosted)"


# What twitch.client_id is before the owner puts their own app's in (config default, example file)
PLACEHOLDER_CLIENT_IDS = {"", "REPLACE_ME"}
# A Client ID from the Twitch developer console: letters and digits (30 today). Anything else is a
# paste mistake; Twitch itself checks the rest when the login starts.
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9]{20,40}$")
NO_TOKEN = "no Twitch login yet; log in from the review site's Today page or run `clips auth login`"


class AuthError(RuntimeError):
    pass


def configured_client_id(cfg) -> str:
    """twitch.client_id from clips.toml, or "" while it is still the placeholder."""
    v = str(cfg["twitch"].get("client_id") or "").strip()
    return "" if v in PLACEHOLDER_CLIENT_IDS else v


def login_client_id(cfg) -> str:
    """The app a new login uses: twitch.client_id, else the one the last login used (kept in the
    token file, for example when it was pasted on the review site)."""
    return configured_client_id(cfg) or str((read_token(cfg["paths"]["token_file"]) or {}).get("client_id") or "")


def _message(r: requests.Response) -> str:
    try:
        return str(r.json().get("message", "")) or r.reason
    except ValueError:
        return r.reason or ""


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


def device_start(client_id: str, scopes: list[str]) -> dict:
    """Ask Twitch for a login code: {"device_code", "user_code", "verification_uri", "expires_in",
    "interval"}. AuthError when Twitch does not accept the Client ID."""
    r = requests.post(f"{ID_BASE}/device", data={"client_id": client_id, "scopes": " ".join(scopes)}, timeout=15)
    if r.status_code != 200:
        raise AuthError(f"Twitch did not accept this Client ID ({r.status_code} {_message(r)})")
    return r.json()


def device_poll(client_id: str, scopes: list[str], device_code: str) -> tuple[str, dict | None]:
    """One check of a code shown to the owner: ("ok", token), ("authorization_pending", None) or
    ("slow_down", None). AuthError when the code was declined or expired."""
    t = requests.post(
        f"{ID_BASE}/token",
        data={
            "client_id": client_id,
            "scopes": " ".join(scopes),
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        },
        timeout=15,
    )
    msg = _message(t)
    if t.status_code != 200:
        if msg in ("authorization_pending", "slow_down"):
            return msg, None
        raise AuthError(f"device login failed: {t.status_code} {msg}")
    tok = _token_from_response(t.json())
    tok["client_id"] = client_id
    try:
        who = helix_get(client_id, tok["access_token"], "users", {})
    except (AuthError, requests.RequestException) as exc:
        raise AuthError(f"Twitch approved the login, but reading the account failed ({type(exc).__name__}); "
                        "try again") from exc
    if who.get("data"):
        tok["user_id"] = who["data"][0]["id"]
        tok["user_login"] = who["data"][0]["login"]
    return "ok", tok


def device_login(client_id: str, scopes: list[str], token_path: str, out=print) -> dict:
    """Interactive device code flow (`clips auth login`). Prints the code; polls until approved."""
    d = device_start(client_id, scopes)
    out(f"Open {d['verification_uri']} and enter code: {d['user_code']}")
    out(f"(code valid for {d['expires_in'] // 60} minutes; waiting for approval...)")
    deadline = time.time() + d["expires_in"]
    interval = d.get("interval", 5)
    while time.time() < deadline:
        time.sleep(interval)
        state, tok = device_poll(client_id, scopes, d["device_code"])
        if state == "ok":
            _write_token(token_path, tok)
            out(f"Authorized as {tok.get('user_login')} (scopes: {', '.join(tok['scopes'])}). Token stored.")
            return tok
        if state == "slow_down":
            interval += 5
    raise AuthError("device code expired before approval")


class SiteLogin:
    """A Twitch login started from the review site, one at a time. A background thread checks with
    Twitch until the owner approves the code, then stores the token as `clips auth login` does. The
    other services re-read the token file, so nothing restarts."""

    def __init__(self, token_path: str, scopes: list[str], on_login=None):
        self.token_path = token_path
        self.scopes = list(scopes)
        self.on_login = on_login
        self.sleep = time.sleep
        self._lock = threading.Lock()
        self._gen = 0
        self._state: dict = {"state": "idle"}
        self._deadline = 0.0

    def status(self) -> dict:
        """{"state": "idle" | "pending" | "ok" | "error", ...}: the code and where to enter it
        while pending, the account once approved, or what went wrong."""
        with self._lock:
            st = dict(self._state)
            if st["state"] == "pending":
                st["expires_in"] = max(0, round(self._deadline - time.time()))
        return st

    def start(self, client_id: str) -> dict:
        """Get a code from Twitch (AuthError when it does not accept the Client ID) and wait for
        the approval in the background. A new start replaces a pending one."""
        d = device_start(client_id, self.scopes)
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._deadline = time.time() + float(d.get("expires_in", 1800))
            self._state = {"state": "pending", "user_code": d["user_code"],
                           "verification_uri": d["verification_uri"], "client_id": client_id}
        st = self.status()  # the code, even if the approval comes before this returns
        threading.Thread(target=self._wait, args=(gen, client_id, d), name="twitch-login", daemon=True).start()
        return st

    def cancel(self) -> dict:
        with self._lock:
            self._gen += 1
            self._state = {"state": "idle"}
        return self.status()

    def _end(self, gen: int, state: dict) -> bool:
        with self._lock:
            if gen != self._gen:
                return False
            self._state = state
            return True

    def _wait(self, gen: int, client_id: str, d: dict) -> None:
        interval = float(d.get("interval", 5))
        deadline = time.time() + float(d.get("expires_in", 1800))
        while time.time() < deadline:
            self.sleep(interval)
            if gen != self._gen:
                return  # cancelled, or a newer login replaced this one
            try:
                state, tok = device_poll(client_id, self.scopes, d["device_code"])
            except AuthError as exc:
                text = str(exc)
                if "invalid device code" in text:
                    text = "The code expired or the login was declined on Twitch. Start again."
                self._end(gen, {"state": "error", "error": text})
                return
            except requests.RequestException:
                continue  # Twitch unreachable for a moment: keep checking until the code expires
            if state == "slow_down":
                interval += 5
            elif state == "ok":
                with self._lock:
                    if gen != self._gen:
                        return
                    _write_token(self.token_path, tok)
                if self.on_login:  # before "ok", so whoever sees "ok" also sees the login recorded
                    try:
                        self.on_login(tok)
                    except Exception:
                        log.exception("recording the Twitch login failed")
                self._end(gen, {"state": "ok", "user_login": tok.get("user_login"), "client_id": client_id})
                return
        self._end(gen, {"state": "error", "error": "The code expired before it was approved. Start again."})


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
    """Refresh with the app the token belongs to (its own client_id; `client_id` for older token
    files without one)."""
    tok = read_token(token_path)
    if not tok or not tok.get("refresh_token"):
        raise AuthError("no refresh token; log in again from the review site's Today page or run `clips auth login`")
    r = requests.post(
        f"{ID_BASE}/token",
        data={"client_id": tok.get("client_id") or client_id, "grant_type": "refresh_token",
              "refresh_token": tok["refresh_token"]},
        timeout=15,
    )
    if r.status_code != 200:
        raise AuthError(f"refresh failed: {r.status_code} {_message(r)}")
    new = _token_from_response(r.json(), tok)
    _write_token(token_path, new)
    return new


def validate(access_token: str) -> dict | None:
    r = requests.get(f"{ID_BASE}/validate", headers={"Authorization": f"OAuth {access_token}"}, timeout=10)
    return r.json() if r.status_code == 200 else None


class TokenProvider:
    """Reads the token file; refreshes only if `owner` is True."""

    def __init__(self, client_id: str, token_path: str, owner: bool = False):
        self.fallback_client_id = client_id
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

    @property
    def client_id(self) -> str:
        """The Client ID of the app the token was issued to, which every call must send; older
        token files without one use twitch.client_id."""
        return str((self._load() or {}).get("client_id") or self.fallback_client_id)

    def get(self, min_valid_s: float = 600) -> dict:
        tok = self._load()
        if not tok:
            raise AuthError(NO_TOKEN)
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
