"""Local language model client for post captions (llama.cpp's llama-server, OpenAI-compatible API).

With `llm.url` empty the client starts its own llama-server on a free localhost port when a
request comes in and stops it after `llm.idle_unload_s` without requests, so the model only
holds GPU memory while captions are being drafted. With `llm.url` set it talks to that server
(for example a shared one) and never starts or stops anything:

- the API key comes from `llm.api_key_file` (read once, sent as a Bearer token, never logged
  and never put in an error message);
- `llm.slot` pins every request to one slot (`id_slot`), so another user of the server keeps
  its own slot and cache;
- a server that cannot be reached, is loading or does not answer in time raises plain
  LLMUnavailable, so callers wait and try again later instead of failing the clip;
- `busy()` reads /slots and says whether another slot is working right now.

Every answer's `timings` go to llm.log as one JSON line.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("clips.llm")


class LLMUnavailable(RuntimeError):
    """The model cannot run right now (missing files, not enough GPU memory, server failed)."""


class LLMRequestFailed(LLMUnavailable):
    """The server ran but this one request failed (timeout, HTTP error, unusable output)."""


class LLMServerCrashed(LLMRequestFailed):
    """llama-server died while answering. Rarely the request's fault, so trying again is fair."""


def free_vram_gb() -> float | None:
    try:
        import pynvml

        pynvml.nvmlInit()
        try:
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            return pynvml.nvmlDeviceGetMemoryInfo(h).free / 2**30
        finally:
            pynvml.nvmlShutdown()
    except Exception:  # noqa: BLE001
        return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SAMPLING_KEYS = ("top_p", "top_k", "presence_penalty")  # sent only when set; unset = the server's default
AWAY_STATUS = {429: "is busy", 502: "unavailable", 503: "unavailable", 504: "did not answer in time"}


def mismatch(value, schema: dict, at: str = "answer") -> str:
    """"" when the value fits the schema, else what does not. Knows the parts clips' schemas use."""
    kinds = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}
    want = schema.get("type")
    if isinstance(want, str) and want in kinds and (
            not isinstance(value, kinds[want]) or (isinstance(value, bool) and want != "boolean")):
        return f"{at} is not a {want}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{at} is not one of the choices"
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                return f"{at}.{key} is missing"
        for key, sub in schema.get("properties", {}).items():
            if key in value and (wrong := mismatch(value[key], sub, f"{at}.{key}")):
                return wrong
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", len(value)):
            return f"{at} has {len(value)} entries"
        for i, item in enumerate(value):
            if isinstance(schema.get("items"), dict) and (wrong := mismatch(item, schema["items"], f"{at}[{i}]")):
                return wrong
    if isinstance(value, (int, float)) and not schema.get("minimum", value) <= value <= schema.get("maximum", value):
        return f"{at} is out of range"
    return ""


def on_private_network(host: str) -> bool:
    """Whether every address of the host is on a private network (or Tailscale's range).
    Raises OSError when it has none."""
    try:
        found = {i[4][0].split("%")[0] for i in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)}
    except UnicodeError as exc:
        raise OSError("not a host name") from exc
    shared = ipaddress.ip_network("100.64.0.0/10")
    ips = [ipaddress.ip_address(a) for a in found]
    return bool(ips) and all((ip.is_private and not ip.is_link_local and not ip.is_unspecified)
                             or (ip.version == 4 and ip in shared) for ip in ips)


class LocalLLM:
    def __init__(self, cfg: dict, log_path: str | Path | None = None):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.base = (cfg.get("url") or "").rstrip("/")
        self.external = bool(self.base)
        self.last_used = 0.0
        self.log_path = Path(log_path) if log_path else None
        self._key: str | None = None  # from llm.api_key_file, read on first use

    # -- settings ------------------------------------------------------------------
    @property
    def vision(self) -> bool:
        """Whether requests may carry images. `llm.vision` when set. Unset: the own server can when
        `llm.mmproj` is set, a shared one counts as text only (mmproj says nothing about it)."""
        v = self.cfg.get("vision")
        if v is None or v == "":
            return not self.external and bool(self.cfg.get("mmproj"))
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)

    @property
    def slot(self) -> int:
        """The shared server slot every request uses (`id_slot`); -1 = let the server choose."""
        try:
            return int(self.cfg.get("slot", -1))
        except (TypeError, ValueError):
            return -1

    def _headers(self) -> dict:
        path = (self.cfg.get("api_key_file") or "").strip() if self.external else ""
        if not path:
            return {"Authorization": f"Bearer {self._key}"} if self._key else {}
        if self._key is None:
            try:
                key = Path(path).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise LLMUnavailable(f"cannot read the file set in llm.api_key_file ({exc.__class__.__name__})") from None
            if not key:
                raise LLMUnavailable("the file set in llm.api_key_file is empty")
            self._key = key.splitlines()[0].strip()
        return {"Authorization": f"Bearer {self._key}"}

    @property
    def _verify(self) -> str | bool:
        """The CA certificate to trust for an https server of your own, else the usual ones."""
        return (self.cfg.get("ca_file") or "").strip() or True

    def _check_network(self) -> None:
        """Before every request to a server added in the app (`private_only`): its name must still
        lead to a private network, since DNS can change after it was added."""
        if not self.cfg.get("private_only"):
            return
        try:
            ok = on_private_network(urlsplit(self.base).hostname or "")
        except OSError:
            raise LLMUnavailable("no address found for the server") from None
        if not ok:
            raise LLMUnavailable("its address is not on your own network any more")

    def _get(self, path: str):
        import requests

        self._check_network()
        try:
            return requests.get(self.base + path, headers=self._headers(), timeout=5, verify=self._verify,
                                allow_redirects=False)
        except (requests.RequestException, OSError) as exc:
            raise LLMUnavailable(f"not reachable ({exc.__class__.__name__})") from None

    def away(self) -> str:
        """"" when the shared server answers and is ready, else why not. Does not wake a sleeping model."""
        try:
            r = self._get("/health")
            if r.status_code == 404:  # not llama.cpp
                r = self._get("/v1/models")
        except LLMUnavailable as exc:
            return str(exc)
        if r.status_code == 200:
            try:
                said = r.json()
            except ValueError:
                return ""
            # a gateway in front of the model is up before the model behind it is
            return "loading its model" if isinstance(said, dict) and said.get("upstream", "up") != "up" else ""
        return "loading its model" if r.status_code == 503 and "loading" in r.text.lower() else f"HTTP {r.status_code}"

    def models(self) -> list[str]:
        """The names of the models the server offers."""
        r = self._get("/v1/models")
        if r.status_code in (401, 403):
            raise LLMUnavailable("it needs a valid API key")
        try:
            if r.status_code != 200:
                raise ValueError
            return [str(m["id"]) for m in r.json()["data"]]
        except (ValueError, KeyError, TypeError):
            raise LLMUnavailable(f"no list of models at /v1/models (HTTP {r.status_code})") from None

    def _number(self, key: str) -> int | float:
        """A sampling setting as a number. A bad value is a settings error: wait, show it, keep the queue."""
        try:
            return int(self.cfg[key]) if key == "top_k" else float(self.cfg[key])
        except (TypeError, ValueError):
            raise LLMUnavailable(f"llm.{key} must be a number") from None

    def _clean(self, text: str) -> str:
        """Error text from the server, with the key taken out should it ever be echoed back."""
        return text.replace(self._key, "***") if self._key else text

    # -- server lifecycle (own server only) -------------------------------------
    def _start(self) -> None:
        import requests

        if self.external:  # a shared server is never replaced by a local one
            raise LLMUnavailable("llm.url is set, not starting a local llama-server")
        c = self.cfg
        binp, model = Path(c["server_bin"]), Path(c["model"])
        for p in (binp, model):
            if not p.exists():
                raise LLMUnavailable(f"missing {p}")
        free = free_vram_gb()
        if free is not None and free < float(c["min_free_vram_gb"]):
            raise LLMUnavailable(f"only {free:.1f} GB GPU memory free, need {c['min_free_vram_gb']}")
        port = _free_port()
        args = [str(binp), "-m", str(model), "--host", "127.0.0.1", "--port", str(port),
                "-c", str(c["ctx"]), "-ngl", str(c["gpu_layers"]), "-t", str(c["threads"]),
                "--jinja", "--no-webui", "--parallel", "1", *[str(a) for a in c.get("extra_args", [])]]
        args += ["--cache-ram", str(int(c.get("cache_ram_mb", 0))),
                 "--ctx-checkpoints", str(int(c.get("ctx_checkpoints", 0)))]
        if c.get("mmproj") and Path(c["mmproj"]).exists():
            args += ["--mmproj", str(c["mmproj"])]  # lets the model look at a still frame of the clip
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = f"{binp.resolve().parent}:{env.get('LD_LIBRARY_PATH', '')}".rstrip(":")
        out = open(self.log_path, "ab") if self.log_path else subprocess.DEVNULL  # noqa: SIM115
        t0 = time.time()
        self.proc = subprocess.Popen(args, env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        self.base = f"http://127.0.0.1:{port}"
        deadline = t0 + float(c["start_timeout_s"])
        while time.time() < deadline:
            if self.proc.poll() is not None:
                code = self.proc.returncode
                self.proc = None
                raise LLMUnavailable(f"llama-server exited with code {code} while loading")
            try:
                if requests.get(self.base + "/health", timeout=2).status_code == 200:
                    log.info("llama-server ready on localhost after %.0fs", time.time() - t0)
                    return
            except requests.RequestException:
                pass
            time.sleep(2)
        self.stop()
        raise LLMUnavailable("llama-server did not become ready in time")

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        log.info("llama-server stopped")
        self.proc = None

    def _exit_code(self) -> int | None:
        """The server's exit code if it has exited. A crash drops the connection a moment
        before the process is gone, so this waits briefly."""
        if self.proc is None:
            return None
        try:
            return self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            return None

    def maybe_unload(self) -> None:
        if self.proc is not None and time.time() - self.last_used > float(self.cfg["idle_unload_s"]):
            self.stop()

    @property
    def running(self) -> bool:
        return self.external or (self.proc is not None and self.proc.poll() is None)

    def busy(self) -> bool:
        """True while another slot of the shared server is working (GET /slots). False with the
        own server, or when /slots cannot be read: the request itself then shows what is wrong."""
        if not self.external:
            return False
        try:
            r = self._get("/slots")
            slots = r.json() if r.status_code == 200 else None
        except (ValueError, LLMUnavailable):
            return False
        if not isinstance(slots, list) or not slots:
            return False
        mine = self.slot % len(slots) if self.slot >= 0 else None  # the server wraps id_slot the same way
        return any(isinstance(s, dict) and s.get("is_processing") and s.get("id") != mine for s in slots)

    def _log_timings(self, data: dict, images: int) -> None:
        """One JSON line per answer in llm.log, so speed stays visible without a local server log."""
        timings = data.get("timings")
        if not self.log_path or not isinstance(timings, dict):
            return
        line = {"t": round(time.time(), 3), "kind": "timings",
                "model": data.get("model") or self.cfg.get("model_name", ""),
                "slot": self.slot if self.slot >= 0 else None, "images": images, "timings": timings}
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line) + "\n")
        except OSError as exc:
            log.debug("could not write llm.log: %s", exc)

    def _away(self, status: int, text: str) -> LLMUnavailable | None:
        """The error for an answer that means 'try again later' from a shared server, else None."""
        if status in (401, 403):
            self._key = None  # read the file again next time, in case the key was replaced
            if self.cfg.get("api_key_file"):
                return LLMUnavailable(f"API key rejected by the shared server (HTTP {status}). Check llm.api_key_file")
            return LLMUnavailable(f"the shared server needs an API key (HTTP {status}). Set llm.api_key_file")
        if status == 503 and "loading" in text.lower():
            return LLMUnavailable("the shared server is still loading its model (HTTP 503)")
        if status in AWAY_STATUS:
            return LLMUnavailable(f"the shared server {AWAY_STATUS[status]} (HTTP {status})")
        return None

    # -- requests ----------------------------------------------------------------
    def chat_json(self, system: str, user: str, schema: dict, images: list[str] | None = None,
                  temperature: float | None = None, max_tokens: int | None = None) -> dict:
        """One chat turn constrained to `schema`; returns the parsed JSON object."""
        import requests

        if not self.running:
            self._start()
        content: list | str = user
        if images:
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {"url": u}} for u in images]
        by_prompt = self.external and self.cfg.get("json_mode") == "object"
        if by_prompt:  # a server that takes no schema: ask for it in words, check the answer below
            system += "\n\nAnswer with one JSON object that follows this JSON schema, nothing else:\n" + json.dumps(schema)
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "temperature": float(self.cfg["temperature"] if temperature is None else temperature),
            "max_tokens": int(self.cfg["max_tokens"] if max_tokens is None else max_tokens),
            "response_format": {"type": "json_object"} if by_prompt else
                               {"type": "json_schema", "json_schema": {"name": "post", "schema": schema}},
            # Short creative output: no hidden reasoning pass (Qwen-style chat templates).
            "chat_template_kwargs": {"enable_thinking": False},
        }
        for key in SAMPLING_KEYS:
            if self.cfg.get(key) is not None:
                body[key] = self._number(key)
        if self.slot >= 0:
            body["id_slot"] = self.slot
        if self.external:
            body["model"] = self.cfg.get("model_name", "")
        if self.external:
            self._check_network()
        headers = self._headers()
        timeout = float(self.cfg["request_timeout_s"])
        try:
            r = requests.post(self.base + "/v1/chat/completions", json=body, headers=headers, timeout=timeout,
                              verify=self._verify, allow_redirects=False)
        except requests.RequestException as exc:
            if self.external:  # server down, restarting or overloaded: wait, the clip is not at fault
                if isinstance(exc, requests.Timeout):
                    raise LLMUnavailable(f"the shared server did not answer within {timeout:.0f} s") from None
                raise LLMUnavailable(f"the shared server is not reachable ({exc.__class__.__name__})") from None
            code = self._exit_code()
            self.stop()  # a stuck generation keeps the server busy; start fresh next time
            if code is not None:
                how = f"signal {-code}" if code < 0 else f"code {code}"
                raise LLMServerCrashed(f"llama-server crashed ({how}) during the request") from exc
            raise LLMRequestFailed(f"request failed: {exc}") from exc
        self.last_used = time.time()
        if r.status_code != 200:
            away = self._away(r.status_code, r.text) if self.external else None
            if away is not None:
                raise away
            raise LLMRequestFailed(self._clean(f"HTTP {r.status_code}: {r.text[:300]}"))
        try:
            data = r.json()
            text = data["choices"][0]["message"].get("content") or ""
            if not isinstance(text, str):
                raise TypeError("content is not text")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMRequestFailed(self._clean(f"unexpected answer: {r.text[:200]}")) from exc
        self._log_timings(data, len(images or []))
        try:
            out = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMRequestFailed(self._clean(f"model returned invalid JSON: {text[:200]}")) from exc
        if not isinstance(out, dict):  # every schema here is an object
            raise LLMRequestFailed(self._clean(f"model returned no JSON object: {text[:200]}"))
        if by_prompt and (wrong := mismatch(out, schema)):
            raise LLMRequestFailed(self._clean(f"the answer does not fit: {wrong}"))
        return out
