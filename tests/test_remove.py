"""Removing a streamer: refused while configured; their clips, posts, recordings and chat go,
database rows stay for history, and their judgments leave the taste signal."""

import tempfile
import time
import unittest
from pathlib import Path

from streamclips import cleanup, config, db, taste


class RemoveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"].update(state_db=str(self.root / "state.db"), media_root=str(self.root))
        self.cfg["channels"] = [{"login": "kai"}]
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        now = time.time()
        for login, cid, st, post in (("peanut", "p1", "ready", "draft"), ("peanut", "p2", "ready", "approved"),
                                     ("peanut", "p3", "ready", "rejected"), ("peanut", "p4", "processing", None),
                                     ("kai", "k1", "ready", "rejected")):
            d = self.root / "candidates" / "2026-11-20" / cid
            d.mkdir(parents=True)
            (d / "portrait.mp4").write_bytes(b"x" * 100)
            self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,created_at) VALUES(?,?,?,'short',?,?)",
                              (cid, login, st, str(d), now))
            if post:
                self.conn.execute("INSERT INTO posts(candidate_id,login,status,status_at,status_by) VALUES(?,?,?,?,'web')",
                                  (cid, login, post, now))
        for sub in ("raw", "chat", "layouts"):
            (self.root / sub / "peanut").mkdir(parents=True)
            (self.root / sub / "peanut" / "f").write_bytes(b"y" * 50)
            (self.root / sub / "kai").mkdir(parents=True)
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,desired_capture) VALUES('peanut',1,1,1)")
        self.conn.execute("INSERT INTO chunks(login,path,deleted) VALUES('peanut','/nowhere',0)")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_refused_while_watched(self):
        with self.assertRaises(ValueError):
            cleanup.remove_streamer(self.conn, self.cfg, "Peanut")

    def test_removes_everything_but_history(self):
        self.conn.execute("UPDATE channels SET enabled=0 WHERE login='peanut'")  # taken off the watch list
        self.assertEqual(set(taste.labeled(self.conn)), {"p2", "p3", "k1"})
        dry = cleanup.remove_streamer(self.conn, self.cfg, "peanut", dry_run=True)
        self.assertEqual((dry["clips"], dry["posts"], dry["in_progress"]), (3, 2, 1))
        self.assertTrue((self.root / "raw" / "peanut").exists())  # a dry run deletes nothing
        st = cleanup.remove_streamer(self.conn, self.cfg, "Peanut")
        self.assertEqual((st["clips"], st["posts"], st["in_progress"]), (3, 2, 1))
        status = dict(self.conn.execute("SELECT id, status FROM candidates").fetchall())
        self.assertEqual(status, {"p1": "removed", "p2": "removed", "p3": "removed", "p4": "processing", "k1": "ready"})
        posts = dict(self.conn.execute("SELECT candidate_id, status FROM posts").fetchall())
        self.assertEqual(posts, {"p1": "removed", "p2": "removed", "p3": "rejected", "k1": "rejected"})
        for sub in ("raw", "chat", "layouts"):
            self.assertFalse((self.root / sub / "peanut").exists())
            self.assertTrue((self.root / sub / "kai").exists())
        self.assertFalse((self.root / "candidates" / "2026-11-20" / "p1").exists())
        self.assertTrue((self.root / "candidates" / "2026-11-20" / "k1").exists())
        self.assertTrue((self.root / "candidates" / "2026-11-20" / "p4").exists())  # still rendering
        self.assertEqual(self.conn.execute("SELECT enabled, desired_capture FROM channels WHERE login='peanut'").fetchone()[:],
                         (0, 0))
        self.assertEqual(self.conn.execute("SELECT deleted FROM chunks").fetchone()[0], 1)
        self.assertEqual(set(taste.labeled(self.conn)), {"k1"})  # their judgments leave the taste signal
        self.assertEqual(cleanup.remove_streamer(self.conn, self.cfg, "peanut")["clips"], 0)  # again: nothing left


if __name__ == "__main__":
    unittest.main()
