"""Caption model client against a fake shared llama.cpp server: API key, slot, sampling, busy
check, timings line, and waiting (not failing) while the server is away."""

import json
import logging
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from streamclips import config
from streamclips.llm import LLMRequestFailed, LLMUnavailable, LocalLLM

try:
    import requests  # noqa: F401

    HAVE_REQUESTS = True
except ImportError:
    HAVE_REQUESTS = False

KEY = "test-key-7f3a9c"
ANSWER = {
    "choices": [{"message": {"role": "assistant", "content": json.dumps({"captions": ["hi"], "rating": 7})}}],
    "model": "shared-model",
    "timings": {"cache_n": 0, "prompt_n": 2400, "prompt_ms": 900.5, "predicted_n": 110, "predicted_ms": 1500.2,
                "predicted_per_second": 73.3},
}
# GET /slots as llama.cpp b13559 answers it (server_slot::to_json), trimmed
SLOTS = [{"id": 0, "n_ctx": 131072, "speculative": False, "is_processing": True, "id_task": 41},
         {"id": 1, "n_ctx": 131072, "speculative": False, "is_processing": False, "id_task": 12}]
LOADING = {"error": {"code": 503, "message": "Loading model", "type": "unavailable_error"}}
BAD_KEY = {"error": {"code": 401, "message": "Invalid API Key", "type": "authentication_error"}}


class FakeServer:
    """llama-server stand-in on a free localhost port. routes: path -> (status, body, delay_s);
    a callable body gets the request dict."""

    def __init__(self):
        self.routes: dict = {"/v1/chat/completions": (200, ANSWER, 0), "/slots": (200, SLOTS, 0)}
        self.seen: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                req = {"method": self.command, "path": self.path, "headers": dict(self.headers),
                       "body": json.loads(raw) if raw else None}
                outer.seen.append(req)
                status, body, delay = outer.routes.get(self.path, (404, {"error": "not found"}, 0))
                if delay:
                    time.sleep(delay)
                if callable(body):
                    body = body(req)
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:  # the client gave up (timeout test)
                    pass

            do_GET = do_POST = _answer

            def log_message(self, *_a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def chats(self) -> list[dict]:
        return [r for r in self.seen if r["path"] == "/v1/chat/completions"]


@unittest.skipUnless(HAVE_REQUESTS, "requests is not installed")
class SharedServerTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.addCleanup(self.server.close)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)
        self.key_file = self.tmp / "llm_api_key"
        self.key_file.write_text(KEY + "\n", encoding="utf-8")
        self.log_path = self.tmp / "llm.log"
        self.records: list[str] = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = lambda rec: self.records.append(rec.getMessage())
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        old = logging.getLogger("clips.llm").level
        logging.getLogger("clips.llm").setLevel(logging.DEBUG)
        self.addCleanup(logging.getLogger("clips.llm").setLevel, old)

    def llm(self, **over) -> LocalLLM:
        cfg = dict(config.load("/nonexistent.toml")["llm"], url=self.server.url, api_key_file=str(self.key_file),
                   model_name="shared-model", request_timeout_s=5)
        cfg.update(over)
        return LocalLLM(cfg, self.log_path)

    def assert_key_hidden(self, *texts):
        log_text = self.log_path.read_text(encoding="utf-8") if self.log_path.exists() else ""
        for t in (*texts, *self.records, log_text):
            self.assertNotIn(KEY, t)

    def test_key_from_the_file_goes_as_a_bearer_header(self):
        out = self.llm().chat_json("s", "u", {"type": "object"})
        self.assertEqual(out["rating"], 7)
        req = self.server.chats()[0]
        self.assertEqual(req["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(req["body"]["model"], "shared-model")
        for key in ("id_slot", "top_p", "top_k", "presence_penalty"):
            self.assertNotIn(key, req["body"])  # unset: the server decides
        self.assert_key_hidden()

    def test_slot_and_sampling_are_sent_when_set(self):
        self.llm(slot=1, top_p=0.8, top_k=20, presence_penalty=1.5).chat_json("s", "u", {"type": "object"})
        body = self.server.chats()[0]["body"]
        self.assertEqual(body["id_slot"], 1)
        self.assertEqual((body["top_p"], body["top_k"], body["presence_penalty"]), (0.8, 20, 1.5))
        self.assertIsInstance(body["top_k"], int)

    def test_no_key_file_sends_no_header(self):
        self.llm(api_key_file="").chat_json("s", "u", {"type": "object"})
        self.assertNotIn("Authorization", self.server.chats()[0]["headers"])

    def test_remote_mode_never_starts_llama_server(self):
        self.server.close()  # nothing listens any more
        llm = self.llm()
        with mock.patch("subprocess.Popen", side_effect=AssertionError("llama-server started")) as popen:
            with self.assertRaises(LLMUnavailable):
                llm.chat_json("s", "u", {"type": "object"})
            with self.assertRaises(LLMUnavailable):
                llm._start()
            llm.maybe_unload()
            llm.stop()
        popen.assert_not_called()

    def test_connection_refused_means_wait_not_a_failed_clip(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]  # closed again before the request: refused
        with self.assertRaises(LLMUnavailable) as ctx:
            self.llm(url=f"http://127.0.0.1:{port}").chat_json("s", "u", {"type": "object"})
        self.assertNotIsInstance(ctx.exception, LLMRequestFailed)
        self.assertIn("not reachable", str(ctx.exception))
        self.assert_key_hidden(str(ctx.exception))

    def test_loading_server_means_wait(self):
        self.server.routes["/v1/chat/completions"] = (503, LOADING, 0)
        with self.assertRaises(LLMUnavailable) as ctx:
            self.llm().chat_json("s", "u", {"type": "object"})
        self.assertNotIsInstance(ctx.exception, LLMRequestFailed)
        self.assertIn("loading", str(ctx.exception))

    def test_timeout_means_wait(self):
        self.server.routes["/v1/chat/completions"] = (200, ANSWER, 1.0)
        with self.assertRaises(LLMUnavailable) as ctx:
            self.llm(request_timeout_s=0.2).chat_json("s", "u", {"type": "object"})
        self.assertNotIsInstance(ctx.exception, LLMRequestFailed)
        self.assertIn("did not answer", str(ctx.exception))

    def test_rejected_key_gives_a_clear_error_and_the_file_is_read_again(self):
        self.server.routes["/v1/chat/completions"] = (403, BAD_KEY, 0)
        with self.assertRaisesRegex(LLMUnavailable, "API key rejected.*403"):
            self.llm().chat_json("s", "u", {"type": "object"})
        self.server.routes["/v1/chat/completions"] = (401, BAD_KEY, 0)
        llm = self.llm()
        with self.assertRaises(LLMUnavailable) as ctx:
            llm.chat_json("s", "u", {"type": "object"})
        self.assertNotIsInstance(ctx.exception, LLMRequestFailed)
        self.assertIn("API key rejected", str(ctx.exception))
        self.assert_key_hidden(str(ctx.exception))
        # the owner puts the right key in place: no restart needed
        self.key_file.write_text("new-key-1b2c\n", encoding="utf-8")
        self.server.routes["/v1/chat/completions"] = (200, ANSWER, 0)
        llm.chat_json("s", "u", {"type": "object"})
        self.assertEqual(self.server.chats()[-1]["headers"]["Authorization"], "Bearer new-key-1b2c")

    def test_missing_key_file_waits_without_asking_the_server(self):
        self.key_file.unlink()
        with self.assertRaises(LLMUnavailable) as ctx:
            self.llm().chat_json("s", "u", {"type": "object"})
        self.assertIn("api_key_file", str(ctx.exception))
        self.assertNotIn(str(self.key_file), str(ctx.exception))  # shown on the Settings page
        self.assertEqual(self.server.chats(), [])

    def test_other_errors_fail_the_request_without_the_key(self):
        def echo(req):  # a server that repeats the header back in its error
            return {"error": {"message": f"bad request, got {req['headers'].get('Authorization')}"}}

        self.server.routes["/v1/chat/completions"] = (400, echo, 0)
        with self.assertRaises(LLMRequestFailed) as ctx:
            self.llm().chat_json("s", "u", {"type": "object"})
        self.assertIn("HTTP 400", str(ctx.exception))
        self.assert_key_hidden(str(ctx.exception))

    def answer(self, content):
        return {"choices": [{"message": {"role": "assistant", "content": content}}]}

    def test_odd_answers_fail_the_request_without_the_key(self):
        cases = {"content is not text": [{"type": "text", "text": "{}"}],
                 "no JSON object": json.dumps(["a list"]),
                 "invalid JSON": f"not json, but the key {KEY}"}
        for what, content in cases.items():
            with self.subTest(what):
                self.server.routes["/v1/chat/completions"] = (200, self.answer(content), 0)
                with self.assertRaises(LLMRequestFailed) as ctx:
                    self.llm().chat_json("s", "u", {"type": "object"})
                self.assert_key_hidden(str(ctx.exception))

    def test_a_bad_sampling_setting_waits_without_asking_the_server(self):
        with self.assertRaises(LLMUnavailable) as ctx:
            self.llm(top_p="high").chat_json("s", "u", {"type": "object"})
        self.assertIs(type(ctx.exception), LLMUnavailable)
        self.assertIn("llm.top_p must be a number", str(ctx.exception))
        self.assertEqual(self.server.chats(), [])

    def test_busy_reads_slots(self):
        llm = self.llm(slot=1)
        self.assertTrue(llm.busy())  # slot 0 (someone else) is working
        req = [r for r in self.server.seen if r["path"] == "/slots"][0]
        self.assertEqual(req["headers"]["Authorization"], f"Bearer {KEY}")
        only_mine = [dict(SLOTS[0], is_processing=False), dict(SLOTS[1], is_processing=True)]
        self.server.routes["/slots"] = (200, only_mine, 0)
        self.assertFalse(llm.busy())  # only its own slot is working
        self.assertTrue(self.llm().busy())  # no slot pinned: any working slot counts
        self.server.routes["/slots"] = (501, {"error": {"code": 501, "type": "not_supported_error"}}, 0)
        self.assertFalse(llm.busy())  # started with --no-slots: never holds drafts back
        self.server.routes["/slots"] = (401, BAD_KEY, 0)
        self.assertFalse(llm.busy())
        self.assert_key_hidden()

    def test_busy_is_false_for_the_own_server(self):
        llm = LocalLLM(config.load("/nonexistent.toml")["llm"])
        with mock.patch("requests.get", side_effect=AssertionError("asked a server")):
            self.assertFalse(llm.busy())

    def test_timings_go_to_llm_log_as_one_json_line(self):
        self.llm(slot=1).chat_json("s", "u", {"type": "object"}, images=["data:image/jpeg;base64,AAAA"])
        lines = self.log_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        line = json.loads(lines[0])
        self.assertEqual((line["kind"], line["model"], line["slot"], line["images"]), ("timings", "shared-model", 1, 1))
        self.assertEqual(line["timings"]["prompt_n"], 2400)
        self.assert_key_hidden()


class SettingsTest(unittest.TestCase):
    def test_new_llm_settings_and_defaults(self):
        c = config.load("/nonexistent.toml")["llm"]
        self.assertEqual((c["url"], c["api_key_file"], c["slot"], c["defer_max_min"]), ("", "", -1, 60))
        for key in ("vision", "top_p", "top_k", "presence_penalty"):
            self.assertIsNone(c[key])
        self.assertFalse(LocalLLM(c).external)

    def test_vision_switch(self):
        base = config.load("/nonexistent.toml")["llm"]
        self.assertTrue(LocalLLM(dict(base, mmproj="/m/mmproj.gguf")).vision)  # unset: follows mmproj
        self.assertFalse(LocalLLM(dict(base, mmproj="")).vision)
        self.assertTrue(LocalLLM(dict(base, mmproj="", url="http://x", vision=True)).vision)  # shared server
        self.assertFalse(LocalLLM(dict(base, vision=False)).vision)
        # unset with a shared server: the local mmproj path says nothing about it
        self.assertFalse(LocalLLM(dict(base, mmproj="/m/mmproj.gguf", url="http://x")).vision)


if __name__ == "__main__":
    unittest.main()
