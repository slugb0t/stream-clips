"""Local language model client for post captions (llama.cpp's llama-server, OpenAI-compatible API).

With `llm.url` empty the client starts its own llama-server on a free localhost port when a
request comes in and stops it after `llm.idle_unload_s` without requests, so the model only
holds GPU memory while captions are being drafted. With `llm.url` set it talks to that server
(for example a shared one) and never starts or stops anything.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import time
from pathlib import Path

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


class LocalLLM:
    def __init__(self, cfg: dict, log_path: str | Path | None = None):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.base = cfg.get("url", "").rstrip("/")
        self.external = bool(self.base)
        self.last_used = 0.0
        self.log_path = Path(log_path) if log_path else None

    # -- server lifecycle (own server only) -------------------------------------
    def _start(self) -> None:
        import requests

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
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "temperature": float(self.cfg["temperature"] if temperature is None else temperature),
            "max_tokens": int(self.cfg["max_tokens"] if max_tokens is None else max_tokens),
            "response_format": {"type": "json_schema", "json_schema": {"name": "post", "schema": schema}},
            # Short creative output: no hidden reasoning pass (Qwen-style chat templates).
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if self.external:
            body["model"] = self.cfg.get("model_name", "")
        try:
            r = requests.post(self.base + "/v1/chat/completions", json=body, timeout=float(self.cfg["request_timeout_s"]))
        except requests.RequestException as exc:
            if self.external:
                raise LLMRequestFailed(f"request failed: {exc}") from exc
            code = self._exit_code()
            self.stop()  # a stuck generation keeps the server busy; start fresh next time
            if code is not None:
                how = f"signal {-code}" if code < 0 else f"code {code}"
                raise LLMServerCrashed(f"llama-server crashed ({how}) during the request") from exc
            raise LLMRequestFailed(f"request failed: {exc}") from exc
        self.last_used = time.time()
        if r.status_code != 200:
            raise LLMRequestFailed(f"HTTP {r.status_code}: {r.text[:300]}")
        text = r.json()["choices"][0]["message"].get("content") or ""
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMRequestFailed(f"model returned invalid JSON: {text[:200]}") from exc
