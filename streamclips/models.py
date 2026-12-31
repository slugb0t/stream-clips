# SPDX-FileCopyrightText: 2026 slugb0t
# SPDX-License-Identifier: MIT
"""The model servers clips may use, and which one a request goes to.

Servers come from `[[llm.servers]]` in clips.toml, then the ones added on the Settings page or with
`clips model add` (kept in the database, their keys in files). Without `[[llm.servers]]`, clips' own
llama-server (or `llm.url`) is in the list too, the own one last since it can always be started. The owner's choice is "auto" (the first server that answers
and can do the job, in list order) or one server.

Servers that share one GPU can run in Proxmox containers of their own (`guest`). switch() stops
the others, then starts the asked one, with a Proxmox token that may only start and stop those
containers (`[llm.proxmox]`). Only the owner starts a switch, clips never does by itself.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import db
from .llm import LLMUnavailable, LocalLLM, on_private_network

log = logging.getLogger("clips.models")

ADDED, CHOICE, SWITCH, SWITCH_TOOK = "llm_servers", "llm_choice", "llm_switch", "llm_switch_took"  # rows in meta
AUTO, OWN = "auto", "local"
PROBE_S = 15.0  # how long an answer to "are you there?" is reused
SWITCH_QUIET_S = 120.0  # a switch without a sign of life for this long was cut off (service restart)
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


class ModelError(ValueError):
    """A problem to show the owner as it is."""


class SwitchReplaced(Exception):
    """Another switch was booked after this one: leave the containers and its state alone."""


# -- the list ------------------------------------------------------------------------------
def servers(conn, cfg) -> list[dict]:
    """Every server in order of preference, with `id`, `name` and `source` (file, own or added)."""
    llm = cfg["llm"]
    out = []
    for i, s in enumerate(llm.get("servers") or []):
        if not isinstance(s, dict) or not str(s.get("url") or "").strip():
            log.warning("llm.servers entry %d has no url, ignored", i + 1)
            continue
        out.append({**s, "id": str(s.get("id") or f"server-{i + 1}"), "source": "file"})
    own = [] if out else [{"id": OWN, "source": "own", "model_name": llm.get("model_name", ""),
                           "name": "Shared model server" if llm.get("url") else "Built-in server"}]
    if llm.get("url"):
        out, own = own or out, []
    added = db.meta_get(conn, ADDED, [])
    for s in added if isinstance(added, list) else []:
        if isinstance(s, dict) and s.get("id") and s.get("url"):
            out.append({**s, "source": "added"})
    out += own  # started on demand, so nothing after it would ever be used
    seen: set[str] = set()
    uniq = []
    for s in out:
        if s["id"] in seen:
            log.warning("model server id %s is used twice, the later one is ignored", s["id"])
            continue
        seen.add(s["id"])
        s["name"] = str(s.get("name") or s.get("model_name") or s["id"])
        uniq.append(s)
    return uniq


def choice(conn, cfg) -> str:
    """"auto" or the id of a server that still exists. While a switch that takes the choice along
    runs, that is its target. The stored choice only changes once the switch is done, so a failed or
    cut off one leaves the earlier choice as it was."""
    st = switch_state(conn)
    moving = st and st["state"] == "running" and st.get("takes")
    c = st["target"] if moving else db.meta_get(conn, CHOICE, AUTO)
    return c if any(s["id"] == c for s in servers(conn, cfg)) else AUTO


def client_cfg(cfg, server: dict) -> dict:
    """The `[llm]` settings with this server's own ones on top."""
    base = {k: v for k, v in cfg["llm"].items() if k not in ("servers", "proxmox")}
    if server["source"] == "own":
        return base
    own = {k: v for k, v in server.items() if k not in ("id", "name", "source", "guest")}
    return {**base, "api_key_file": "", "ca_file": "", "slot": -1, "vision": False, "json_mode": "schema", **own,
            "private_only": server["source"] == "added"}


# -- which one -----------------------------------------------------------------------------
class ModelPool:
    """Looks like one LocalLLM to the rest of clips and hands each request to a server from the list."""

    def __init__(self, conn, cfg, log_path=None):
        self.conn, self.cfg, self.log_path = conn, cfg, log_path
        self.clients: dict[str, tuple[dict, LocalLLM]] = {}
        self.probes: dict[str, tuple[float, str]] = {}
        self.last: LocalLLM | None = None

    def _client(self, server: dict) -> LocalLLM:
        want = client_cfg(self.cfg, server)
        have = self.clients.get(server["id"])
        if have and have[0] == want:
            return have[1]
        if have:
            have[1].stop()
        client = LocalLLM(want, self.log_path)
        self.clients[server["id"]] = (want, client)
        self.probes.pop(server["id"], None)
        return client

    def candidates(self) -> list[tuple[str, LocalLLM]]:
        """The chosen server, or all of them in order. Clients of removed servers are stopped."""
        listed = servers(self.conn, self.cfg)
        ids = {s["id"] for s in listed}
        for gone in [i for i in self.clients if i not in ids]:
            self.clients.pop(gone)[1].stop()
        chosen = choice(self.conn, self.cfg)
        return [(s["id"], self._client(s)) for s in listed if chosen in (AUTO, s["id"])]

    def _why_not(self, sid: str, client: LocalLLM) -> str:
        """"" when the server answers (or is clips' own, started on demand), else what is wrong."""
        if not client.external:
            return ""
        at, why = self.probes.get(sid, (0.0, ""))
        if time.time() - at > PROBE_S:
            why = client.away()
            self.probes[sid] = (time.time(), why)
        return why

    def pick(self, images: bool = False) -> LocalLLM:
        """The first server that is there and can do the job. Raises LLMUnavailable (wait) else."""
        why = []
        listed = self.candidates()
        for sid, client in listed:
            if images and not client.vision:
                why.append(f"{sid}: cannot see images")
                continue
            problem = self._why_not(sid, client) if len(listed) > 1 else ""  # else the request itself tells
            if not problem:
                return client
            why.append(f"{sid}: {problem}")
        raise LLMUnavailable("no model server for this. " + ", ".join(why))

    # -- what LocalLLM offers ----------------------------------------------------------
    @property
    def vision(self) -> bool:
        """Whether images can be sent now. With every server away: whether any could, so that the
        work waits for it instead of being done without."""
        listed = self.candidates()
        there = [c for sid, c in listed if len(listed) == 1 or not self._why_not(sid, c)]
        return any(c.vision for c in (there or [c for _, c in listed]))

    @property
    def could_see(self) -> bool:
        """Whether a server that may be used can see images, there or not."""
        return any(c.vision for _, c in self.candidates())

    @property
    def external(self) -> bool:
        try:
            return self.pick().external
        except LLMUnavailable:
            return True

    @property
    def model_name(self) -> str:
        return (self.last.cfg if self.last else self.cfg["llm"]).get("model_name", "")

    def busy(self) -> bool:
        try:
            return self.pick().busy()
        except LLMUnavailable:
            return False

    def chat_json(self, system, user, schema, images=None, **kw) -> dict:
        client = self.pick(bool(images))
        self.last = client
        try:
            return client.chat_json(system, user, schema, images, **kw)
        except LLMUnavailable:
            self.probes.clear()  # look again next time
            raise

    def maybe_unload(self) -> None:
        for _, client in self.clients.values():
            client.maybe_unload()

    def stop(self) -> None:
        for _, client in self.clients.values():
            client.stop()


# -- the owner's changes ---------------------------------------------------------------------
def choose(conn, cfg, sid: str, by: str) -> str:
    with db.tx(conn):
        listed = {s["id"]: s["name"] for s in servers(conn, cfg)}
        if sid != AUTO and sid not in listed:
            raise ModelError("That model is not in the list.")
        db.meta_set(conn, CHOICE, sid)
        st = db.meta_get(conn, SWITCH)
        if isinstance(st, dict) and st.get("takes"):  # a later choice counts, also when a switch still runs
            db.meta_set(conn, SWITCH, {**st, "takes": False})
        db.event(conn, "model_choice", detail={"by": by, "choice": sid})
    return "Clips uses the first model that is running" if sid == AUTO else f"Clips only uses {listed[sid]} now"


def key_dir(cfg) -> Path:
    return Path(cfg["paths"]["token_file"]).parent / "models"


def _private(host: str) -> bool:
    try:
        return on_private_network(host)
    except OSError:
        raise ModelError(f"No address found for {host}.") from None


def add(conn, cfg, body: dict, by: str) -> str:
    """Adds a server on the private network after asking it for its models. The key goes to a file
    only clips can read, never to the database."""
    url = str(body.get("url") or "").strip().rstrip("/")
    url = url[:-3] if url.endswith("/v1") else url
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname, parts.port
    except ValueError:
        parts = host = None
    if not host or parts.scheme not in ("http", "https") or parts.username or parts.query or parts.fragment:
        raise ModelError("Enter the server's address, like http://192.168.1.20:8080.")
    if not _private(host):
        raise ModelError("Only servers on your own network can be added here. Clips would send clip pictures, "
                         "transcripts and chat to this address.")
    key = str(body.get("key") or "").strip()
    if any(c.isspace() for c in key) or len(key) > 500 or not key.isascii():
        raise ModelError("The API key has spaces or characters a key cannot have.")
    name = " ".join(str(body.get("name") or "").split())[:60]
    model = str(body.get("model") or "").strip()[:200]
    probe = LocalLLM({**cfg["llm"], "url": url, "api_key_file": "", "ca_file": "", "private_only": True})
    probe._key = key or None
    try:
        found = probe.models()
    except LLMUnavailable as exc:
        raise ModelError(f"The server did not accept clips: {exc}.") from None
    if not model:
        if not found:
            raise ModelError("The server lists no models. Enter the model's name.")
        model = found[0]
    elif found and model not in found:
        raise ModelError(f"The server does not have {model}. It has: {', '.join(found[:8])}.")
    name = name or model
    sid = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-") or "model"
    with db.tx(conn):
        if sid == AUTO or any(s["id"] == sid for s in servers(conn, cfg)):
            raise ModelError("There is already a model with this name.")
        entry = {"id": sid, "name": name, "url": url, "model_name": model, "vision": body.get("vision") is True,
                 "json_mode": "object" if body.get("json_mode") == "object" else "schema"}
        if key:
            folder = key_dir(cfg)
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            path = folder / f"{sid}.key"
            path.unlink(missing_ok=True)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
                fh.write(key + "\n")
            entry["api_key_file"] = str(path)
        added = db.meta_get(conn, ADDED, [])
        db.meta_set(conn, ADDED, [*(added if isinstance(added, list) else []), entry])
        db.event(conn, "model_added", detail={"by": by, "id": sid, "model": model})
    return f"{name} added"


def remove(conn, cfg, sid: str, by: str) -> str:
    with db.tx(conn):
        added = db.meta_get(conn, ADDED, [])
        # looked up here first: a server in clips.toml with the same id hides an added one
        hit = next((s for s in (added if isinstance(added, list) else []) if s.get("id") == sid), None)
        if hit is None:
            if any(s["id"] == sid for s in servers(conn, cfg)):
                raise ModelError("This model is set in clips.toml. Remove it there.")
            raise ModelError("That model is not in the list.")
        db.meta_set(conn, ADDED, [s for s in added if s.get("id") != sid])
        if db.meta_get(conn, CHOICE, AUTO) == sid and not any(s["id"] == sid for s in servers(conn, cfg)):
            db.meta_set(conn, CHOICE, AUTO)
        db.event(conn, "model_removed", detail={"by": by, "id": sid})
        if ID.fullmatch(sid):  # before the commit, so a server added again keeps its new key
            (key_dir(cfg) / f"{sid}.key").unlink(missing_ok=True)
    return f"{hit['name']} removed"


# -- containers on one GPU ---------------------------------------------------------------------
class Proxmox:
    """The few Proxmox API calls a switch needs."""

    def __init__(self, cfg):
        p = cfg["llm"].get("proxmox") or {}
        self.base, self.node = str(p.get("url") or "").rstrip("/"), str(p.get("node") or "")
        self.token_file, self.verify = str(p.get("token_file") or ""), str(p.get("ca_file") or "") or True
        self.ready = bool(self.base.startswith("https://") and self.node and self.token_file)

    def call(self, method: str, guest: int, what: str, data: dict | None = None):
        import requests

        try:
            token = Path(self.token_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ModelError(f"cannot read the Proxmox token file ({exc.__class__.__name__})") from None
        try:
            r = requests.request(method, f"{self.base}/api2/json/nodes/{self.node}/lxc/{int(guest)}/status/{what}",
                                 headers={"Authorization": f"PVEAPIToken={token}"}, data=data, timeout=15,
                                 verify=self.verify, allow_redirects=False)
        except (requests.RequestException, OSError) as exc:
            raise ModelError(f"Proxmox is not reachable ({exc.__class__.__name__})") from None
        if r.status_code != 200:
            raise ModelError(f"Proxmox refused to {what} container {guest} (HTTP {r.status_code})")
        return r.json().get("data")

    def running(self, guest: int) -> bool:
        return (self.call("GET", guest, "current") or {}).get("status") == "running"


def is_off(conn, cfg, sid: str) -> bool:
    """Whether the server's container can be started here and is not running."""
    s = next((s for s in servers(conn, cfg) if s["id"] == sid), None)
    px = Proxmox(cfg)
    return bool(s and s["source"] == "file" and s.get("guest") and px.ready) and not px.running(s["guest"])


def switch_state(conn) -> dict | None:
    """The last switch: {target, name, stops, state: running|done|failed, stage: stop|start|load|back,
    step, error, at, stage_at, beat, run, takes, took_s, usual_s}. `takes`: the choice moves along."""
    st = db.meta_get(conn, SWITCH)
    if not isinstance(st, dict):
        return None
    if st.get("state") == "running" and time.time() - float(st.get("beat") or st.get("at") or 0) > SWITCH_QUIET_S:
        return {**st, "state": "failed", "error": "The switch was cut off. Try again."}
    return st


def begin_switch(conn, cfg, sid: str, by: str, pin: bool = False) -> dict:
    """Checks and books a switch; run_switch does it. A fixed choice moves along with it, and `pin`
    makes the target the fixed choice."""
    target = next((s for s in servers(conn, cfg) if s["id"] == sid), None)
    if target is None or target.get("source") != "file" or not target.get("guest"):
        raise ModelError("This model has no container to start.")
    if not Proxmox(cfg).ready:
        raise ModelError("Set [llm.proxmox] in clips.toml first.")
    with db.tx(conn):
        now = switch_state(conn)
        if now and now["state"] == "running":
            raise ModelError("A switch is already running.")
        t, usual = time.time(), db.meta_get(conn, SWITCH_TOOK, {})
        st = {"target": sid, "name": target["name"], "stops": [], "state": "running", "stage": "stop", "step": "Starting",
              "at": t, "stage_at": t, "beat": t, "run": uuid.uuid4().hex,
              "takes": pin or choice(conn, cfg) != AUTO,  # else clips keeps waiting for a model that was just stopped
              "usual_s": usual.get(sid) if isinstance(usual, dict) else None}
        db.meta_set(conn, SWITCH, st)
        db.event(conn, "model_switch", detail={"by": by, "to": sid})
    return st


def run_switch(conn, cfg, st: dict, wait=time.sleep) -> dict:
    """Stops the other containers, waits until they are off (that frees the GPU), then starts the
    asked one and waits until its server answers. When that fails, it goes back to what ran before."""
    listed = [s for s in servers(conn, cfg) if s.get("source") == "file" and s.get("guest")]
    target = next(s for s in listed if s["id"] == st["target"])
    px = Proxmox(cfg)
    stopped: list[dict] = []
    started = False

    def save(**changes):
        """Keeps the switch alive, and ends it here when another one has taken over."""
        with db.tx(conn):
            now = db.meta_get(conn, SWITCH)
            if not isinstance(now, dict) or now.get("run") != st["run"]:
                raise SwitchReplaced
            st.update(changes, beat=time.time(), takes=now.get("takes", False))
            db.meta_set(conn, SWITCH, st)
            if st["state"] == "done" and st["takes"]:
                db.meta_set(conn, CHOICE, st["target"])

    def until(check, seconds, error):
        end = time.time() + seconds
        while not check():
            if time.time() > end:
                raise ModelError(error)
            wait(2)
            save()

    def stop(s):
        px.call("POST", s["guest"], "shutdown", {"timeout": 60, "forceStop": 1})
        until(lambda: not px.running(s["guest"]), 100, f"{s['name']} did not stop")

    def go_back() -> str:
        """Starts what this switch stopped, once the target is off again. Returns what to tell."""
        if not stopped:
            return ""
        names = " and ".join(s["name"] for s in stopped)
        try:
            save(stage="back", stage_at=time.time(), step=f"Going back to {names}")
            if started and px.running(target["guest"]):
                stop(target)
            again = [s for s in stopped if not px.running(s["guest"])]
            for s in again:
                save()
                px.call("POST", s["guest"], "start")
        except ModelError as exc:
            return f" Going back to {names} failed too: {exc}."
        return f" Started {' and '.join(s['name'] for s in again)} again." if again else ""

    try:
        try:
            on = [s for s in listed if s["guest"] != target["guest"] and px.running(s["guest"])]
            save(stops=[s["name"] for s in on])
            for s in on:
                save(step=f"Stopping {s['name']}")
                stopped.append(s)
                stop(s)
            if not px.running(target["guest"]):
                save(stage="start", stage_at=time.time(), step=f"Starting {target['name']}")
                started = True
                px.call("POST", target["guest"], "start")
            save(stage="load", stage_at=time.time(), step=f"Loading {target['name']}")
            client = LocalLLM(client_cfg(cfg, target))
            until(lambda: not client.away(), 240, f"{target['name']} started but does not answer")
            save(state="done", step="", took_s=round(time.time() - st["at"]))
            if stopped and started:  # a full switch: how long to expect next time
                usual = db.meta_get(conn, SWITCH_TOOK, {})
                db.meta_set(conn, SWITCH_TOOK, {**(usual if isinstance(usual, dict) else {}), target["id"]: st["took_s"]})
        except ModelError as exc:
            back = go_back()
            save(state="failed", error=f"{exc}.{back}" if back else str(exc))
        except SwitchReplaced:
            raise
        except Exception as exc:  # noqa: BLE001  the owner's page must not wait forever
            log.exception("model switch failed")
            save(state="failed", error=f"{exc.__class__.__name__}.{go_back()}")
    except SwitchReplaced:
        log.warning("model switch to %s ended, another one took over", st["target"])
        return {**st, "state": "failed", "error": "Another switch took over."}
    db.event(conn, "model_switch_done", detail={"to": st["target"], "state": st["state"], "error": st.get("error", "")})
    return st


def switch_in_background(cfg, sid: str, by: str, pin: bool = False) -> dict:
    """Books a switch and runs it in a thread. The database is opened first: a switch that could not
    run must not be booked."""
    conn = db.connect(cfg["paths"]["state_db"])

    def work():
        try:
            run_switch(conn, cfg, dict(st))
        finally:
            conn.close()

    try:
        st = begin_switch(conn, cfg, sid, by, pin)
        try:
            threading.Thread(target=work, name="model-switch", daemon=True).start()
        except RuntimeError as exc:
            db.meta_set(conn, SWITCH, {**st, "state": "failed", "error": "The switch could not start. Try again."})
            raise ModelError("The switch could not start. Try again.") from exc
    except BaseException:
        conn.close()
        raise
    return st


# -- for the Settings page and `clips model` ---------------------------------------------------
def view(conn, cfg) -> dict:
    """The list with each server's state now. Never contains a key or where one is kept."""
    from concurrent.futures import ThreadPoolExecutor

    listed, chosen, px = servers(conn, cfg), choice(conn, cfg), Proxmox(cfg)
    st = switch_state(conn)
    moving = st["target"] if st and st["state"] == "running" else None

    def one(s):
        client = LocalLLM(client_cfg(cfg, s))
        off, trouble = False, ""
        if s.get("guest") and px.ready:  # asked first: a stopped container only answers with a timeout
            try:
                off = not px.running(s["guest"])
            except ModelError as exc:
                trouble = str(exc)
        why = client.away() if client.external and not off else ""
        if why and trouble:
            why = trouble
        if why and moving == s["id"]:  # its container is up, the server in it is not yet
            why = "loading its model"
        state = "off" if off else "loading" if "loading" in why else "away" if why else "ready"
        return {"id": s["id"], "name": s["name"], "model": client.cfg.get("model_name", ""), "vision": client.vision,
                "source": s["source"], "address": "" if s["source"] == "own" else urlsplit(str(s["url"])).netloc.split("@")[-1],
                "state": state, "problem": "" if off else why,
                "switchable": bool(s["source"] == "file" and s.get("guest") and px.ready)}

    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(one, listed))
    using = next((r for r in rows if r["state"] == "ready" and chosen in (AUTO, r["id"])), None)
    return {"choice": chosen, "servers": rows, "using": using["id"] if using else None,
            "switch": {k: v for k, v in st.items() if k not in ("run", "beat", "takes")} | {"now": time.time()} if st else None}


def handle(conn, cfg, body: dict, by: str) -> tuple[int, dict]:
    action, sid = str(body.get("action") or ""), str(body.get("id") or "")
    try:
        if action == "choose":
            msg = choose(conn, cfg, sid, by)
        elif action == "use":  # the Settings page: only this model, and start it when it is off
            if is_off(conn, cfg, sid):
                st = switch_in_background(cfg, sid, by, pin=True)
                msg = f"Switching to {st['name']}"
            else:
                msg = choose(conn, cfg, sid, by)
        elif action == "add":
            msg = add(conn, cfg, body, by)
        elif action == "remove":
            msg = remove(conn, cfg, sid, by)
        elif action == "switch":
            st = switch_in_background(cfg, sid, by)
            msg = f"Switching to {st['name']}"
        else:
            return 400, {"ok": False, "message": "unknown action"}
    except ModelError as exc:
        return 400, {"ok": False, "message": str(exc)}
    return 200, {"ok": True, "message": msg, "models": view(conn, cfg)}
