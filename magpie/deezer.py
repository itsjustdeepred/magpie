"""Deezer search as a "what song did they mean" normalizer.

MusicBrainz search is exact-ish: it needs the artist and the title in the
right fields. Users (and Shazam/YouTube) give us loose text instead:
"lewis dean smells like teen spirit", "du bist gut genug", a bare title.
Deezer's public search is popularity-ranked and forgiving about word order,
missing artists and typos, and it returns the ISRC, which MusicBrainz can
then look up precisely. No API key needed.
"""
import logging
import re
import unicodedata
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

API = "https://api.deezer.com"
TIMEOUT = 10

# Results that are almost never what someone sharing a song wants, unless
# they asked for it explicitly.
DERIVATIVE_RE = re.compile(
    r"\b(karaoke|tribute|cover|instrumental|sped ?up|slowed|nightcore|tiktok|"
    r"8d|lullaby|made famous|in the style of|perfect version|piano version)\b",
    re.IGNORECASE,
)
_PAREN_RE = re.compile(r"\s*[(\[][^)\]]*[)\]]")
# "(feat. X)", "(with X)", "(mit X)", "(con X)": guests, not part of the title.
_GUESTS_RE = re.compile(r"\s*[(\[]\s*(?:feat\.?|ft\.?|featuring|with|mit|con|avec)\s[^)\]]*[)\]]",
                        re.IGNORECASE)
_WORD_RE = re.compile(r"[\w']+")


@dataclass
class Hit:
    artist: str
    title: str
    album: str
    isrc: str | None
    track_id: int
    rank: int


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def _words(s: str) -> set[str]:
    return set(_WORD_RE.findall(_fold(s)))


def base_title(title: str) -> str:
    """'Gut Genug (mit Blumengarten & Shirin David)' -> 'Gut Genug'."""
    return _PAREN_RE.sub("", title).strip() or title


def relevance(hit_artist: str, hit_title: str, wanted: str,
              wanted_artist: str | None = None) -> float:
    """How well a Deezer result explains the user's text, 0..1.

    The core of the song title must be in what the user typed; the artist
    is a bonus (Shazam and bare-title queries don't have one).
    """
    want = _words(wanted)
    title_words = _words(base_title(hit_title))
    if not title_words or not want:
        return 0.0
    title_cov = len(title_words & want) / len(title_words)
    artist_words = _words(hit_artist)
    artist_hit = bool(artist_words) and artist_words <= want
    if wanted_artist:
        wa = _words(wanted_artist)
        # "KITSCHKRIEG feat. X & Y" must still accept "KITSCHKRIEG".
        artist_hit = bool(artist_words) and (artist_words <= wa or wa <= artist_words)
        if not artist_hit:
            return 0.0
    return title_cov * (1.0 if artist_hit else 0.8)


def pick(results: list[dict], wanted: str, wanted_artist: str | None = None) -> dict | None:
    """Choose the result that best explains the query; ties go to popularity."""
    derivative_ok = bool(DERIVATIVE_RE.search(wanted))
    best, best_key = None, (0.0, 0)
    for r in results:
        title = r.get("title") or ""
        artist = (r.get("artist") or {}).get("name") or ""
        if not derivative_ok and DERIVATIVE_RE.search(f"{title} {artist}"):
            continue
        rel = relevance(artist, title, wanted, wanted_artist)
        if rel < 0.6:
            continue
        key = (round(rel, 2), int(r.get("rank") or 0))
        if key > best_key:
            best, best_key = r, key
    return best


async def lookup(text: str, artist: str | None = None,
                 client: httpx.AsyncClient | None = None) -> Hit | None:
    """Best Deezer match for free text (optionally constrained to an artist)."""
    q = f"{artist} {text}" if artist and _fold(artist) not in _fold(text) else text
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT)
    try:
        r = await client.get(f"{API}/search", params={"q": q, "limit": 15})
        r.raise_for_status()
        data = r.json()
        chosen = pick(data.get("data") or [], q, artist)
        if not chosen:
            return None
        isrc = None
        try:
            tr = await client.get(f"{API}/track/{chosen['id']}")
            if tr.status_code == 200:
                isrc = tr.json().get("isrc") or None
        except httpx.HTTPError:
            pass
        return Hit(
            artist=chosen["artist"]["name"],
            title=_GUESTS_RE.sub("", chosen.get("title_short") or chosen.get("title") or "").strip(),
            album=(chosen.get("album") or {}).get("title") or "",
            isrc=isrc,
            track_id=chosen["id"],
            rank=int(chosen.get("rank") or 0),
        )
    except (httpx.HTTPError, ValueError, KeyError) as e:
        log.warning("Deezer lookup for %r failed: %s", q, e)
        return None
    finally:
        if own:
            await client.aclose()
