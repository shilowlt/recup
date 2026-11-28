"""Instagram : profil complet (stories, à la une, publications, reels), publication, reel, story.

Fonctionne avec la session de ton compte secondaire (voir ig_client.py).
Les médias ne sont pas téléchargés à l'avance : ils sont relayés depuis Instagram
au moment où tu les regardes ou les télécharges (beaucoup plus rapide pour un profil entier).
"""

from __future__ import annotations

import re

from ..common import ExtractError, Item, Job, cookie_file, gallerydl_download, gdl_handle, ytdlp_download
from ..detect import Detection
from .ig_client import CLIENT, IGAuthError, IGRateLimit, decode_share_highlight, media_entries

EXT_RE = re.compile(r"\.(jpe?g|png|webp|heic|mp4)(?:\?|$)", re.I)


# ------------------------------------------------------------------ helpers

def _filename(job: Job, entry: dict) -> str:
    m = EXT_RE.search(entry["url"].split("?")[0] + "?")
    ext = "." + (m.group(1).lower() if m else ("mp4" if entry["type"] == "video" else "jpg"))
    ext = ext.replace(".jpeg", ".jpg")
    base = job.base_name(entry.get("handle") or job.handle, entry.get("ident") or job.post_id)
    return f"{base}_{entry['index']:02d}{ext}" if entry.get("index") else f"{base}{ext}"


def _add(job: Job, raw_items: list[dict], section: str, ident_mode: str = "code") -> list[Item]:
    added = []
    for raw in raw_items:
        for e in media_entries(raw, ident_mode):
            added.append(job.add_remote(
                e["url"], e["type"], _filename(job, e), section, e["thumb"],
                extra={"taken_at": e.get("taken_at"), "post": e.get("ident") if ident_mode == "code" else None},
            ))
    return added


def _caption(raw: dict) -> str:
    return ((raw.get("caption") or {}).get("text") or "")[:200]


# ------------------------------------------------------------- liens simples

def _post(det: Detection, job: Job) -> None:
    raw = CLIENT.media(det.ident)
    owner = (raw.get("user") or {})
    job.handle = owner.get("username") or det.handle
    job.author = owner.get("full_name") or job.handle
    job.post_id = raw.get("code") or det.ident
    job.title = _caption(raw)
    _add(job, [raw], "")


def _story(det: Detection, job: Job) -> None:
    username = det.handle
    user = CLIENT.user(username)
    job.handle, job.author = user.get("username", username), user.get("full_name") or username
    items = CLIENT.stories(user["id"], username)
    if not items:
        raise ExtractError(f"@{username} n'a pas de story en ce moment (ou son compte est privé et tu n'y es pas abonné).")
    if det.ident:
        wanted = [i for i in items if str(i.get("pk")) == det.ident or str(i.get("id", "")).startswith(det.ident)]
        if wanted:
            items = wanted
        else:
            job.notes.append("Cette story a expiré ; voici les stories actuelles du compte.")
    _add(job, items, "", ident_mode="pk")


def _highlight(det: Detection, job: Job) -> None:
    hid = det.ident if det.kind == "highlight" else decode_share_highlight(det.ident)
    if not hid:
        raise ExtractError("Ce lien de partage Instagram n'est pas une story à la une.")
    items = CLIENT.highlight_items(hid)
    if not items:
        raise ExtractError("Cette story à la une est vide ou n'est plus disponible.")
    user = items[0].get("user") or {}
    job.handle = user.get("username") or ""
    job.author = user.get("full_name") or job.handle
    job.post_id = hid
    _add(job, items, "", ident_mode="pk")


# ------------------------------------------------------------------ profil

def _profile(det: Detection, job: Job) -> None:
    user = CLIENT.user(det.handle)
    username = user.get("username") or det.handle
    uid = str(user["id"])
    job.handle, job.author = username, user.get("full_name") or username
    job.post_id = "profil"
    covers = {"avatar": user.get("profile_pic_url_hd") or user.get("profile_pic_url")}
    restricted = bool(user.get("is_private")) and not user.get("followed_by_viewer")

    stories_error = None
    try:
        _add(job, CLIENT.stories(uid, username), "stories", ident_mode="pk")
    except (IGAuthError, IGRateLimit):
        raise
    except ExtractError as e:
        stories_error = str(e)

    highlights = []
    try:
        if user.get("highlight_reel_count", 1):
            highlights = CLIENT.highlights(uid, username)
    except (IGAuthError, IGRateLimit):
        raise
    except ExtractError:
        highlights = []
    for h in highlights:
        covers[f"hl{h['id']}"] = h.pop("cover")

    job.extra["ig"] = {
        "user_id": uid, "username": username,
        "cursors": {}, "done": {}, "loaded_highlights": set(), "covers": covers,
    }
    job.extra["public"] = {
        "view": "profile",
        "profile": {
            "username": username,
            "full_name": user.get("full_name") or "",
            "bio": user.get("biography") or "",
            "avatar": f"/igimg/{job.id}/avatar" if covers["avatar"] else None,
            "is_private": bool(user.get("is_private")),
            "restricted": restricted,
            "verified": bool(user.get("is_verified")),
            "posts": (user.get("edge_owner_to_timeline_media") or {}).get("count"),
            "followers": (user.get("edge_followed_by") or {}).get("count"),
            "following": (user.get("edge_follow") or {}).get("count"),
        },
        "highlights": [{**h, "cover": f"/igimg/{job.id}/hl{h['id']}"} for h in highlights],
        "stories_error": stories_error,
    }
    if restricted:
        job.notes.append("Compte privé : ton compte secondaire doit y être abonné pour voir son contenu.")


def load_tab(job: Job, tab: str, highlight_id: str | None = None) -> dict:
    """Charge (ou continue) un onglet du profil : posts, reels, highlight."""
    ig = job.extra.get("ig")
    if not ig:
        raise ExtractError("Ce profil a expiré, relance la recherche.")
    uid, username = ig["user_id"], ig["username"]

    if tab in ("posts", "reels"):
        if ig["done"].get(tab):
            return {"items": [], "more": False}
        loader = CLIENT.posts if tab == "posts" else CLIENT.reels
        raw, nxt = loader(uid, username, ig["cursors"].get(tab))
        added = _add(job, raw, tab)
        ig["cursors"][tab] = nxt
        ig["done"][tab] = not nxt
        return {"items": [i.to_dict(job.id) for i in added], "more": bool(nxt)}

    if tab == "highlight" and highlight_id:
        section = f"hl:{highlight_id}"
        if highlight_id not in ig["loaded_highlights"]:
            _add(job, CLIENT.highlight_items(highlight_id), section, ident_mode="pk")
            ig["loaded_highlights"].add(highlight_id)
        return {"items": [i.to_dict(job.id) for i in job.items if i.section == section], "more": False}

    raise ExtractError("Onglet inconnu.")


# ------------------------------------------------- secours sans connexion

COOKIE_HINT = "Connecte ton compte Instagram secondaire (bouton « Compte Instagram » en haut de la page)."


def _legacy(det: Detection, job: Job) -> None:
    cookies = cookie_file("instagram")
    order = ["ytdlp", "gdl"] if det.kind == "reel" else ["gdl", "ytdlp"]
    errors = []
    for tool in order:
        try:
            if tool == "ytdlp":
                info = ytdlp_download(job, det.url, cookiefile=cookies)
                job.handle = job.handle or info.get("channel") or info.get("uploader_id") or ""
                job.author = info.get("uploader") or job.handle
                job.title = (info.get("description") or info.get("title") or "")[:200]
            else:
                items = gallerydl_download(job, det.url, cookiefile=cookies)
                job.handle = job.handle or gdl_handle(items)
                job.author = job.author or job.handle
            if job.items:
                return
        except ExtractError as e:
            errors.append(str(e))
    raise ExtractError((errors[-1] if errors else "aucun média trouvé") + " — " + COOKIE_HINT)


# ------------------------------------------------------------------- entrée

def extract(det: Detection, job: Job) -> None:
    job.handle = det.handle
    job.post_id = det.ident

    if not CLIENT.connected:
        if det.kind in ("post", "reel"):
            _legacy(det, job)
            job.notes.append("Récupéré sans compte connecté : connecte ton compte secondaire pour plus de fiabilité.")
            return
        raise IGAuthError("Pour les profils et les stories, " + COOKIE_HINT[0].lower() + COOKIE_HINT[1:])

    if det.kind in ("post", "reel"):
        try:
            _post(det, job)
        except (IGAuthError, IGRateLimit):
            raise
        except ExtractError as first:
            try:
                _legacy(det, job)
            except ExtractError:
                raise first
    elif det.kind == "story":
        _story(det, job)
    elif det.kind in ("highlight", "share"):
        _highlight(det, job)
    elif det.kind == "profile":
        _profile(det, job)
    else:
        raise ExtractError("Lien Instagram non pris en charge.")
