"""Animated word-by-word captions and the channel name badge, written as ASS for libass.

Every word is its own positioned event, so a word can grow or jump on its own without
pushing its neighbours around. Word widths come from the font file itself (Pillow), using
the same size rule as libass: an ASS font size is the font's Windows ascent plus descent,
not its em size.
"""

from __future__ import annotations

import re
import struct
from functools import lru_cache
from pathlib import Path

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"

# Colours are RGB hex; alpha is opacity 0..1.
STYLES: dict[str, dict] = {
    # Bold captions on a dark box; the current word sits on a bright box and pops.
    "highlight": {
        "font": "Montserrat-ExtraBold.ttf", "size": 100, "uppercase": False, "max_words": 4,
        "text": "FFFFFF", "upcoming": "BDBDBD", "active_text": "111111", "active_box": "FFD400",
        "box": "000000", "box_alpha": 0.62, "outline": 0, "shadow": 2, "pop": 1.10, "jump": 0,
    },
    # Heavy capitals; the current word turns yellow and jumps up while it is spoken.
    "bounce": {
        "font": "Montserrat-Black.ttf", "size": 112, "uppercase": True, "max_words": 3,
        "text": "FFFFFF", "upcoming": "BDBDBD", "active_text": "FFD400", "active_box": None,
        "box": "000000", "box_alpha": 0.55, "outline": 4, "shadow": 3, "pop": 1.16, "jump": 16,
    },
    # Heavy capitals with thick outlines on a purple box; the current word goes green and pops.
    "gamer": {
        "font": "Montserrat-Black.ttf", "size": 112, "uppercase": True, "max_words": 3,
        "text": "FFFFFF", "upcoming": "C9C9C9", "active_text": "5CFF7A", "active_box": None,
        "box": "6E2BD9", "box_alpha": 0.70, "outline": 6, "shadow": 4, "pop": 1.18, "jump": 10,
    },
}
BADGE = {"font_prefix": "Montserrat-Bold.ttf", "font_name": "Montserrat-Black.ttf", "size": 54, "fill": "9146FF",
         "alpha": 0.95, "pad_x": 32, "height": 80}
MAX_LINE_W = 900
TRAILING = re.compile(r"[,.;:]+$")


def _sfnt_info(path: Path) -> dict:
    data = path.read_bytes()
    tables = {}
    for i in range(struct.unpack(">H", data[4:6])[0]):
        tag, _, off, ln = struct.unpack(">4sIII", data[12 + 16 * i: 28 + 16 * i])
        tables[tag.decode("latin-1")] = (off, ln)
    upem = struct.unpack(">H", data[tables["head"][0] + 18: tables["head"][0] + 20])[0]
    o2 = tables["OS/2"][0]
    win_asc, win_desc = struct.unpack(">HH", data[o2 + 74: o2 + 78])
    version = struct.unpack(">H", data[o2: o2 + 2])[0]
    cap = struct.unpack(">h", data[o2 + 88: o2 + 90])[0] if version >= 2 else int(upem * 0.7)
    off, _ = tables["name"]
    _, count, str_off = struct.unpack(">HHH", data[off: off + 6])
    names = {}
    for i in range(count):
        pid, eid, lid, nid, ln, o = struct.unpack(">HHHHHH", data[off + 6 + 12 * i: off + 18 + 12 * i])
        raw = data[off + str_off + o: off + str_off + o + ln]
        if pid == 3 and eid in (0, 1) and lid == 0x409:
            names[nid] = raw.decode("utf-16-be")
        elif pid == 1 and nid not in names:
            names[nid] = raw.decode("mac_roman")
    return {"upem": upem, "win_asc": win_asc, "win_desc": win_desc, "cap": cap,
            "full_name": names.get(4) or names.get(1), "family": names.get(1)}


class Font:
    """One font file at one ASS size: libass name, word widths and vertical metrics in output pixels."""

    def __init__(self, file: str, ass_size: float):
        from PIL import ImageFont

        self.path = FONT_DIR / file
        info = _sfnt_info(self.path)
        self.name = info["full_name"]
        self.size = ass_size
        cell = info["win_asc"] + info["win_desc"]
        self.em = ass_size * info["upem"] / cell
        self.asc = ass_size * info["win_asc"] / cell
        self.cap = self.em * info["cap"] / info["upem"]
        self._pil = ImageFont.truetype(str(self.path), size=self.em)

    def width(self, text: str) -> float:
        return float(self._pil.getlength(text))

    def visual_dy(self) -> float:
        """Offset from an \\an5 text anchor to the middle of its capital letters (positive is down)."""
        return self.asc - self.size / 2 - self.cap / 2


@lru_cache(maxsize=32)
def font(file: str, size: float) -> Font:
    return Font(file, size)


def _ass_colour(rgb: str) -> str:
    return f"&H{rgb[4:6]}{rgb[2:4]}{rgb[0:2]}&"


def _ass_alpha(opacity: float) -> str:
    return f"&H{round((1 - max(0.0, min(1.0, opacity))) * 255):02X}&"


def _t(sec: float) -> str:
    cs = max(0, int(round(sec * 100)))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _rounded_rect(w: float, h: float, r: float) -> str:
    r = min(r, w / 2, h / 2)
    k = r * 0.4477  # cubic Bezier approximation of a quarter circle (1 - 0.5523)
    w, h, r, k = (round(v, 1) for v in (w, h, r, k))
    return (f"m {r} 0 l {w - r} 0 b {w - k} 0 {w} {k} {w} {r} l {w} {h - r} b {w} {h - k} {w - k} {h} {w - r} {h} "
            f"l {r} {h} b {k} {h} 0 {h - k} 0 {h - r} l 0 {r} b 0 {k} {k} 0 {r} 0")


def build_pages(words: list[dict], clip_start: float, clip_end: float, style: dict, max_dur: float = 2.0,
                gap_break: float = 0.5) -> list[dict]:
    """Group words (snippet time, already filtered to the streamer's speech) into caption pages
    in clip time. Each page: {start, end, words: [{text, start, end}]}, where a word's end is
    when the next word starts, so exactly one word is highlighted at a time."""
    f = font(style["font"], style["size"])
    ws = []
    for w in words:
        text = TRAILING.sub("", w["word"].strip())
        if not text or w["end"] <= clip_start or w["start"] >= clip_end:
            continue
        ws.append({"text": text.upper() if style["uppercase"] else text,
                   "start": max(0.0, w["start"] - clip_start), "end": min(clip_end, w["end"]) - clip_start,
                   "brk": bool(re.search(r"[.!?,;:]$", w["word"].strip()))})
    pages, cur = [], []

    def flush():
        if cur:
            pages.append({"words": list(cur)})
            cur.clear()

    for w in ws:
        if cur:
            width = sum(f.width(x["text"]) for x in cur + [w]) + (f.width(" ") + 36) * len(cur)
            if (len(cur) >= style["max_words"] or w["end"] - cur[0]["start"] > max_dur
                    or w["start"] - cur[-1]["end"] > gap_break or width > MAX_LINE_W * 1.6):
                flush()
        cur.append(w)
        if w["brk"] and len(cur) >= 2:
            flush()
    flush()
    for i, p in enumerate(pages):
        p["start"] = p["words"][0]["start"]
        nxt = pages[i + 1]["words"][0]["start"] if i + 1 < len(pages) else clip_end - clip_start
        # Hold briefly after the last word, but never into the next page.
        p["end"] = min(max(p["words"][-1]["end"] + 0.35, p["words"][-1]["start"] + 0.25), nxt)
        for j, w in enumerate(p["words"]):
            w["active_end"] = p["words"][j + 1]["start"] if j + 1 < len(p["words"]) else p["end"]
    return pages


def _layout(page: dict, f: Font, cx: float, cy: float, gap: float) -> tuple[list[tuple[float, float]], float, float]:
    """Word centres for one page (one line, or two balanced lines when it is too wide)."""
    widths = [f.width(w["text"]) for w in page["words"]]
    space = f.width(" ") + gap
    total = sum(widths) + space * (len(widths) - 1)
    lines = [list(range(len(widths)))]
    if total > MAX_LINE_W and len(widths) > 1:
        best = min(range(1, len(widths)), key=lambda k: abs(sum(widths[:k]) - sum(widths[k:])))
        lines = [list(range(best)), list(range(best, len(widths)))]
    line_h = f.size * 1.08
    pos = [(0.0, 0.0)] * len(widths)
    max_w = 0.0
    for li, idx in enumerate(lines):
        lw = sum(widths[i] for i in idx) + space * (len(idx) - 1)
        max_w = max(max_w, lw)
        x = cx - lw / 2
        y = cy + (li - (len(lines) - 1) / 2) * line_h
        for i in idx:
            pos[i] = (x + widths[i] / 2, y)
            x += widths[i] + space
    return pos, max_w, line_h * len(lines)


def write_ass(pages: list[dict], path: Path, width: int, height: int, style_name: str, caption_y: int,
              badge_text: tuple[str, str] | None, badge_y: int, duration: float) -> None:
    st = STYLES[style_name]
    f = font(st["font"], st["size"])
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Word,{f.name},{st['size']},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},5,0,0,0,1
Style: Shape,{f.name},{st['size']},&H00000000,&H00000000,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    cx = width / 2
    dy = f.visual_dy()
    text_c, act_c = _ass_colour(st["text"]), _ass_colour(st["active_text"])
    up_c = _ass_colour(st["upcoming"])
    pop = round(st["pop"] * 100)
    jump = st["jump"]
    for p in pages:
        pos, line_w, block_h = _layout(p, f, cx, caption_y, 36 if st["active_box"] else 18)
        ps, pe = p["start"], p["end"]
        bw, bh = line_w + 2 * 42, block_h - f.size + f.cap + 2 * 26 + jump
        box = _rounded_rect(bw, bh, 26)
        ev.append(f"Dialogue: 0,{_t(ps)},{_t(pe)},Shape,,0,0,0,,{{\\an5\\pos({cx:.0f},{caption_y + dy - jump / 2:.0f})"
                  f"\\bord0\\shad0\\1c{_ass_colour(st['box'])}\\1a{_ass_alpha(st['box_alpha'])}\\blur1"
                  f"\\fscx94\\fscy94\\t(0,90,\\fscx100\\fscy100)\\p1}}{box}")
        for w, (x, y) in zip(p["words"], pos):
            txt = _esc(w["text"])
            a, b = w["start"], w["active_end"]
            b = max(b, a + 0.05)
            if a > ps:  # upcoming
                ev.append(f"Dialogue: 2,{_t(ps)},{_t(a)},Word,,0,0,0,,{{\\an5\\pos({x:.0f},{y:.0f})\\1c{up_c}}}{txt}")
            mv = f"\\move({x:.0f},{y:.0f},{x:.0f},{y - jump:.0f},0,80)" if jump else f"\\pos({x:.0f},{y:.0f})"
            ev.append(f"Dialogue: 2,{_t(a)},{_t(b)},Word,,0,0,0,,{{\\an5{mv}\\1c{act_c}"
                      f"\\fscx{round(pop * 0.9)}\\fscy{round(pop * 0.9)}\\t(0,70,\\fscx{pop}\\fscy{pop})"
                      f"\\t(70,150,\\fscx{round((pop + 100) / 2)}\\fscy{round((pop + 100) / 2)})}}{txt}")
            if st["active_box"]:
                ww = f.width(w["text"]) + 2 * 16
                hb = f.cap + 2 * 18
                mvb = (f"\\move({x:.0f},{y + dy:.0f},{x:.0f},{y + dy - jump:.0f},0,80)" if jump
                       else f"\\pos({x:.0f},{y + dy:.0f})")
                ev.append(f"Dialogue: 1,{_t(a)},{_t(b)},Shape,,0,0,0,,{{\\an5{mvb}\\bord0\\shad0"
                          f"\\1c{_ass_colour(st['active_box'])}\\fscx85\\fscy85\\t(0,70,\\fscx{pop}\\fscy{pop})"
                          f"\\t(70,150,\\fscx{round((pop + 100) / 2)}\\fscy{round((pop + 100) / 2)})\\p1}}"
                          f"{_rounded_rect(ww, hb, 16)}")
            if b < pe:  # spoken
                back = (f"\\move({x:.0f},{y - jump:.0f},{x:.0f},{y:.0f},0,90)" if jump else f"\\pos({x:.0f},{y:.0f})")
                ev.append(f"Dialogue: 2,{_t(b)},{_t(pe)},Word,,0,0,0,,{{\\an5{back}\\1c{act_c}"
                          f"\\fscx{round((pop + 100) / 2)}\\fscy{round((pop + 100) / 2)}"
                          f"\\t(0,90,\\1c{text_c}\\fscx100\\fscy100)}}{txt}")
    if badge_text:
        fp = font(BADGE["font_prefix"], BADGE["size"])
        fn = font(BADGE["font_name"], BADGE["size"])
        prefix, name = badge_text
        tw = fp.width(prefix) + fn.width(name)
        bw, bh = tw + 2 * BADGE["pad_x"], BADGE["height"]
        bdy = fn.visual_dy()
        intro = "\\fad(250,0)"
        ev.append(f"Dialogue: 3,{_t(0)},{_t(duration)},Shape,,0,0,0,,{{\\an5\\move({cx:.0f},{badge_y - 14:.0f},{cx:.0f},"
                  f"{badge_y:.0f},0,260){intro}\\bord0\\shad3\\4a&H90&\\1c{_ass_colour(BADGE['fill'])}"
                  f"\\1a{_ass_alpha(BADGE['alpha'])}\\p1}}{_rounded_rect(bw, bh, bh / 2)}")
        ev.append(f"Dialogue: 4,{_t(0)},{_t(duration)},Word,,0,0,0,,{{\\an5\\move({cx:.0f},{badge_y - 14 - bdy:.0f},"
                  f"{cx:.0f},{badge_y - bdy:.0f},0,260){intro}\\bord0\\shad0\\fs{BADGE['size']}\\fn{fp.name}"
                  f"\\1c&HFFFFFF&\\1a&H38&}}{_esc(prefix)}{{\\fn{fn.name}\\1a&H00&}}{_esc(name)}")
    path.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
