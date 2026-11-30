"""The Twitch login from the review site (twitch.SiteLogin) and the Client ID kept with the token:
a code to approve, the token stored once approved, declined and cancelled logins, and calls that use
the app the token was issued to."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import requests  # noqa: F401

    HAVE_REQUESTS = True
except ImportError:
    HAVE_REQUESTS = False


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.reason = status, body, "Bad Request" if status >= 400 else "OK"

    def json(self):
        return self._body


DEVICE = {"device_code": "dev-1", "user_code": "ABCD1234", "verification_uri": "https://www.twitch.tv/activate?device-code=ABCD1234",
          "expires_in": 1800, "interval": 5}
TOKEN = {"access_token": "acc", "refresh_token": "ref", "expires_in": 14000, "scope": ["user:read:chat"]}
CID = "abcdefghij0123456789abcdefghij"


@unittest.skipUnless(HAVE_REQUESTS, "requests not installed")
class SiteLoginTest(unittest.TestCase):
    def setUp(self):
        from streamclips import twitch

        self.twitch = twitch
        self.tmp = tempfile.TemporaryDirectory()
        self.token_path = str(Path(self.tmp.name) / "secrets" / "twitch_token.json")
        self.logins = []
        self.flow = twitch.SiteLogin(self.token_path, ["user:read:chat"], on_login=self.logins.append)
        self.flow.sleep = lambda s: None

    def tearDown(self):
        self.tmp.cleanup()

    def wait_done(self):
        t0 = time.time()
        while self.flow.status()["state"] == "pending" and time.time() - t0 < 5:
            time.sleep(0.01)
        return self.flow.status()

    def post(self, answers):
        """requests.post stand-in: /device answers DEVICE, /token takes the next of `answers`."""
        answers = list(answers)
        calls = []

        def fake(url, data=None, timeout=None):
            calls.append((url.rsplit("/", 1)[-1], dict(data)))
            if url.endswith("/device"):
                return Resp(200, DEVICE)
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

        return fake, calls

    def test_approved_login_stores_the_token_with_its_client_id(self):
        fake, calls = self.post([Resp(400, {"message": "authorization_pending"}),
                                 self.twitch.requests.ConnectionError("blip"),
                                 Resp(400, {"message": "slow_down"}),
                                 Resp(200, TOKEN)])
        who = {"data": [{"id": "42", "login": "owner"}]}
        with mock.patch.object(self.twitch.requests, "post", fake), \
                mock.patch.object(self.twitch, "helix_get", return_value=who) as hg:
            st = self.flow.start(CID)
            self.assertEqual((st["state"], st["user_code"], st["verification_uri"]),
                             ("pending", "ABCD1234", DEVICE["verification_uri"]))
            self.assertGreater(st["expires_in"], 1700)
            self.assertEqual(self.wait_done(), {"state": "ok", "user_login": "owner", "client_id": CID})
        self.assertEqual(hg.call_args[0][:2], (CID, "acc"))
        self.assertEqual([c[0] for c in calls], ["device", "token", "token", "token", "token"])
        self.assertEqual(calls[1][1]["device_code"], "dev-1")
        tok = json.loads(Path(self.token_path).read_text())
        self.assertEqual((tok["client_id"], tok["user_id"], tok["user_login"], tok["refresh_token"]),
                         (CID, "42", "owner", "ref"))
        self.assertEqual(len(self.logins), 1)

    def test_rejected_client_id_starts_nothing(self):
        def fake(url, data=None, timeout=None):
            return Resp(400, {"status": 400, "message": "invalid client"})

        with mock.patch.object(self.twitch.requests, "post", fake):
            with self.assertRaises(self.twitch.AuthError) as cm:
                self.flow.start(CID)
        self.assertIn("invalid client", str(cm.exception))
        self.assertEqual(self.flow.status(), {"state": "idle"})

    def test_declined_or_expired_code_says_start_again(self):
        fake, _ = self.post([Resp(400, {"message": "invalid device code"})])
        with mock.patch.object(self.twitch.requests, "post", fake):
            self.flow.start(CID)
            st = self.wait_done()
        self.assertEqual(st["state"], "error")
        self.assertIn("Start again", st["error"])
        self.assertFalse(Path(self.token_path).exists())
        self.assertEqual(self.logins, [])

    def test_cancel_drops_a_pending_login(self):
        gate = threading.Event()
        polled = threading.Event()

        def sleep(s):
            gate.wait(5)

        self.flow.sleep = sleep
        fake, calls = self.post([Resp(200, TOKEN)])

        def counting(url, data=None, timeout=None):
            if url.endswith("/token"):
                polled.set()
            return fake(url, data, timeout)

        with mock.patch.object(self.twitch.requests, "post", counting):
            self.flow.start(CID)
            self.assertEqual(self.flow.cancel(), {"state": "idle"})
            gate.set()
            time.sleep(0.2)
        self.assertFalse(polled.is_set())  # the thread saw the cancel before asking Twitch again
        self.assertEqual(self.flow.status(), {"state": "idle"})
        self.assertFalse(Path(self.token_path).exists())

    def test_calls_use_the_app_the_token_belongs_to(self):
        p = Path(self.token_path)
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 9999}))
        tp = self.twitch.TokenProvider("fromconfig", self.token_path)
        self.assertEqual(tp.client_id, "fromconfig")  # an older token file without one
        time.sleep(0.01)
        p.write_text(json.dumps({"access_token": "a", "refresh_token": "r", "expires_at": 1, "client_id": CID}))
        import os

        os.utime(p, (time.time() + 5, time.time() + 5))
        self.assertEqual(tp.client_id, CID)
        sent = []

        def fake(url, data=None, timeout=None):
            sent.append(dict(data))
            return Resp(200, TOKEN)

        with mock.patch.object(self.twitch.requests, "post", fake):
            tok = self.twitch.refresh("fromconfig", self.token_path)
        self.assertEqual(sent[0]["client_id"], CID)
        self.assertEqual(tok["client_id"], CID)  # kept across refreshes

    def test_no_token_message_points_at_the_site(self):
        tp = self.twitch.TokenProvider("x", self.token_path)
        with self.assertRaises(self.twitch.AuthError) as cm:
            tp.get()
        self.assertEqual(str(cm.exception), self.twitch.NO_TOKEN)
        self.assertIn("Today", self.twitch.NO_TOKEN)

    def test_login_client_id_prefers_clips_toml(self):
        from streamclips import config

        cfg = config.load("/nonexistent.toml")
        cfg["paths"]["token_file"] = self.token_path
        self.assertEqual(self.twitch.login_client_id(cfg), "")
        Path(self.token_path).parent.mkdir(parents=True)
        Path(self.token_path).write_text(json.dumps({"client_id": CID}))
        self.assertEqual(self.twitch.login_client_id(cfg), CID)
        cfg["twitch"]["client_id"] = "REPLACE_ME"
        self.assertEqual(self.twitch.login_client_id(cfg), CID)
        cfg["twitch"]["client_id"] = " real "
        self.assertEqual(self.twitch.login_client_id(cfg), "real")


if __name__ == "__main__":
    unittest.main()
