"""The model server list: order, the owner's choice, adding and removing, and the switch between
containers that share a GPU (against fake servers and a fake Proxmox)."""

import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamclips import cli, config, db, models
from streamclips.llm import LLMRequestFailed, LLMUnavailable
from test_llm import HAVE_REQUESTS, FakeServer

SCHEMA = {"type": "object", "properties": {"rating": {"type": "integer", "minimum": 1, "maximum": 10},
                                           "captions": {"type": "array", "items": {"type": "string"}}},
          "required": ["captions", "rating"]}
PIC = ["data:image/jpeg;base64,AAAA"]


class FakePool:
    """Guests that start and stop like containers. Calls are kept in order."""

    def __init__(self, *running):
        self.on, self.calls = set(running), []

    def call(self, method, guest, what, data=None):
        self.calls.append((what, guest))
        if what == "start":
            self.on.add(guest)
        elif what == "shutdown":
            self.on.discard(guest)
        return {"status": "running" if guest in self.on else "stopped"}


@unittest.skipUnless(HAVE_REQUESTS, "needs requests")
class ModelsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"].update(state_db=str(root / "state.db"), token_file=str(root / "secrets" / "t.json"))
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        self.addCleanup(self.conn.close)
        db.init(self.conn)

    def server(self, health=200):
        s = FakeServer()
        self.addCleanup(s.close)
        s.routes["/health"] = (health, {"status": "ok"}, 0)
        s.routes["/v1/models"] = (200, {"data": [{"id": "m1"}, {"id": "m2"}]}, 0)
        return s

    def two(self):
        """Eyes (sees images, guest 1) before words (text only, guest 2)."""
        self.eyes, self.words = self.server(), self.server()
        self.cfg["llm"]["servers"] = [
            {"id": "eyes", "name": "Eyes", "url": self.eyes.url, "model_name": "eyes-1", "vision": True, "guest": 1},
            {"id": "words", "name": "Words", "url": self.words.url, "model_name": "words-1", "guest": 2, "json_mode": "object"}]
        self.cfg["llm"]["proxmox"].update(url="https://pve:8006", node="pve", token_file="/x")
        return models.ModelPool(self.conn, self.cfg)

    def asked(self, server):
        return [r for r in server.seen if r["path"] == "/v1/chat/completions"]

    # -- which one ---------------------------------------------------------------
    def test_without_a_list_the_own_server_is_used_as_before(self):
        got = models.servers(self.conn, self.cfg)
        self.assertEqual([(s["id"], s["source"]) for s in got], [("local", "own")])
        pool = models.ModelPool(self.conn, self.cfg)
        self.assertEqual((pool.external, pool.vision), (False, True))
        self.assertEqual(pool.pick().cfg, {k: v for k, v in self.cfg["llm"].items() if k not in ("servers", "proxmox")})

    def test_the_first_running_server_answers(self):
        pool = self.two()
        pool.chat_json("s", "u", SCHEMA)
        self.assertEqual((len(self.asked(self.eyes)), len(self.asked(self.words)), pool.model_name), (1, 0, "eyes-1"))
        self.eyes.routes["/health"] = (503, {"error": {"message": "Loading model"}}, 0)
        pool.probes.clear()
        pool.chat_json("s", "u", SCHEMA)
        self.assertEqual((len(self.asked(self.words)), pool.model_name, pool.vision), (1, "words-1", False))

    def test_images_never_go_to_a_text_only_server(self):
        pool = self.two()
        self.eyes.routes["/health"] = (503, {}, 0)
        with self.assertRaises(LLMUnavailable):
            pool.chat_json("s", "u", SCHEMA, images=PIC)
        models.choose(self.conn, self.cfg, "words", "test")
        self.eyes.routes["/health"] = (200, {}, 0)
        with self.assertRaises(LLMUnavailable):
            pool.chat_json("s", "u", SCHEMA, images=PIC)
        self.assertEqual(self.asked(self.words) + self.asked(self.eyes), [])

    def test_a_fixed_choice_is_not_replaced(self):
        pool = self.two()
        models.choose(self.conn, self.cfg, "words", "test")
        pool.chat_json("s", "u", SCHEMA)
        self.assertEqual((len(self.asked(self.eyes)), len(self.asked(self.words))), (0, 1))
        self.words.routes["/v1/chat/completions"] = (503, {}, 0)
        with self.assertRaises(LLMUnavailable):
            pool.chat_json("s", "u", SCHEMA)
        self.assertEqual(self.asked(self.eyes), [])

    def test_all_away_waits_and_keeps_images_wanted(self):
        pool = self.two()
        for s in (self.eyes, self.words):
            s.routes["/health"] = (500, {}, 0)
        self.assertTrue(pool.vision and pool.external)
        self.assertFalse(pool.busy())
        with self.assertRaises(LLMUnavailable):
            pool.chat_json("s", "u", SCHEMA)

    def test_a_gateway_whose_model_is_not_up_yet_is_loading(self):
        pool = self.two()
        self.eyes.routes["/health"] = (200, {"status": "ok", "upstream": "down"}, 0)
        pool.chat_json("s", "u", SCHEMA)
        self.assertEqual((len(self.asked(self.eyes)), len(self.asked(self.words))), (0, 1))
        self.eyes.routes["/health"] = (200, {"status": "ok", "upstream": "up"}, 0)
        self.assertEqual(pool.clients["eyes"][1].away(), "")

    def test_an_added_server_comes_before_the_built_in_one(self):
        s = self.server()
        models.add(self.conn, self.cfg, {"url": s.url, "name": "Box"}, "t")
        pool = models.ModelPool(self.conn, self.cfg)
        pool.chat_json("s", "u", SCHEMA)
        self.assertEqual(len(self.asked(s)), 1)
        s.routes["/health"] = (500, {}, 0)
        pool.probes.clear()
        self.assertFalse(pool.pick().external)  # away: the built-in one

    def test_a_name_that_moved_to_a_public_address_gets_nothing(self):
        s = self.server()
        models.add(self.conn, self.cfg, {"url": s.url, "name": "Box", "key": "k"}, "t")
        models.choose(self.conn, self.cfg, "box", "t")
        pool, before = models.ModelPool(self.conn, self.cfg), len(s.seen)
        moved = [(2, 1, 6, "", ("8.8.8.8", 0))]
        with mock.patch("streamclips.llm.socket.getaddrinfo", return_value=moved), self.assertRaises(LLMUnavailable):
            pool.chat_json("s", "u", SCHEMA)
        self.assertEqual(len(s.seen), before)

    def test_screenshot_reads_wait_for_the_model_that_can_see(self):
        from streamclips import analytics
        pool = self.two()
        self.eyes.routes["/health"] = (500, {}, 0)
        self.conn.execute("INSERT INTO stat_reads(status,created_at,path) VALUES('queued',?,'x.jpg')", (models.time.time(),))
        self.assertEqual((pool.vision, pool.could_see), (False, True))
        self.assertFalse(analytics.read_step(self.conn, self.cfg, pool, {}))
        self.assertEqual(self.conn.execute("SELECT status FROM stat_reads").fetchone()[0], "queued")
        models.choose(self.conn, self.cfg, "words", "t")  # only a text model: nothing to wait for
        analytics.read_step(self.conn, self.cfg, pool, {})
        self.assertEqual(self.conn.execute("SELECT status FROM stat_reads").fetchone()[0], "failed")

    def test_a_busy_server_is_waited_for(self):
        pool = self.two()
        self.eyes.routes["/v1/chat/completions"] = (429, {"error": "queue full"}, 0)
        with self.assertRaises(LLMUnavailable):
            pool.chat_json("s", "u", SCHEMA)

    def test_json_asked_for_in_words_is_checked(self):
        pool = self.two()
        models.choose(self.conn, self.cfg, "words", "test")
        pool.chat_json("s", "u", SCHEMA)
        body = self.asked(self.words)[0]["body"]
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertIn('"rating"', body["messages"][0]["content"])
        for bad in ({"captions": ["a"]}, {"captions": "a", "rating": 3}, {"captions": [1], "rating": 3},
                    {"captions": [], "rating": 11}, {"captions": [], "rating": True}):
            self.words.routes["/v1/chat/completions"] = (200, {"choices": [{"message": {"content": json.dumps(bad)}}]}, 0)
            with self.assertRaises(LLMRequestFailed, msg=bad):
                pool.chat_json("s", "u", SCHEMA)

    # -- the owner's list ----------------------------------------------------------
    def test_add_use_and_remove(self):
        s = self.server()
        code, res = models.handle(self.conn, self.cfg, {"action": "add", "url": s.url + "/v1/", "name": "My Box", "key": "k-secret",
                                                        "vision": True}, "test")
        self.assertEqual(code, 200, res)
        self.assertNotIn("k-secret", json.dumps(res) + "".join(str(tuple(r)) for r in self.conn.execute("SELECT * FROM meta"))
                         + "".join(str(tuple(r)) for r in self.conn.execute("SELECT * FROM events")))
        self.assertEqual([x["id"] for x in res["models"]["servers"]], ["my-box", "local"])
        self.assertEqual(s.seen[0]["headers"]["Authorization"], "Bearer k-secret")
        models.choose(self.conn, self.cfg, "my-box", "test")
        pool = models.ModelPool(self.conn, self.cfg)
        pool.chat_json("s", "u", SCHEMA, images=PIC)
        self.assertEqual((self.asked(s)[0]["body"]["model"], self.asked(s)[0]["headers"]["Authorization"]), ("m1", "Bearer k-secret"))
        key = models.key_dir(self.cfg) / "my-box.key"
        self.assertTrue(key.exists())
        models.remove(self.conn, self.cfg, "my-box", "test")
        self.assertFalse(key.exists())
        self.assertEqual(models.choice(self.conn, self.cfg), "auto")

    def test_add_refuses_what_it_should(self):
        s = self.server()
        ok = {"action": "add", "url": s.url}
        self.assertEqual(models.handle(self.conn, self.cfg, ok, "t")[0], 200)
        for bad in (ok, {**ok, "url": "http://[::1"}, {**ok, "url": "ftp://127.0.0.1"}, {**ok, "url": "http://u:p@127.0.0.1"}, {**ok, "url": "http://8.8.8.8"},
                    {**ok, "url": "http://169.254.169.254"}, {**ok, "url": "http://127.0.0.1:x"}, {**ok, "name": "auto"},
                    {**ok, "name": "x", "model": "m3"}, {**ok, "name": "x", "key": "a\nb"}, {**ok, "url": ""}):
            self.assertEqual(models.handle(self.conn, self.cfg, {"action": "add", **bad}, "t")[0], 400, bad)
        s.routes["/v1/models"] = (401, {}, 0)
        self.assertEqual(models.handle(self.conn, self.cfg, {**ok, "name": "y"}, "t")[0], 400)

    def test_file_servers_stay_and_unknown_ids_are_refused(self):
        self.two()
        for body in ({"action": "remove", "id": "eyes"}, {"action": "remove", "id": "../x"}, {"action": "choose", "id": "no"},
                     {"action": "switch", "id": "no"}, {"action": "nope"}):
            self.assertEqual(models.handle(self.conn, self.cfg, body, "t")[0], 400, body)

    def test_an_added_server_hidden_by_clips_toml_can_be_removed(self):
        s = self.server()
        models.add(self.conn, self.cfg, {"url": s.url, "name": "Eyes", "key": "k"}, "t")
        self.two()
        models.choose(self.conn, self.cfg, "eyes", "t")
        models.remove(self.conn, self.cfg, "eyes", "t")
        self.assertFalse((models.key_dir(self.cfg) / "eyes.key").exists())
        self.assertEqual((db.meta_get(self.conn, models.ADDED), models.choice(self.conn, self.cfg)), ([], "eyes"))

    # -- the switch ------------------------------------------------------------------
    def switch(self, fake, target="words"):
        with mock.patch.object(models.Proxmox, "call", side_effect=fake.call):
            st = models.begin_switch(self.conn, self.cfg, target, "test")
            return models.run_switch(self.conn, self.cfg, st, wait=lambda _s: None)

    def test_switch_stops_the_other_before_it_starts_the_new_one(self):
        self.two()
        fake = FakePool(1)
        self.assertEqual(self.switch(fake)["state"], "done")
        self.assertEqual([c for c in fake.calls if c[0] != "current"], [("shutdown", 1), ("start", 2)])
        self.assertEqual(models.switch_state(self.conn)["state"], "done")

    def test_the_new_one_is_not_started_when_the_other_does_not_stop(self):
        self.two()
        fake = FakePool(1)
        fake.on = type("Stuck", (set,), {"discard": lambda *_a: None})({1})
        with mock.patch.object(models.time, "time", side_effect=iter(range(0, 10**6, 20)).__next__):
            st = self.switch(fake)
        self.assertEqual(st["state"], "failed")
        self.assertNotIn(("start", 2), fake.calls)

    def test_a_failed_switch_goes_back_to_what_ran(self):
        self.two()
        self.words.routes["/health"] = (500, {}, 0)
        fake = FakePool(1)
        with mock.patch.object(models.time, "time", side_effect=iter(range(0, 10**6, 20)).__next__):
            st = self.switch(fake)
        self.assertEqual((st["state"], fake.on), ("failed", {1}))
        self.assertEqual([c for c in fake.calls if c[0] != "current"],
                         [("shutdown", 1), ("start", 2), ("shutdown", 2), ("start", 1)])
        self.assertIn("Started Eyes again", st["error"])

        self.assertEqual(models.choice(self.conn, self.cfg), "auto")

    def test_the_choice_moves_with_a_switch_and_comes_back_when_it_fails(self):
        self.two()
        models.choose(self.conn, self.cfg, "eyes", "t")
        self.assertEqual(self.switch(FakePool(1))["state"], "done")
        self.assertEqual(models.choice(self.conn, self.cfg), "words")
        self.eyes.routes["/health"] = (500, {}, 0)
        with mock.patch.object(models.time, "time", side_effect=iter(range(0, 10**6, 20)).__next__):
            self.assertEqual(self.switch(FakePool(2), "eyes")["state"], "failed")
        self.assertEqual(models.choice(self.conn, self.cfg), "words")

    def test_using_a_model_that_is_off_starts_it(self):
        self.two()
        fake, begun = FakePool(1), []
        with mock.patch.object(models.Proxmox, "call", side_effect=fake.call), \
                mock.patch.object(models, "switch_in_background", side_effect=lambda cfg, sid, by, pin=False: (
                    begun.append(models.begin_switch(self.conn, cfg, sid, by, pin)), begun[-1])[1]):
            code, res = models.handle(self.conn, self.cfg, {"action": "use", "id": "eyes"}, "t")  # runs already
            self.assertEqual((code, res["models"]["choice"], begun), (200, "eyes", []))
            models.choose(self.conn, self.cfg, "auto", "t")
            code, res = models.handle(self.conn, self.cfg, {"action": "use", "id": "words"}, "t")
            self.assertEqual((code, res["models"]["choice"], res["models"]["switch"]["state"]), (200, "words", "running"))
            self.assertNotIn("run", res["models"]["switch"])
            seen = []
            real = db.meta_set
            with mock.patch.object(models.db, "meta_set", side_effect=lambda c, k, v: (seen.append(v.get("stage")) if k == models.SWITCH else None, real(c, k, v))):
                st = models.run_switch(self.conn, self.cfg, begun[0], wait=lambda _s: None)
        self.assertEqual((st["state"], st["stops"], list(dict.fromkeys(seen))), ("done", ["Eyes"], ["stop", "start", "load"]))
        self.assertIn("words", db.meta_get(self.conn, models.SWITCH_TOOK))

    def test_a_replaced_switch_stops_touching_containers(self):
        self.two()
        fake = FakePool(1)
        with mock.patch.object(models.Proxmox, "call", side_effect=fake.call):
            old = models.begin_switch(self.conn, self.cfg, "words", "t")
            db.meta_set(self.conn, models.SWITCH, {**old, "beat": 1})
            new = models.begin_switch(self.conn, self.cfg, "eyes", "t")
            self.assertEqual(models.run_switch(self.conn, self.cfg, dict(old), wait=lambda _s: None)["state"], "failed")
        self.assertEqual([c for c in fake.calls if c[0] != "current"], [])
        self.assertEqual(db.meta_get(self.conn, models.SWITCH)["run"], new["run"])

    def test_one_switch_at_a_time_and_a_cut_off_one_can_be_repeated(self):
        self.two()
        models.begin_switch(self.conn, self.cfg, "words", "t")
        with self.assertRaises(models.ModelError):
            models.begin_switch(self.conn, self.cfg, "eyes", "t")
        st = db.meta_get(self.conn, models.SWITCH)
        db.meta_set(self.conn, models.SWITCH, {**st, "beat": st["beat"] - models.SWITCH_QUIET_S - 1})
        self.assertEqual(models.switch_state(self.conn)["state"], "failed")
        models.begin_switch(self.conn, self.cfg, "eyes", "t")

    def test_a_cut_off_switch_leaves_the_earlier_choice(self):
        self.two()
        models.choose(self.conn, self.cfg, "eyes", "t")
        st = models.begin_switch(self.conn, self.cfg, "words", "t")
        self.assertEqual(models.choice(self.conn, self.cfg), "words")
        db.meta_set(self.conn, models.SWITCH, {**st, "beat": 1})
        self.assertEqual(models.choice(self.conn, self.cfg), "eyes")

    def test_a_choice_made_during_a_switch_stays(self):
        self.two()
        for last in ("eyes", "words", "auto"):
            for health, end in ((200, "done"), (500, "failed")):
                self.words.routes["/health"] = (health, {}, 0)
                models.choose(self.conn, self.cfg, "eyes", "t")
                fake = FakePool(1)
                with mock.patch.object(models.Proxmox, "call", side_effect=fake.call):
                    st = models.begin_switch(self.conn, self.cfg, "words", "t")
                    models.choose(self.conn, self.cfg, "auto", "t")
                    models.choose(self.conn, self.cfg, last, "t")
                    with mock.patch.object(models.time, "time", side_effect=iter(range(int(st["at"]), 10**11, 20)).__next__):
                        st = models.run_switch(self.conn, self.cfg, st, wait=lambda _s: None)
                self.assertEqual((st["state"], models.choice(self.conn, self.cfg)), (end, last))

    def test_a_switch_that_cannot_run_is_not_left_running(self):
        self.two()
        with mock.patch.object(models.db, "connect", side_effect=OSError), self.assertRaises(OSError):
            models.switch_in_background(self.cfg, "words", "t")
        self.assertIsNone(models.switch_state(self.conn))
        with mock.patch.object(models.threading.Thread, "start", side_effect=RuntimeError), self.assertRaises(models.ModelError):
            models.switch_in_background(self.cfg, "words", "t", pin=True)
        self.assertEqual((models.switch_state(self.conn)["state"], models.choice(self.conn, self.cfg)), ("failed", "auto"))

    def test_a_switch_in_the_background_ends_with_its_choice(self):
        self.two()
        with mock.patch.object(models.Proxmox, "call", side_effect=FakePool(2).call):
            models.switch_in_background(self.cfg, "words", "t", pin=True)
            for t in [t for t in models.threading.enumerate() if t.name == "model-switch"]:
                t.join(20)
        self.assertEqual((models.switch_state(self.conn)["state"], db.meta_get(self.conn, models.CHOICE)), ("done", "words"))

    def test_use_on_the_command_line_works_while_proxmox_is_away(self):
        self.two()
        with mock.patch.object(models.Proxmox, "call", side_effect=models.ModelError("Proxmox is not reachable")), \
                mock.patch.object(cli.db, "connect", return_value=self.conn):
            self.assertEqual(cli.cmd_model(self.cfg, argparse.Namespace(model_cmd="use", id="words")), 0)
        self.assertEqual(models.choice(self.conn, self.cfg), "words")

    def test_the_view_tells_off_from_away_and_shows_no_secret_paths(self):
        self.two()
        self.words.routes["/health"] = (500, {}, 0)
        with mock.patch.object(models.Proxmox, "call", side_effect=FakePool(1).call):
            v = models.view(self.conn, self.cfg)
        self.assertEqual([(s["id"], s["state"], s["switchable"]) for s in v["servers"]], [("eyes", "ready", True), ("words", "off", True)])
        self.assertEqual(v["using"], "eyes")
        self.assertNotIn("file", {k for s in v["servers"] for k in s})


if __name__ == "__main__":
    unittest.main()
