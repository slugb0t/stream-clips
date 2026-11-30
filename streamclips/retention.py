"""Raw-video retention: age limit plus quota, never deleting media a pending candidate needs."""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
from pathlib import Path

from . import db
from .config import Config


def _protected(conn, cfg: Config) -> list[tuple[str, str, float, float]]:
    c = cfg["clip"]
    pad0 = float(c["snippet_pad_before_s"]) + 10
    pad1 = float(c["snippet_pad_after_s"]) + 10
    rows = conn.execute("SELECT login, stream_id, src_start, src_end FROM candidates WHERE status IN ('detected','media_ready')")
    out = [(r["login"], r["stream_id"], r["src_start"] - pad0, r["src_end"] + pad1) for r in rows]
    # The newest 8 hours stay available for the 4-hourly miss-check sampling.
    cutoff = time.time() - 8 * 3600
    out += [(r["login"], r["stream_id"], cutoff, float("inf"))
            for r in conn.execute("SELECT DISTINCT login, stream_id FROM chunks WHERE deleted=0 AND pdt_end>?", (cutoff,))]
    return out


def _is_protected(ch, prot) -> bool:
    return any(ch["login"] == l and ch["stream_id"] == s and ch["pdt_end"] > a and ch["pdt_start"] < b for l, s, a, b in prot)


def _delete(conn, ch) -> int:
    for p in (ch["path"], ch["manifest"]):
        try:
            os.unlink(p)
        except FileNotFoundError:
            pass
    conn.execute("UPDATE chunks SET deleted=1, deleted_at=? WHERE id=?", (time.time(), ch["id"]))
    return ch["bytes"] or 0


def _dir_size(p: Path) -> int:
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def enforce(cfg: Config, dry_run: bool = False) -> dict:
    conn = db.connect(cfg["paths"]["state_db"])
    db.init(conn)
    from . import server_config
    cfg = server_config.effective(conn, cfg)
    r = cfg["retention"]
    now = time.time()
    prot = _protected(conn, cfg)
    max_age = now - float(r["raw_max_age_h"]) * 3600
    quota = float(r["raw_quota_gb"]) * 1e9
    stats = {"aged": 0, "quota": 0, "bytes": 0, "protected_skipped": 0}
    chunks = conn.execute("SELECT * FROM chunks WHERE deleted=0 AND closed=1 ORDER BY pdt_start").fetchall()
    total = conn.execute("SELECT COALESCE(SUM(bytes),0) FROM chunks WHERE deleted=0").fetchone()[0]
    for ch in chunks:
        aged = (ch["pdt_end"] or 0) < max_age
        over = total > quota
        if not (aged or over):
            continue
        if _is_protected(ch, prot):
            stats["protected_skipped"] += 1
            continue
        if not dry_run:
            freed = _delete(conn, ch)
        else:
            freed = ch["bytes"] or 0
        total -= freed
        stats["bytes"] += freed
        stats["aged" if aged else "quota"] += 1
    if cfg["cleanup"].get("enabled", True):
        from . import cleanup

        try:
            stats["cleanup"] = cleanup.run(conn, cfg, dry_run=dry_run, now=now)
        except Exception as exc:  # noqa: BLE001  (never block raw retention)
            stats["cleanup"] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    root = Path(cfg["paths"]["media_root"])
    derived = sum(_dir_size(root / d) for d in ("candidates", "eval"))
    stats["derived_gb"] = round(derived / 1e9, 2)
    stats["raw_gb"] = round(total / 1e9, 2)
    if derived > float(r["derived_quota_gb"]) * 1e9:
        db.event(conn, "derived_quota_exceeded", detail=stats)
    work = Path(cfg["paths"]["work_root"])
    if work.exists() and not dry_run:
        for d in work.iterdir():
            try:
                if now - d.stat().st_mtime > 86400:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass
    # Old raw directories with nothing left in them.
    raw_root = root / "raw"
    if raw_root.exists() and not dry_run:
        for login_dir in raw_root.iterdir():
            for sdir in login_dir.iterdir() if login_dir.is_dir() else []:
                try:
                    if sdir.is_dir() and not any(sdir.iterdir()):
                        sdir.rmdir()
                except OSError:
                    pass
    if (stats["aged"] or stats["quota"]) and not dry_run:
        db.event(conn, "retention", detail=stats)
    db.meta_set(conn, "retention_last", {"t": now, **stats})
    return stats


def backup_state(cfg: Config, keep: int = 7) -> str:
    src = db.connect(cfg["paths"]["state_db"])
    out_dir = Path(cfg["paths"]["state_backup_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / time.strftime("state-%Y%m%d-%H%M.db")
    dst = sqlite3.connect(dest)
    src.backup(dst)
    dst.close()
    os.chmod(dest, 0o640)
    for old in sorted(out_dir.glob("state-*.db"))[:-keep]:
        old.unlink()
    return str(dest)
