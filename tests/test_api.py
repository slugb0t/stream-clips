"""The app's JSON API (api.py): the Posts list and clip page with their place in the filtered list,
actions that say which clip comes next, the queue with bulk Done, streamer controls, pilot and
miss-check ratings, serving the built app, and the /classic link rewriting for the old pages."""

import tempfile
import time
import unittest
from pathlib import Path

from streamclips import config

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class ApiTest(unittest.TestCase):
    def setUp(self):
        from streamclips import api, web

        self.api, self.web = api, web
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        cfg = config.load("/nonexistent.toml")
        cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root), reports_root=str(root / "reports"),
                            token_file=str(root / "secrets" / "twitch_token.json"))
        cfg["run"]["timezone"] = "America/Los_Angeles"
        self.app = web.App(cfg)
        self.conn = self.app.conn()
        now = time.time()
        for i, (cid, login, status, score) in enumerate([("c1", "kai", "approved", 5.0), ("c2", "kai", "draft", 9.0),
                                                        ("c3", "speed", "draft", 7.0), ("c4", "kai", "draft", 6.0)]):
            d = root / "candidates" / cid
            d.mkdir(parents=True)
            for n in ("portrait.mp4", "portrait_clean.mp4", "snippet.mp4", "thumb.jpg"):
                (d / n).write_bytes(b"x" * 100)
            self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at) "
                              "VALUES(?,?,'ready','short',?,4.0,?,?)", (cid, login, str(d), now - i, now - i))
            self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_by,caption,hashtags,"
                              "options,score,llm_score,plan_day,slot) VALUES(?,?,?,?,?,'model','cap one','[\"#gta6\"]',"
                              "'[\"cap one\", \"cap two\"]',?,8,?,?)",
                              (cid, login, now, now, status, score, "2026-11-20" if status == "approved" else None,
                               "12:00" if status == "approved" else None))
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,desired_capture) VALUES('kai',1,1,0)")
        (root / "evals" / "e1").mkdir(parents=True)
        self.conn.execute("INSERT INTO eval_windows(id,login,t_start,created_at,dir) VALUES('e1','kai',?,?,?)",
                          (now - 600, now, str(root / "evals" / "e1")))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def get(self, path, **q):
        return self.api.route(self.app, "GET", path, {k: [v] for k, v in q.items()})

    def post(self, path, body):
        return self.api.route(self.app, "POST", path, {}, body)

    def test_posts_list_counts_follow_the_filters(self):
        code, out = self.get("/api/posts")
        self.assertEqual(code, 200)
        self.assertEqual([i["id"] for i in out["items"]], ["c2", "c3", "c4"])  # to review, best score first
        self.assertEqual((out["counts"]["review"], out["counts"]["approved"], out["counts"]["all"]), (3, 1, 4))
        self.assertEqual(out["logins"], ["kai", "speed"])
        _, kai = self.get("/api/posts", channel="kai")
        self.assertEqual((kai["counts"]["review"], [i["id"] for i in kai["items"]]), (2, ["c2", "c4"]))
        self.assertIn("signal", kai["items"][0])
        self.assertIn("caption", kai["items"][0])  # the older API fields stay

    def test_posts_list_has_the_streamers_avatars(self):
        self.conn.execute("INSERT INTO scout_users(login,image) VALUES('kai','https://img/kai.png'),('zed','https://img/zed.png'),"
                          "('speed','')")
        out = self.get("/api/posts")[1]
        self.assertEqual(out["avatars"], {"kai": "https://img/kai.png"})  # only who is in the list, and only real images

    def test_clip_page_knows_its_place_and_what_it_offers(self):
        code, out = self.get("/api/posts/c2", status="review", channel="kai")
        self.assertEqual(code, 200)
        self.assertEqual((out["nav"]["prev"], out["nav"]["next"], out["nav"]["pos"], out["nav"]["total"]), (None, "c4", 1, 2))
        self.assertEqual(out["options"], ["cap one", "cap two"])
        self.assertEqual(out["actions"], ["approve", "save", "reject", "regen", "feedback"])
        self.assertTrue(out["tags"]["good"] and out["tags"]["bad"])
        _, approved = self.get("/api/posts/c1")
        self.assertEqual(approved["actions"], ["save", "reject", "unplan", "done", "regen", "feedback"])
        self.assertEqual(self.get("/api/posts/nope")[0], 404)

    def test_approve_moves_on_to_the_next_clip_in_the_list(self):
        code, out = self.post("/api/posts/c2", {"action": "approve", "caption": "cap two", "draft": "cap one",
                                                "tag": ["funny"], "source": "owner",
                                                "filters": {"status": "review", "channel": "kai"}})
        self.assertEqual((code, out["ok"], out["next"]), (200, True, "c4"))
        self.assertEqual((out["post"]["status"], out["post"]["caption"]), ("approved", "cap two"))
        edit = self.conn.execute("SELECT before, after FROM post_feedback WHERE candidate_id='c2' AND kind='edit'").fetchone()
        self.assertEqual(tuple(edit), ("cap one", "cap two"))
        self.assertEqual(self.post("/api/posts/c2", {"action": "fly"})[0], 400)

    def test_queue_and_bulk_done(self):
        _, q = self.get("/api/queue")
        self.assertEqual([(d["day"], [i["id"] for i in d["items"]]) for d in q["days"]], [("2026-11-20", ["c1"])])
        self.assertIn("#gta6", q["days"][0]["items"][0]["text"])
        code, out = self.post("/api/queue/done", {"ids": ["c1", "c2"]})
        self.assertEqual([r["ok"] for r in out["results"]], [True, False])  # c2 is not approved
        self.assertEqual(self.get("/api/queue")[1]["days"], [])
        self.assertFalse((Path(self.tmp.name) / "candidates" / "c1" / "portrait.mp4").exists())

    def test_streamer_mode(self):
        _, s = self.get("/api/streamers")
        self.assertEqual([(x["login"], x["mode"]) for x in s["streamers"]], [("kai", "auto")])
        self.assertEqual(self.post("/api/streamers", {"action": "mode", "login": "kai", "mode": "favorite"})[0], 200)
        self.assertEqual(self.get("/api/streamers")[1]["streamers"][0]["mode"], "favorite")
        self.assertEqual(self.post("/api/streamers", {"action": "mode", "login": "kai", "mode": "sometimes"})[0], 400)

    def test_watch_list(self):
        from streamclips import db, watch

        names = {"100": "Grand Theft Auto VI", "200": "Minecraft"}

        class Helix:  # what the Twitch API answers
            def users(self, logins):
                return [{"id": "9", "login": "newbie", "display_name": "NewBie"}] if logins == ["newbie"] else []

            def channels(self, ids):
                return [{"broadcaster_id": i, "game_id": "200", "game_name": "Minecraft"} for i in ids]

            def streams(self, ids):
                return []

            def games_by_id(self, ids):
                return [{"id": i, "name": names[i]} for i in ids if i in names]

            def games_by_name(self, wanted):
                return [{"id": "200", "name": "Minecraft"}] if wanted == ["Minecraft"] else []

            def search_categories(self, q, first=10):
                return [{"id": "201", "name": "Minecraft Dungeons"}, {"id": "200", "name": "Minecraft"}]

        self.app._helix = Helix()
        db.meta_set(self.conn, "category", {"id": "100", "name": "Grand Theft Auto VI"})
        watch.seed_categories(self.conn, self.app.cfg)
        code, got = self.get("/api/twitch/user", login="twitch.tv/NewBie")
        self.assertEqual((code, got["ok"], got["login"], got["last_category"]["name"]), (200, True, "newbie", "Minecraft"))
        code, got = self.get("/api/twitch/user", login="ghost")
        self.assertEqual((code, got["ok"], got["error"]), (200, False, "No Twitch account named ghost"))
        code, got = self.get("/api/twitch/categories", q="Minecraft")
        self.assertEqual([c["id"] for c in got["categories"]], ["200", "201"])  # the exact name first
        self.assertEqual(self.get("/api/twitch/categories", q="m")[1], {"categories": []})
        code, got = self.post("/api/streamers", {"action": "add", "login": "newbie",
                                                 "categories": [{"id": "200"}, {"id": "100"}]})
        self.assertEqual((code, got["ok"]), (200, True), got)
        st = self.get("/api/streamers")[1]
        row = next(s for s in st["streamers"] if s["login"] == "newbie")
        self.assertEqual([c["name"] for c in row["categories"]], ["Minecraft", "Grand Theft Auto VI"])
        self.assertEqual(st["default_category"]["id"], "100")
        self.assertEqual({c["id"]: c["streamers"] for c in st["categories"]}, {"100": ["kai", "newbie"], "200": ["newbie"]})
        self.assertEqual(self.post("/api/categories/200", {"tag": "#MC"})[0], 200)
        self.assertEqual(self.post("/api/categories/999", {"tag": "#MC"})[0], 400)
        code, prev = self.get("/api/streamers/kai/removal")
        self.assertEqual((code, prev["clips"], prev["posts"], prev["rendering"]), (200, 3, 3, 0))
        self.assertEqual(self.post("/api/streamers", {"action": "remove", "login": "kai"})[0], 200)
        st = self.get("/api/streamers")[1]
        self.assertEqual([s["login"] for s in st["streamers"]], ["newbie"])
        self.assertEqual([r["login"] for r in st["removing"]], ["kai"])
        self.assertEqual(self.get("/api/streamers/kai/removal")[0], 404)
        self.assertEqual(self.get("/api/posts")[1]["items"][0]["login"], "speed")  # kai's drafts left at once

    def test_category_members_record_from_status_and_top_categories(self):
        from streamclips import api, control, db, watch

        class Helix:
            calls = 0
            fail = False

            def top_games(self, first=50):
                Helix.calls += 1
                if self.fail:
                    raise OSError("down")
                return [{"id": "509658", "name": "Just Chatting", "box_art_url": "https://x/509658-{width}x{height}.jpg"}]

        self.app._helix = Helix()
        api._top.clear()
        db.meta_set(self.conn, "category", {"id": "100", "name": "Grand Theft Auto VI"})
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled) VALUES('amy',2,1)")
        watch.seed_categories(self.conn, self.app.cfg)
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled) VALUES('bob',3,1)")  # no categories saved
        watch.ensure_category(self.conn, self.app.cfg, "509658", "Just Chatting")
        # who is recorded in a category
        code, got = self.post("/api/categories/509658", {"action": "add", "login": "kai"})
        self.assertEqual((code, got["ok"]), (200, True), got)
        self.assertEqual(self.post("/api/categories/509658", {"action": "add", "login": "bob"})[0], 200)
        self.assertEqual(watch.ids_by_login(self.conn)["bob"], {"100", "509658"})  # keeps the default one
        st = self.get("/api/streamers")[1]
        self.assertEqual({c["id"]: c["streamers"] for c in st["categories"]},
                         {"100": ["kai", "amy", "bob"], "509658": ["kai", "bob"]})
        self.assertEqual(self.post("/api/categories/100", {"action": "remove", "login": "kai"})[0], 200)
        code, got = self.post("/api/categories/509658", {"action": "remove", "login": "kai"})
        self.assertEqual((code, got["ok"]), (400, False))  # their last category stays
        self.assertEqual(self.post("/api/categories/509658", {"action": "add", "login": "ghost"})[0], 400)
        self.assertEqual(self.post("/api/categories/777", {"action": "add", "login": "amy"})[0], 400)  # not stored
        # the modes explain themselves
        self.assertEqual([m["label"] for m in st["modes"]], ["Auto", "Priority", "Off"])
        self.assertTrue(all(m["hint"] for m in st["modes"]))
        # Record from Status: amy is live in Just Chatting, which she is not recorded in
        self.conn.execute("UPDATE channels SET live=1, stream_id='s1', game_id='509658', game_name='Just Chatting', "
                          "state='other_category' WHERE login='amy'")
        ch = {c["login"]: c for c in self.get("/api/status")[1]["channels"]}
        self.assertEqual((ch["amy"]["label"], ch["amy"]["record"], ch["amy"]["categories"]),
                         ("Live in Just Chatting", True, ["Grand Theft Auto VI"]))
        self.assertFalse(ch["kai"]["record"])
        code, got = self.post("/api/streamers", {"action": "record", "login": "amy"})
        self.assertEqual((code, got["ok"]), (200, True), got)
        self.assertIn("Just Chatting added", got["message"])
        self.assertEqual(watch.ids_by_login(self.conn)["amy"], {"100", "509658"})
        self.assertEqual(control.load(self.conn)["amy"]["swap_in"], "s1")
        self.assertEqual(self.post("/api/streamers", {"action": "record", "login": "kai"})[0], 400)  # not live
        control.set_mode(self.conn, "amy", "never", "t")
        self.assertEqual(self.post("/api/streamers", {"action": "record", "login": "amy"})[0], 400)
        # Twitch's top categories, kept for half an hour; an older list beats an error
        code, got = self.get("/api/twitch/top")
        self.assertEqual((code, got["categories"][0]["box_art"]), (200, "https://x/509658-188x250.jpg"))
        self.get("/api/twitch/top")
        self.assertEqual(Helix.calls, 1)
        api._top["t"] -= api.TOP_TTL_S + 1
        self.app._helix.fail = True
        self.assertEqual(self.get("/api/twitch/top")[0], 200)
        api._top.clear()
        self.assertEqual(self.get("/api/twitch/top")[0], 502)

    def test_pilot_and_miss_check_ratings(self):
        code, out = self.post("/api/candidates/c3/review", {"verdict": "accept", "tags": ["funny"], "note": "lol",
                                                            "opened_at": time.time() - 5})
        self.assertEqual((code, out["candidate"]["reviews"][0]["tags"]), (200, ["funny"]))
        self.assertEqual(out["candidate"]["tags"]["ticked"], ["funny"])
        self.assertEqual(self.post("/api/candidates/c3/review", {"verdict": "great"})[0], 400)
        _, rv = self.get("/api/review")
        self.assertEqual({i["id"]: i["verdict"] for i in rv["items"]}["c3"], "accept")
        self.assertEqual(self.post("/api/eval/e1/review", {"verdict": "missed", "note": "a crash"})[0], 200)
        _, ev = self.get("/api/eval")
        self.assertEqual((ev["rated"], ev["items"][0]["verdict"]), (1, "missed"))

    def test_today_and_status_and_unknown(self):
        code, t = self.get("/api/today")
        self.assertEqual((code, t["counts"]["review"]), (200, 3))
        st = self.get("/api/status")[1]
        self.assertNotIn("events", st)  # they moved to /api/events
        self.assertEqual((st["slots"]["used"], st["slots"]["stops"], st["channels"][0]["name"]), (0, "", "kai"))
        code, ev = self.get("/api/events", routine="1")
        self.assertEqual(code, 200)
        self.assertTrue(ev["glossary"] and ev["groups"] and ev["outcomes"] and ev["routine"])
        self.assertIn("profile", self.get("/api/streamers")[1]["streamers"][0])
        self.assertEqual(self.get("/api/nothing")[0], 404)

    def test_setup_steps_twitch_app_and_login_then_streamers(self):
        import json as _json

        from streamclips import db, twitch

        s = self.get("/api/today")[1]["setup"]
        # The config default has no client ID: only the one watched streamer counts
        self.assertEqual((s["app"], s["login"], s["streamers"], s["done"]), (False, False, 1, False))
        self.assertEqual((s["client_id"], s["client_id_source"], s["login_flow"]), ("", "", {"state": "idle"}))
        self.app.cfg["twitch"]["client_id"] = "REPLACE_ME"  # the example file's placeholder
        self.assertFalse(self.get("/api/today")[1]["setup"]["app"])
        # A Client ID pasted on the site is kept with the token it logged in
        tok = Path(self.app.cfg["paths"]["token_file"])
        tok.parent.mkdir(parents=True)
        tok.write_text(_json.dumps({"access_token": "a", "expires_at": 1, "client_id": "pasted123"}))
        s = self.get("/api/today")[1]["setup"]
        self.assertEqual((s["app"], s["client_id"], s["client_id_source"]), (True, "pasted123", "saved"))
        # clips.toml wins when it has one
        self.app.cfg["twitch"]["client_id"] = "abc123"
        db.meta_set(self.conn, "auth_state", {"ok": False, "t": 1.0, "error": twitch.NO_TOKEN})
        s = self.get("/api/today")[1]["setup"]
        self.assertEqual((s["app"], s["login"], s["login_error"], s["done"], s["client_id"], s["client_id_source"]),
                         (True, False, None, False, "abc123", "config"))  # "no login yet" is the card's own text
        db.meta_set(self.conn, "auth_state", {"ok": False, "t": 1.0, "error": "refresh failed: 400 Invalid refresh token"})
        self.assertEqual(self.get("/api/today")[1]["setup"]["login_error"], "refresh failed: 400 Invalid refresh token")
        db.meta_set(self.conn, "auth_state", {"ok": True, "t": 2.0})
        s = self.get("/api/streamers")[1]["setup"]
        self.assertEqual((s["login"], s["login_error"], s["done"]), (True, None, True))
        self.conn.execute("UPDATE channels SET enabled=0")
        s = self.get("/api/today")[1]["setup"]
        self.assertEqual((s["streamers"], s["done"]), (0, False))

    def test_twitch_login_from_the_site_checks_the_client_id(self):
        from unittest import mock

        from streamclips import twitch

        started = []

        def start(client_id):
            if client_id == "rejected0000000000000000000000":
                raise twitch.AuthError("Twitch did not accept this Client ID (400 invalid client)")
            started.append(client_id)
            return {"state": "pending", "user_code": "ABCD1234", "verification_uri": "https://www.twitch.tv/activate",
                    "client_id": client_id, "expires_in": 1800}

        flow = self.app.login_flow()
        self.assertIs(flow, self.app.login_flow())  # one per site
        self.assertEqual(self.get("/api/twitch/login"), (200, {"state": "idle"}))
        with mock.patch.object(flow, "start", side_effect=start):
            self.assertEqual(self.post("/api/twitch/login", {"action": "nope"})[0], 400)
            code, out = self.post("/api/twitch/login", {"action": "start", "client_id": "  "})
            self.assertEqual((code, out["error"]), (400, "Paste your app's Client ID first."))
            code, out = self.post("/api/twitch/login", {"action": "start", "client_id": "https://dev.twitch.tv/console"})
            self.assertEqual(code, 400)
            self.assertIn("does not look like a Client ID", out["error"])
            code, out = self.post("/api/twitch/login", {"action": "start", "client_id": "rejected0000000000000000000000"})
            self.assertEqual(code, 400)
            self.assertIn("Public app", out["error"])
            # Spaces from the copy are dropped
            code, out = self.post("/api/twitch/login", {"action": "start", "client_id": " abcdefghij0123456789abcdefghij	"})
            self.assertEqual((code, out["user_code"], started), (200, "ABCD1234", ["abcdefghij0123456789abcdefghij"]))
            # With twitch.client_id in clips.toml, that one is used, whatever was pasted
            self.app.cfg["twitch"]["client_id"] = "fromconfig000000000000000000000"
            self.post("/api/twitch/login", {"action": "start", "client_id": "abcdefghij0123456789abcdefghij"})
            self.assertEqual(started[-1], "fromconfig000000000000000000000")
            with mock.patch.object(flow, "start", side_effect=twitch.AuthError("Twitch did not accept this Client ID (400 x)")):
                code, out = self.post("/api/twitch/login", {"action": "start"})
            self.assertEqual(code, 400)
            self.assertIn("twitch.client_id in", out["error"])
            with mock.patch.object(flow, "start", side_effect=OSError("down")):
                self.assertEqual(self.post("/api/twitch/login", {"action": "start"})[0], 502)
        self.assertEqual(self.post("/api/twitch/login", {"action": "cancel"}), (200, {"state": "idle"}))

    def test_reports_list_has_each_days_headline(self):
        import json as _json
        d = Path(self.app.reports_root) / "pilot-x"
        d.mkdir(parents=True)
        (d / "day-1.md").write_text("# Day 1")
        (d / "day-1.json").write_text(_json.dumps({
            "title": "Clip pilot x, day 1 of 7", "period": {"start": 1.0, "end": 2.0}, "generated_at": 3.0,
            "health_at_generation": {"ok": False, "problems": ["chat gap"]},
            "candidates": {"global": {"triggered": 10, "ready": 4, "accepted": 1, "rejected": 2}}}))
        (d / "notes.json").write_text("[1, 2]")  # not a report: no headline
        (d / "broken.json").write_text("{")
        items = {i["name"]: i for i in self.get("/api/reports")[1]["items"]}
        self.assertEqual(set(items), {"day-1.md", "day-1.json", "notes.json", "broken.json"})
        self.assertNotIn("summary", items["day-1.md"])
        self.assertEqual(items["day-1.json"]["summary"], {"title": "Clip pilot x, day 1 of 7", "start": 1.0, "end": 2.0,
                                                          "generated_at": 3.0, "ok": False, "problems": 1, "triggered": 10,
                                                          "ready": 4, "accepted": 1, "rejected": 2})
        self.assertIsNone(items["notes.json"]["summary"])
        self.assertIsNone(items["broken.json"]["summary"])
        self.assertEqual(items["day-1.json"]["url"], "/reports/pilot-x/day-1.json")

    def test_record_can_name_who_stops(self):
        from streamclips import control

        self.app.cfg["capture"]["max_recordings"] = 2
        for i, login in enumerate(["amy", "bob"]):
            self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,live,stream_id,desired_capture,state) "
                              "VALUES(?,?,1,1,?,1,'recording')", (login, i + 2, f"s-{login}"))
        self.conn.execute("UPDATE channels SET live=1, stream_id='s-kai', state='waiting_capacity' WHERE login='kai'")
        control.set_mode(self.conn, "amy", "favorite", "t")
        st = self.get("/api/status")[1]
        self.assertEqual((st["slots"]["used"], st["slots"]["recording"], st["slots"]["stops"]), (2, ["amy", "bob"], "bob"))
        self.assertTrue({c["login"]: c for c in st["channels"]}["amy"]["priority"])
        for bad in ("kai", "ghost"):
            self.assertEqual(self.post("/api/streamers", {"action": "record", "login": "kai", "out": bad})[0], 400)
        code, got = self.post("/api/streamers", {"action": "record", "login": "kai", "out": "amy"})
        self.assertEqual((code, got["ok"]), (200, True), got)
        self.assertIn("instead of amy", got["message"])
        prefs = control.load(self.conn)
        self.assertEqual((prefs["kai"]["swap_in"], prefs["amy"]["skip"]), ("s-kai", "s-amy"))
        # every recording picked by you: leaving it to the app stops no one
        control.record_now(self.conn, "bob", "t")
        self.assertEqual(self.get("/api/status")[1]["slots"]["stops"], "amy")
        control.record_now(self.conn, "amy", "t")
        self.assertEqual(self.get("/api/status")[1]["slots"]["stops"], "")

    def test_classic_pages_keep_their_links_inside_classic(self):
        page = ("<header><strong>Clips</strong><a href=\"/posts\">Posts</a><a href=\"/\">Status</a></header>"
                "<form method=post action='/p/c1'></form><a href=/posts?reset=1>x</a>"
                "<img src='/media/candidates/c1/thumb.jpg'><a href='/media/x.mp4?download=1'>d</a>"
                "<a href='/reports/2026/a.md'>r</a><a href='/reports'>all</a><a href='/classic/queue'>q</a>")
        out = self.web.classic_links(page)
        for want in ('href="/classic/posts"', 'href="/classic/"', "action='/classic/p/c1'", "href=/classic/posts?reset=1",
                     "src='/media/candidates/c1/thumb.jpg'", "href='/media/x.mp4?download=1'", "href='/reports/2026/a.md'",
                     "href='/classic/reports'", "href='/classic/queue'", '<a href="/">New app</a>'):
            self.assertIn(want, out)
        self.assertNotIn("/classic/classic", out)

    def test_app_files_and_routes(self):
        import io

        ui = Path(self.tmp.name) / "webui"
        (ui / "_nuxt").mkdir(parents=True)
        (ui / "index.html").write_text("<html>app</html>")
        (ui / "_nuxt" / "a.js").write_text("js")
        (ui / "favicon.svg").write_text("<svg/>")
        (Path(self.tmp.name) / "webui2").mkdir()
        (Path(self.tmp.name) / "webui2" / "x.txt").write_text("outside")
        self.app.webui = ui.resolve()

        class Stub(self.web.Handler):
            def __init__(s, path):
                s.path, s.headers, s.wfile, s.code, s.sent = path, {}, io.BytesIO(), None, {}

            def send_response(s, code, message=None):
                s.code = code

            def send_header(s, k, v):
                s.sent[k] = v

            def end_headers(s):
                pass

        Stub.app = self.app

        def get(path):
            h = Stub(path)
            h._app_file(path)
            return h.code, h.sent.get("Cache-Control"), h.wfile.getvalue()

        self.assertEqual(get("/posts"), (200, "no-store", b"<html>app</html>"))  # app routes get the app
        self.assertEqual(get("/p/kai-1-2"), (200, "no-store", b"<html>app</html>"))
        self.assertEqual(get("/"), (200, "no-store", b"<html>app</html>"))
        self.assertEqual(get("/_nuxt/a.js"), (200, "public, max-age=31536000, immutable", b"js"))
        self.assertEqual(get("/favicon.svg"), (200, "no-cache", b"<svg/>"))
        self.assertEqual(get("/_nuxt/gone.js")[0], 404)  # an old build's file: no HTML in its place
        self.assertEqual(get("/logo.png")[0], 404)
        self.assertEqual(get("/../webui2/x.txt")[2], b"<html>app</html>")  # never a file outside webui
        self.assertEqual(get("/%2e%2e/webui2/x.txt")[2], b"<html>app</html>")

    def test_results_save_delete_screenshot_and_pages(self):
        import base64

        code, out = self.post("/api/posts/c1/stats", {"action": "save", "entries": [{"platform": "tiktok", "views": "12.3K", "likes": "900"}]})
        self.assertEqual(code, 200, out)
        res = out["post"]["results"]
        self.assertEqual(res["latest"]["tiktok"]["views"], 12300)
        self.assertEqual([p["key"] for p in res["platforms"]], ["tiktok", "instagram", "facebook", "youtube"])
        self.assertEqual(len(out["post"]["posting"]), 4)
        self.assertEqual(out["post"]["status"], "posted")
        code, out = self.post("/api/posts/c1/stats", {"action": "delete", "id": res["history"][0]["id"]})
        self.assertEqual(code, 200, out)
        self.assertEqual(out["post"]["results"]["history"], [])
        self.assertEqual(self.post("/api/posts/c1/stats", {"action": "save", "entries": [{"platform": "tiktok"}]})[0], 400)
        jpeg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"x" * 50).decode()
        code, out = self.post("/api/posts/c1/stats/read", {"image": jpeg, "platform": "tiktok"})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["id"])
        self.assertEqual(self.post("/api/posts/c1/stats/read", {"image": "nope"})[0], 400)
        _, detail = self.get("/api/posts/c1")
        self.assertEqual([r["status"] for r in detail["results"]["reads"]], ["queued"])
        self.assertIsNone(self.get("/api/posts/c2")[1]["results"])  # a draft has no Results section
        code, page = self.get("/api/results", days="all")
        self.assertEqual(code, 200)
        self.assertEqual((page["steering"]["active"], page["steering"]["min"]), (False, 10))
        self.assertEqual(self.get("/api/results", days="7", platform="instagram")[1]["platform"], "instagram")
        self.assertIn("stats_due", self.get("/api/today")[1])

    def test_find_streamers_page_and_hiding(self):
        from streamclips import db

        now = time.time()
        db.meta_set(self.conn, "category", {"id": "1867279146", "name": "Grand Theft Auto VI"})
        self.conn.execute("INSERT INTO scout_runs(t, ok, n, recording, slots, interval_s) VALUES(?,1,2,0,3,600)", (now - 60,))
        for login, v in (("alpha", 900), ("kai", 4000)):
            self.conn.execute("INSERT INTO scout_samples(t, login, user_id, name, game_id, viewers, watched) "
                              "VALUES(?,?,?,?,'1867279146',?,?)", (now - 60, login, "id-" + login, login.title(), v, int(login == "kai")))
        st, out = self.get("/api/scout", days="3")
        self.assertEqual(st, 200)
        self.assertEqual(([s["login"] for s in out["suggestions"]], [w["login"] for w in out["watched"]], out["days"]),
                         (["alpha"], ["kai"], 3.0))
        self.assertTrue(out["early"] and not out["full"])
        self.assertEqual(out["suggestions"][0]["live"]["viewers"], 900)
        self.assertEqual(self.post("/api/scout", {"action": "hide", "login": "alpha"})[0], 200)
        self.assertEqual(self.get("/api/scout")[1]["suggestions"], [])
        self.assertEqual(self.post("/api/scout", {"action": "unhide", "login": "alpha"})[0], 200)
        self.assertEqual(self.post("/api/scout", {"action": "nope"})[0], 400)
        self.assertEqual(([c["label"] for c in out["scouted"]], out["category"], out["sweeping"]), (["GTA VI"], "1867279146", True))  # no clips fetched yet

    def test_find_streamers_categories(self):
        from streamclips import db

        class Helix:
            fail = False

            def games_by_id(self, ids):
                if self.fail:
                    raise ConnectionError("down")
                return [{"id": i, "name": "Just Chatting"} for i in ids if i == "509658"]

        db.meta_set(self.conn, "category", {"id": "1867279146", "name": "Grand Theft Auto VI"})
        self.app._helix = Helix()
        st, out = self.post("/api/scout", {"action": "categories", "categories": [{"id": "1867279146"}, {"id": "509658"}]})
        self.assertEqual((st, out["ok"]), (200, True), out)
        page = self.get("/api/scout", category="509658")[1]
        self.assertEqual(([c["id"] for c in page["scouted"]], page["category"], page["sweeping"], page["max_scouted"]),
                         (["1867279146", "509658"], "509658", True, 6))
        self.assertEqual(self.post("/api/scout", {"action": "categories", "categories": [{"id": "42"}]})[1]["ok"], False)
        self.app._helix.fail = True
        self.assertEqual(self.post("/api/scout", {"action": "categories", "categories": [{"id": "7"}]})[0], 502)
        # removing needs no Twitch: both are known already
        st, out = self.post("/api/scout", {"action": "categories", "categories": [{"id": "509658"}]})
        self.assertEqual((st, out["message"]), (200, "Stopped scouting Grand Theft Auto VI"))

    def test_post_bodies_are_capped(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer

        pw = Path(self.tmp.name) / "pw"
        pw.write_text("secret")
        self.app.cfg["paths"]["web_password_file"] = str(pw)
        app = self.web.App(self.app.cfg)

        class H(self.web.Handler):
            pass

        H.app = app
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        auth = "Basic " + __import__("base64").b64encode(f"{self.app.cfg['web']['user']}:secret".encode()).decode()

        def post(path, size):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            c.putrequest("POST", path)
            c.putheader("Authorization", auth)
            c.putheader("Content-Type", "application/json")
            c.putheader("Content-Length", str(size))
            c.endheaders()
            code = c.getresponse().status
            c.close()
            return code

        try:
            self.assertEqual(post("/api/posts/c1", 2_000_000), 413)
            self.assertEqual(post("/api/posts/c1/stats/read", 9_000_000), 413)
        finally:
            srv.shutdown()
            srv.server_close()


    def test_settings_page_away_times_style_notes_and_config(self):
        code, d = self.api.route(self.app, "GET", "/api/settings", {})
        self.assertEqual(code, 200)
        ap = d["autopost"]
        self.assertEqual((ap["mode"], ap["times"], ap["gap_min"], ap["max_per_day"]), ("off", ["12:00", "16:00", "19:00"], 120, 8))
        self.assertEqual(ap["plan_slots"], ["12:00", "16:00", "19:00", "21:30"])  # off: the usual ones
        titles = [g["title"] for g in d["config"]]
        self.assertEqual(titles[:2], ["Posting plan", "Publishing"])
        self.assertTrue(all(r["key"] and r["value"] for g in d["config"] for r in g["rows"]))
        # own times; always on, so Queue and Today show them
        code, r = self.api.route(self.app, "POST", "/api/autopost", {}, {
            "mode": "always", "per_day": 2, "pick_at": "08:00", "away_after_h": 24, "times": ["17:30", "10:00"],
            "platforms": ["instagram"]})
        self.assertEqual(code, 200, r)
        self.assertEqual(r["autopost"]["times"], ["10:00", "17:30"])
        self.assertEqual(self.api.route(self.app, "GET", "/api/queue", {})[1]["slots"], ["10:00", "17:30"])
        code, r = self.api.route(self.app, "POST", "/api/autopost", {}, {
            "mode": "always", "per_day": 2, "pick_at": "08:00", "times": ["10:00", "11:00"], "platforms": ["instagram"]})
        self.assertEqual(code, 400)
        self.assertIn("120 minutes", r["message"])
        # style notes: add, newest first, stop using one (kept, not deleted)
        for text in ("no emojis", "  shorter   please "):
            code, r = self.api.route(self.app, "POST", "/api/settings", {}, {"action": "style_add", "text": text})
            self.assertEqual(code, 200)
        items = r["style"]["items"]
        self.assertEqual([i["text"] for i in items], ["shorter please", "no emojis"])
        self.assertTrue(all(i["in_use"] for i in items))
        code, r = self.api.route(self.app, "POST", "/api/settings", {}, {"action": "style_off", "id": items[1]["id"]})
        self.assertEqual((code, [i["text"] for i in r["style"]["items"]]), (200, ["shorter please"]))
        self.assertEqual(self.conn.execute("SELECT kind FROM post_feedback WHERE text='no emojis'").fetchone()[0], "style_off")
        self.assertEqual(self.api.route(self.app, "POST", "/api/settings", {}, {"action": "style_off", "id": items[1]["id"]})[0], 404)
        self.assertEqual(self.api.route(self.app, "POST", "/api/settings", {}, {"action": "style_add", "text": " "})[0], 400)
        self.assertEqual(self.api.route(self.app, "POST", "/api/settings", {}, {"action": "style_add", "text": "x" * 301})[0], 400)

if __name__ == "__main__":
    unittest.main()
