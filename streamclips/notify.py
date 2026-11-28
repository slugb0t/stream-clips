"""Messages to the owner on Discord, through a channel webhook, when something needs them.

What is sent is set by notify.events:
  "failed"     a post that will not go out by itself any more (automatic tries used up, the
               owner's "Publish now" failed, or a restart cut a publish off)
  "retry"      each failed try that another try will follow
  "published"  each post that went out
The webhook URL is a secret (anyone holding it can write to the channel): `clips notify set`
stores it in notify.webhook_path (0600). It is never printed or logged. Sending never raises:
a message that cannot be sent is logged without the URL and dropped.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

log = logging.getLogger("clips.notify")

EVENTS = ("failed", "retry", "published")
WEBHOOK_RE = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+$")
MAX_CHARS = 1900  # Discord's limit is 2000


def load_webhook(ncfg: dict) -> str | None:
    try:
        url = json.loads(Path(ncfg["webhook_path"]).read_text()).get("webhook", "")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None
    return url if WEBHOOK_RE.match(url or "") else None


def save_webhook(ncfg: dict, url: str) -> None:
    url = url.strip()
    if not WEBHOOK_RE.match(url):
        raise ValueError("that is not a Discord webhook URL (https://discord.com/api/webhooks/<id>/<token>)")
    p = Path(ncfg["webhook_path"])
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".discord-")
    with os.fdopen(fd, "w") as fh:
        json.dump({"webhook": url, "saved_at": time.time()}, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def remove_webhook(ncfg: dict) -> None:
    Path(ncfg["webhook_path"]).unlink(missing_ok=True)


def ready(cfg) -> bool:
    return bool(cfg["notify"]["enabled"]) and load_webhook(cfg["notify"]) is not None


def wants(cfg, event: str) -> bool:
    return event in (cfg["notify"].get("events") or ()) and ready(cfg)


def send(cfg, text: str, session=None, force: bool = False) -> bool:
    """Post one message to the channel. True when Discord took it. `force` sends even when
    notify.enabled is false (the test message)."""
    ncfg = cfg["notify"]
    url = load_webhook(ncfg)
    if not url or not (force or ncfg["enabled"]):
        return False
    if session is None:
        import requests

        session = requests
    body = {"content": text[:MAX_CHARS], "username": ncfg.get("username") or "clips",
            "allowed_mentions": {"parse": []}}
    try:
        r = session.post(url, json=body, timeout=float(ncfg["timeout_s"]))
    except Exception as exc:  # noqa: BLE001  (requests errors include the URL)
        log.warning("Discord message not sent: %s", type(exc).__name__)
        return False
    if r.status_code >= 300:
        log.warning("Discord message not sent: HTTP %s", r.status_code)
        return False
    return True


def link(cfg, cid: str) -> str:
    base = (cfg["notify"].get("site_url") or "").rstrip("/")
    return f"{base}/p/{cid}" if base and cid else ""


def short_error(err: str) -> str:
    """The platform's answer in a few words, for a phone screen."""
    e = err or ""
    if "not in the status to upload" in e or "ProcessingFailedError" in e:
        return "Instagram did not finish processing the upload"
    if "publishing limit" in e:
        return "Instagram's daily publishing limit is used up"
    if "video file is missing" in e:
        return "the clip's video file is gone"
    if "interrupted by a restart" in e:
        return "a restart cut the upload off; it may or may not be on the profile"
    if "may still appear" in e:
        return "it may still appear: check before trying again"
    return e[:200]
