"""Caption cues from word timestamps; SRT and ASS writers."""

from __future__ import annotations

import re
from pathlib import Path

PUNCT_END = re.compile(r"[.!?,;:]$")


def build_cues(words: list[dict], clip_start: float, clip_end: float, max_words: int = 4, max_chars: int = 24,
               max_dur: float = 2.2, gap_break: float = 0.6) -> list[tuple[float, float, str]]:
    """words: [{start, end, word}] in snippet time. Returns cues relative to clip_start."""
    ws = [w for w in words if w["end"] > clip_start and w["start"] < clip_end and w["word"].strip()]
    cues: list[tuple[float, float, str]] = []
    cur: list[dict] = []

    def flush():
        if cur:
            s = max(cur[0]["start"], clip_start) - clip_start
            e = min(cur[-1]["end"], clip_end) - clip_start
            text = " ".join(w["word"].strip() for w in cur)
            cues.append((round(s, 3), round(max(e, s + 0.3), 3), text))
            cur.clear()

    for w in ws:
        if cur:
            text_len = len(" ".join(x["word"].strip() for x in cur + [w]))
            if (len(cur) >= max_words or text_len > max_chars or w["end"] - cur[0]["start"] > max_dur
                    or w["start"] - cur[-1]["end"] > gap_break):
                flush()
        cur.append(w)
        if PUNCT_END.search(w["word"].strip()) and len(cur) >= 2:
            flush()
    flush()
    # Hold each cue until the next one starts (short gaps only) so captions do not flicker.
    out = []
    for i, (s, e, t) in enumerate(cues):
        if i + 1 < len(cues) and 0 < cues[i + 1][0] - e < 0.4:
            e = cues[i + 1][0]
        out.append((s, e, t))
    return out


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(cues, path: Path) -> None:
    lines = []
    for i, (s, e, t) in enumerate(cues, 1):
        lines += [str(i), f"{_srt_time(s)} --> {_srt_time(e)}", t, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def _ass_time(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


def write_ass(cues, path: Path, width: int, height: int, font: str, size: int, caption_y: int,
              credit: str | None, credit_y: int, duration: float, uppercase: bool = False) -> None:
    """caption_y / credit_y: vertical centre lines in output pixels."""
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,5,60,60,0,1
Style: Credit,{font},{int(size * 0.5)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3,1,5,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    cx = width // 2
    for s, e, t in cues:
        txt = _ass_escape(t.upper() if uppercase else t)
        lines.append(f"Dialogue: 1,{_ass_time(s)},{_ass_time(e)},Cap,,0,0,0,,{{\\pos({cx},{caption_y})}}{txt}")
    if credit:
        lines.append(f"Dialogue: 0,{_ass_time(0)},{_ass_time(duration)},Credit,,0,0,0,,{{\\pos({cx},{credit_y})}}{_ass_escape(credit)}")
    path.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


def write_files(words: list[dict], clip_start: float, clip_end: float, rcfg: dict, style: str, login: str,
                ass_path: Path, srt_path: Path) -> str:
    """The clip's caption files: SRT cues, and the burned-in ASS in the caption style (animated
    styles: caption_style.py; anything else: classic cues). `words` in snippet time (or clip time
    with clip_start 0). Returns the style written."""
    from . import caption_style
    from .render import layout_geometry

    cues = build_cues(words, clip_start, clip_end, rcfg["caption_max_words"], rcfg["caption_max_chars"],
                      rcfg["caption_max_dur_s"])
    geo = layout_geometry(rcfg)
    dur = clip_end - clip_start
    write_srt(cues, srt_path)
    if style in caption_style.STYLES:
        pages = caption_style.build_pages(words, clip_start, clip_end, caption_style.STYLES[style])
        badge = ("twitch.tv/", login) if rcfg["credit"] else None
        caption_style.write_ass(pages, ass_path, rcfg["width"], rcfg["height"], style,
                                geo.get("styled_caption_y", geo["caption_y"]), badge, geo["badge_y"], dur)
        return style
    credit = f"twitch.tv/{login}" if rcfg["credit"] else None
    write_ass(cues, ass_path, rcfg["width"], rcfg["height"], rcfg["font"], rcfg["font_size"], geo["caption_y"],
              credit, geo["credit_y"], dur, rcfg["caption_uppercase"])
    return "classic"
