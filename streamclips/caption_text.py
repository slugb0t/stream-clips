"""Caption text clean-up before display.

1. Gamer lingo that speech recognition mishears as names ("Gigi's" for "GGs", good games).
2. Profanity masked to its first letter plus asterisks ("shit" -> "s***").

Only what viewers see changes (burned-in captions and the .srt file); transcript.json keeps
the raw recognition. Both lists can be extended per channel in the [render] config.
"""

from __future__ import annotations

import re
from functools import lru_cache

# Whole-word, case-insensitive. Values replace the word as written.
LINGO_FIXES = {
    "gigi's": "GGs", "gigis": "GGs", "gigi": "GG", "jiji": "GG", "gg's": "GGs", "g.g": "GG", "g.g.s": "GGs",
}

# Full-word patterns (lowercase). Mild words such as "damn", "hell" and "crap" are left as they
# are; add them with render.censor_words if a channel needs it.
PROFANITY = (
    r"\w*fuck\w*", r"fck\w*", r"motherf\w+", r"\w*shit\w*", r"\w*bitch\w*", r"cunts?",
    r"dick(s|head|heads)?", r"puss(y|ies)", r"cock(s|sucker|suckers)?",
    r"(dumb|jack|bad|smart|kick|lazy|fat)?ass(es|hole|holes)?", r"nigg(a|as|az|er|ers)",
    r"fag(s|got|gots)?", r"whores?", r"sluts?", r"bastards?", r"twats?", r"wank\w*", r"retard(s|ed)?",
)

# Slurs: a clip where one is heard never goes out unseen (posting while away, posts.postable_unseen);
# its captions mask the word, the audio does not.
SLURS = (r"nigg(a|as|az|er|ers)", r"fag(s|got|gots)?", r"retard(s|ed)?")
_SLUR = re.compile(r"\b(?:" + "|".join(SLURS) + r")\b", re.I)

_WORD = re.compile(r"^(\W*)(.*?)(\W*)$", re.S)
_CLITIC = re.compile(r"^(.+?)('(?:s|re|ll|d|ve|m|t))$", re.I)


@lru_cache(maxsize=16)
def _patterns(enabled: bool, extra: tuple[str, ...]) -> re.Pattern | None:
    if not enabled:
        return None
    words = list(PROFANITY) + [re.escape(w.lower()) + "s?" for w in extra if w.strip()]
    return re.compile("|".join(f"(?:{p})" for p in words))


def _mask_part(part: str, pat: re.Pattern) -> str:
    m = _CLITIC.match(part)
    base, clitic = (m.group(1), m.group(2)) if m else (part, "")
    if base and pat.fullmatch(base.lower()):
        base = base[0] + "*" * (len(base) - 1)
    return base + clitic


def clean_word(word: str, fixes: dict[str, str], pat: re.Pattern | None) -> str:
    """One recognised word, keeping its leading space and punctuation."""
    lead = word[: len(word) - len(word.lstrip())]
    pre, core, post = _WORD.match(word.strip()).groups()
    if not core:
        return word
    fixed = fixes.get(core.lower())
    if fixed is not None:
        core = fixed
    elif pat is not None:
        core = "".join(_mask_part(p, pat) for p in re.split(r"(-)", core))
    return lead + pre + core + post


def _rules(rcfg: dict) -> tuple[dict[str, str], re.Pattern | None]:
    fixes = dict(LINGO_FIXES)
    fixes.update({k.lower(): v for k, v in (rcfg.get("caption_fixes") or {}).items()})
    return fixes, _patterns(bool(rcfg.get("censor", True)), tuple(rcfg.get("censor_words") or ()))


def clean_words(words: list[dict], rcfg: dict) -> list[dict]:
    """Copies of the words with lingo fixed and profanity masked (render config of the channel)."""
    fixes, pat = _rules(rcfg)
    return [dict(w, word=clean_word(w["word"], fixes, pat)) for w in words]


def has_slur(text: str) -> bool:
    return bool(_SLUR.search(text or ""))


def clean_text(text: str, rcfg: dict) -> str:
    """The same clean-up for free text (post captions), word by word, keeping the spacing."""
    fixes, pat = _rules(rcfg)
    return "".join(clean_word(tok, fixes, pat) if tok.strip() else tok for tok in re.split(r"(\s+)", text))
