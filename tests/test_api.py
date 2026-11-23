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
        cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root), reports_root=str(root / "reports"))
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
                                                "tag": ["funny"], "source": "dorian",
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
        self.assertIn("events", self.get("/api/status")[1])
        self.assertEqual(self.get("/api/nothing")[0], 404)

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
        now = time.time()
        self.conn.execute("INSERT INTO scout_runs(t, ok, n, recording, slots, interval_s) VALUES(?,1,2,0,3,600)", (now - 60,))
        for login, v in (("alpha", 900), ("kai", 4000)):
            self.conn.execute("INSERT INTO scout_samples(t, login, user_id, name, game_id, viewers, watched) "
                              "VALUES(?,?,?,?,'g',?,?)", (now - 60, login, "id-" + login, login.title(), v, int(login == "kai")))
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


if __name__ == "__main__":
    unittest.main()
