"""X / Twitter : photos en qualité d'origine (name=orig) et vidéos au meilleur débit.

Sources, dans l'ordre :
  1. l'API publique d'intégration de X (cdn.syndication.twimg.com), sans compte ;
  2. l'API de fxtwitter (api.fxtwitter.com) si la première échoue ;
  3. yt-dlp en dernier recours (vidéos uniquement).
"""

from __future__ import annotations

import random
import re
from urllib.parse import parse_qs, urlparse

from ..common import SESSION, ExtractError, Job, cookie_file, download_many, ytdlp_download
from ..detect import Detection


def orig_photo_url(url: str) -> str:
    """https://pbs.twimg.com/media/ABC.jpg -> https://pbs.twimg.com/media/ABC?format=jpg&name=orig"""
    p = urlparse(url)
    m = re.match(r"^(.*)\.(jpe?g|png|webp)$", p.path, re.I)
    if m:
        return f"{p.scheme}://{p.netloc}{m.group(1)}?format={m.group(2).lower()}&name=orig"
    fmt = parse_qs(p.query).get("format", ["jpg"])[0]
    return f"{p.scheme}://{p.netloc}{p.path}?format={fmt}&name=orig"


def best_mp4(variants: list[dict]) -> str | None:
    mp4 = [v for v in variants or [] if "mp4" in (v.get("content_type") or v.get("type") or "")
           and (v.get("url") or v.get("src"))]
    if not mp4:
        return None
    best = max(mp4, key=lambda v: v.get("bitrate") or 0)
    return best.get("url") or best.get("src")


# ------------------------------------------------------------- source 1

def _from_syndication(tweet_id: str) -> tuple[list[dict], dict] | None:
    token = "".join(random.choices("123456789abcdefghijklmnopqrstuvwxyz", k=10))
    try:
        r = SESSION.get(
            "https://cdn.syndication.twimg.com/tweet-result",
            params={"id": tweet_id, "token": token, "lang": "fr"},
            headers={"User-Agent": "Googlebot"},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        data = r.json()
    except Exception:
        return None
    if not data or data.get("__typename") == "TweetTombstone":
        return None

    def parse(t: dict, section: str) -> list[dict]:
        tag = {"section": section, "handle": (t.get("user") or {}).get("screen_name", ""),
               "ident": str(t.get("id_str") or "")}
        found = []
        for m in t.get("mediaDetails") or []:
            kind = m.get("type")
            if kind == "photo" and m.get("media_url_https"):
                found.append({"url": orig_photo_url(m["media_url_https"]), "type": "image", **tag})
            elif kind in ("video", "animated_gif"):
                u = best_mp4((m.get("video_info") or {}).get("variants"))
                if u:
                    found.append({"url": u, "type": "video", **tag})
        return found

    media = parse(data, "")
    media += parse(data.get("quoted_tweet") or {}, "Publication citée")
    meta = {
        "author": (data.get("user") or {}).get("screen_name", ""),
        "name": (data.get("user") or {}).get("name", ""),
        "text": data.get("text", ""),
    }
    return media, meta


# ------------------------------------------------------------- source 2

def _from_fxtwitter(tweet_id: str) -> tuple[list[dict], dict] | None:
    try:
        r = SESSION.get(f"https://api.fxtwitter.com/status/{tweet_id}", timeout=15)
        if r.status_code != 200:
            return None
        tweet = (r.json() or {}).get("tweet") or {}
    except Exception:
        return None

    def parse(t: dict, section: str) -> list[dict]:
        tag = {"section": section, "handle": (t.get("author") or {}).get("screen_name", ""),
               "ident": str(t.get("id") or "")}
        found = []
        for m in ((t.get("media") or {}).get("all") or []):
            if m.get("type") == "photo" and m.get("url"):
                found.append({"url": orig_photo_url(m["url"]), "type": "image", **tag})
            elif m.get("type") in ("video", "gif"):
                u = best_mp4(m.get("variants") or m.get("formats")) or m.get("url")
                if u:
                    found.append({"url": u, "type": "video", **tag})
        return found

    media = parse(tweet, "") + parse(tweet.get("quote") or {}, "Publication citée")
    author = tweet.get("author") or {}
    meta = {"author": author.get("screen_name", ""), "name": author.get("name", ""), "text": tweet.get("text", "")}
    return media, meta


# ---------------------------------------------------------------- main

def extract(det: Detection, job: Job) -> None:
    tweet_id = det.ident
    job.post_id = tweet_id
    job.handle = det.handle
    result = _from_syndication(tweet_id)
    if not result or not result[0]:
        result = _from_fxtwitter(tweet_id) or result

    if result and result[0]:
        media, meta = result
        job.author = meta.get("name") or meta.get("author") or ""
        job.title = (meta.get("text") or "")[:200]
        job.handle = meta.get("author") or job.handle
        specs = [{
            "url": m["url"],
            "stem": f"tmp_{n:02d}",
            "section": m["section"],
            "type_hint": m["type"],
            # la publication principale prend le pseudo/id du job ; une publication citée garde les siens
            "handle": m.get("handle", "") if m["section"] else "",
            "ident": m.get("ident", "") if m["section"] else "",
        } for n, m in enumerate(media, 1)]
        download_many(job, specs)
        return

    if result and not result[0]:
        raise ExtractError("Cette publication ne contient ni photo ni vidéo.")

    # Dernier recours : yt-dlp (publication sensible, protégée, API indisponible…)
    info = ytdlp_download(job, det.url, cookiefile=cookie_file("twitter"))
    job.handle = job.handle or info.get("uploader_id") or ""
    job.author = info.get("uploader") or job.handle
    job.title = (info.get("description") or info.get("title") or "")[:200]
