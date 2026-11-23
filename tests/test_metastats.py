"""Instagram and Facebook numbers read from Meta by the app (metastats.py), against a fake Graph
API: the read schedule, metric parsing, link matching, failures, and what is still asked by hand."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from streamclips import analytics, config, db, facebook, instagram, metastats

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("UTC")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

D = 86400.0
TOKEN = "PAGE-TOKEN-SECRET-789"


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


def metric(name, value):
    return {"name": name, "period": "lifetime", "values": [{"value": value}]}


class FakeGraph:
    def __init__(self):
        self.calls = []
        self.refuse_full = False
        self.fail = False
        self.social = {"COMMENT": 4, "SHARE": 9}
        self.media_pages = [[{"id": "M7", "permalink": "https://www.instagram.com/reel/OTHER1/"}],
                            [{"id": "M8", "permalink": "https://www.instagram.com/reel/HAND42/"}]]

    def request(self, method, url, headers=None, params=None, data=None, timeout=None):
        params = params or {}
        self.calls.append((method, url, dict(params)))
        if self.fail:
            raise ConnectionError(f"reset calling {url}?access_token={TOKEN}")
        if url.endswith("/insights"):
            if self.refuse_full and "reposts" in params["metric"]:
                return FakeResponse(400, {"error": {"message": "(#100) metric[5] must be one of ...", "code": 100}})
            vals = {"views": 1500, "likes": 120, "comments": 8, "shares": 30, "saved": 12, "reposts": 3,
                    "ig_reels_avg_watch_time": 7300}
            return FakeResponse(body={"data": [metric(m, vals[m]) for m in params["metric"].split(",")]})
        if url.endswith("/video_insights"):
            vals = {"fb_reels_total_plays": 2200, "blue_reels_play_count": 1900, "post_video_avg_time_watched": 5100,
                    "post_video_likes_by_reaction_type": {"REACTION_LIKE": 40, "REACTION_LOVE": 5},
                    "post_video_social_actions": self.social}
            return FakeResponse(body={"data": [metric(m, vals[m]) for m in params["metric"].split(",")]})
        if url.endswith("/IG9/media"):
            page = 1 if params.get("after") == "CUR1" else 0
            body = {"data": self.media_pages[page]}
            if page == 0:
                body["paging"] = {"cursors": {"after": "CUR1"}, "next": "https://graph.facebook.com/next"}
            return FakeResponse(body=body)
        if url.endswith("/V1") and "comments" in params.get("fields", ""):
            return FakeResponse(body={"comments": {"data": [], "summary": {"total_count": 6}}, "id": "V1"})
        return FakeResponse(404, {"error": {"message": "unexpected", "code": 100}})


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class MetaStatsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["run"]["timezone"] = "UTC"
        self.cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root))
        self.cfg["instagram"]["token_path"] = str(root / "meta.json")
        instagram.save_token(self.cfg["instagram"], {"page_token": TOKEN, "page_id": "P1", "ig_user_id": "IG9"})
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        self.now = time.time()
        self.g = FakeGraph()
        self.clients = {"instagram": instagram.Client(self.cfg["instagram"], None, self.g),
                        "facebook": facebook.Client(self.cfg, None, self.g)}

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def clip(self, cid, posted: dict, days_ago: float):
        at = self.now - days_ago * D
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,created_at,refined_start,refined_end) "
                          "VALUES(?,'kai','ready','short','/x',4.0,?,0,20)", (cid, at))
        posted = {k: dict(v, at=at) for k, v in posted.items()}
        self.conn.execute("INSERT INTO posts(candidate_id,login,status,status_by,status_at,caption,posted) "
                          "VALUES(?,'kai','posted','auto',?,'c',?)", (cid, at, json.dumps(posted)))

    def stats(self, cid):
        return [dict(r) for r in self.conn.execute("SELECT * FROM post_stats WHERE candidate_id=? ORDER BY t", (cid,))]

    def test_reads_on_the_schedule(self):
        self.clip("ig", {"instagram": {"state": "done", "id": "M1"}}, 1.5)
        self.clip("young", {"instagram": {"state": "done", "id": "M2"}}, 0.5)
        self.clip("old", {"instagram": {"state": "done", "id": "M3"}}, 45)
        self.clip("tt", {"done": {"by": "dorian"}}, 2)
        t = metastats.targets(self.conn, self.cfg, self.now)
        self.assertEqual([(x["id"], x["platform"], x["day"]) for x in t], [("ig", "instagram", 1.0)])
        self.assertTrue(metastats.step(self.conn, self.cfg, {}, self.clients, self.now))
        s = self.stats("ig")[0]
        self.assertEqual((s["source"], s["by"], s["views"], s["saves"], s["reposts"], s["avg_watch_s"]),
                         ("api", "meta", 1500, 12, 3, 7.3))
        self.assertEqual(metastats.targets(self.conn, self.cfg, self.now + 60), [])
        later = metastats.targets(self.conn, self.cfg, self.now + 2 * D)  # 3.5 days after posting
        self.assertEqual([(x["id"], x["day"]) for x in later], [("young", 1.0), ("ig", 3.0)])  # most overdue first
        self.cfg["analytics"]["meta_read_days"] = []
        self.assertEqual(metastats.targets(self.conn, self.cfg, self.now + 2 * D), [])

    def test_not_connected_reads_nothing(self):
        Path(self.cfg["instagram"]["token_path"]).unlink()
        self.clip("ig", {"instagram": {"state": "done", "id": "M1"}}, 1.5)
        self.assertEqual(metastats.platforms(self.cfg), [])
        self.assertFalse(metastats.step(self.conn, self.cfg, {}, None, self.now))

    def test_basic_metrics_when_the_full_list_is_refused(self):
        self.g.refuse_full = True
        self.clip("ig", {"instagram": {"state": "done", "id": "M1"}}, 1.5)
        metastats.step(self.conn, self.cfg, {}, self.clients, self.now)
        s = self.stats("ig")[0]
        self.assertEqual((s["views"], s["reposts"], s["avg_watch_s"]), (1500, None, None))

    def test_hand_posted_instagram_link_is_matched_once(self):
        self.clip("hand", {"instagram": {"url": "https://www.instagram.com/reel/HAND42/?igsh=abc", "by": "dorian"}}, 3.2)
        metastats.step(self.conn, self.cfg, {}, self.clients, self.now)
        self.assertEqual(self.stats("hand")[0]["views"], 1500)
        posted = json.loads(self.conn.execute("SELECT posted FROM posts WHERE candidate_id='hand'").fetchone()[0])
        self.assertEqual(posted["instagram"]["id"], "M8")
        self.assertEqual(sum(1 for c in self.g.calls if c[1].endswith("/media")), 2)  # second page had it
        self.assertTrue(any(c[1].endswith("/M8/insights") for c in self.g.calls))

    def test_facebook_reel_numbers(self):
        self.clip("fb", {"facebook": {"state": "done", "id": "V1"}}, 7.1)
        metastats.step(self.conn, self.cfg, {}, self.clients, self.now)
        s = self.stats("fb")[0]
        self.assertEqual((s["views"], s["likes"], s["comments"], s["shares"], s["avg_watch_s"]), (2200, 45, 4, 9, 5.1))
        self.assertEqual(metastats.fb_video_id("https://www.facebook.com/reel/1234567?s=x"), "1234567")
        self.assertEqual(metastats.fb_video_id("https://www.facebook.com/deadinchat/videos/987654/"), "987654")

    def test_facebook_one_number_for_comments_and_shares(self):
        self.g.social = 15
        self.clip("fb", {"facebook": {"state": "done", "id": "V1"}}, 1.2)
        metastats.step(self.conn, self.cfg, {}, self.clients, self.now)
        s = self.stats("fb")[0]
        self.assertEqual((s["comments"], s["shares"]), (6, 9))

    def test_a_failed_read_waits_and_keeps_the_token_out(self):
        self.g.fail = True
        self.clip("ig", {"instagram": {"state": "done", "id": "M1"}}, 1.5)
        st: dict = {}
        self.assertTrue(metastats.step(self.conn, self.cfg, st, self.clients, self.now))
        err = db.meta_get(self.conn, "meta_stats_error")
        self.assertEqual((err["candidate"], err["platform"]), ("ig", "instagram"))
        self.assertNotIn(TOKEN, err["error"])
        self.assertFalse(metastats.step(self.conn, self.cfg, st, self.clients, self.now + 60))  # backing off
        self.g.fail = False
        self.assertTrue(metastats.step(self.conn, self.cfg, st, self.clients, self.now + 7 * 3600))
        self.assertIsNone(db.meta_get(self.conn, "meta_stats_error"))
        self.assertEqual(len(self.stats("ig")), 1)

    def test_only_platforms_posted_by_hand_are_asked_for(self):
        self.cfg["analytics"].update(due_after_h=24, due_window_days=14)
        self.clip("auto_ig", {"instagram": {"state": "done", "id": "M1"}}, 3)
        self.clip("done_too", {"instagram": {"state": "done", "id": "M2"}, "done": {"by": "dorian"}}, 3)
        self.clip("tt_typed", {"done": {"by": "dorian"}}, 3)
        self.clip("ig_no_link", {"instagram": {"by": "dorian"}}, 3)
        analytics.save(self.conn, self.cfg, "tt_typed", [{"platform": "tiktok", "views": "900"}], "dorian", self.now)
        due = {d["id"]: d["platforms"] for d in analytics.due(self.conn, self.cfg, self.now)}
        self.assertEqual(due, {"done_too": [], "ig_no_link": ["instagram"]})
        Path(self.cfg["instagram"]["token_path"]).unlink()  # not connected: Instagram is asked for again
        due = {d["id"]: d["platforms"] for d in analytics.due(self.conn, self.cfg, self.now)}
        self.assertEqual(set(due), {"auto_ig", "done_too", "ig_no_link"})


if __name__ == "__main__":
    unittest.main()
