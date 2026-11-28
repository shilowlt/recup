"""Snapchat : story publique d'un pseudo (+ stories à la une), et Spotlight.

La page publique https://www.snapchat.com/add/<pseudo> contient un bloc JSON
(__NEXT_DATA__) avec les liens directs des snaps de la story publique.
Ça ne marche QUE pour les comptes publics (profil public / créateur) :
les stories réservées aux amis ne sont jamais accessibles.
"""

from __future__ import annotations

import json
import re

from ..common import SESSION, ExtractError, Job, ytdlp_download
from ..detect import Detection, DetectionError, detect

NEXT_DATA_RE = re.compile(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

# Ordre d'affichage. Pas de limite : la page publique contient toute la story en cours
# et tous les albums « À la une » enregistrés sur le profil.
KNOWN_KEYS = ("story", "curatedHighlights", "spotlightHighlights")
SKIP_KEYS = {"userProfile", "relatedAccountsInfo", "lenses", "pageMetadata", "pageLinks", "i18n"}


def _fetch_page_data(username: str) -> dict:
    last_status = None
    for url in (f"https://www.snapchat.com/add/{username}", f"https://www.snapchat.com/@{username}"):
        try:
            r = SESSION.get(url, timeout=20)
        except Exception as e:
            raise ExtractError("Impossible de joindre Snapchat.") from e
        last_status = r.status_code
        if r.status_code >= 400:
            continue
        m = NEXT_DATA_RE.search(r.text)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                continue
    if last_status == 404:
        raise ExtractError(f"Aucun profil Snapchat public pour @{username}.")
    raise ExtractError("Snapchat n'a pas renvoyé la page attendue (format changé ou accès bloqué).")


def _iter_snaps(obj):
    """Parcourt le JSON et renvoie chaque objet 'snap' qui possède un lien média."""
    if isinstance(obj, dict):
        urls = obj.get("snapUrls")
        if isinstance(urls, dict) and urls.get("mediaUrl"):
            yield obj
            return
        for v in obj.values():
            yield from _iter_snaps(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _iter_snaps(v)


def _value(v):
    return v.get("value") if isinstance(v, dict) else v


def _snap_id(snap: dict) -> str:
    """Identifiant d'un snap : son id s'il existe, sinon son horodatage."""
    for key in ("snapId", "id"):
        val = _value(snap.get(key))
        if val:
            return str(val)
    ts = _value(snap.get("timestampInSec"))
    return str(ts) if ts else ""


def _album_title(album: dict) -> str:
    if not isinstance(album, dict):
        return ""
    for key in ("storyTitle", "title", "highlightTitle", "displayName"):
        val = _value(album.get(key))
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _profile_name(props: dict, fallback: str) -> str:
    prof = props.get("userProfile") or {}
    for key in ("publicProfileInfo", "userInfo"):
        info = prof.get(key) or {}
        name = info.get("title") or info.get("displayName") or info.get("username")
        if name:
            return name
    return fallback


def extract(det: Detection, job: Job) -> None:
    if det.kind == "short":
        try:
            r = SESSION.get(det.url, allow_redirects=True, timeout=15, stream=True)
            final = r.url
            r.close()
            det = detect(final)
        except (DetectionError, Exception) as e:
            raise ExtractError("Impossible de suivre ce lien court Snapchat.") from e
        job.label = det.label

    if det.kind == "spotlight":
        job.post_id = det.ident
        info = ytdlp_download(job, det.url, section="Spotlight")
        job.title = (info.get("title") or info.get("description") or "")[:200]
        job.handle = info.get("uploader_id") or info.get("uploader") or ""
        job.author = info.get("uploader") or job.handle
        return

    username = det.ident
    data = _fetch_page_data(username)
    props = (data.get("props") or {}).get("pageProps") or {}
    job.handle = username
    job.post_id = "profil"
    job.author = _profile_name(props, username)
    job.title = f"@{username}"

    seen: set[str] = set()
    counts = {"story": 0, "highlights": 0, "albums": 0, "spotlight": 0, "other": 0}

    def add_snaps(container, section: str, counter: str) -> int:
        n = 0
        for snap in _iter_snaps(container):
            urls = snap["snapUrls"]
            media_url = urls["mediaUrl"]
            if media_url in seen:
                continue
            seen.add(media_url)
            is_video = snap.get("snapMediaType", 0) != 0
            ident = _snap_id(snap) or f"{counter}{len(seen):03d}"
            preview = _value(urls.get("mediaPreviewUrl")) or ("" if is_video else media_url)
            job.add_remote(
                media_url, "video" if is_video else "image",
                f"{job.base_name(username, ident)}{'.mp4' if is_video else '.jpg'}",
                section, thumb_url=preview,
            )
            n += 1
        counts[counter] += n
        return n

    # 1) story publique en cours
    add_snaps(props.get("story"), "Story en cours", "story")

    # 2) stories à la une : un groupe par album, avec son titre
    for i, album in enumerate(props.get("curatedHighlights") or [], 1):
        title = _album_title(album) or f"Album {i}"
        if add_snaps(album, f"À la une : {title}", "highlights"):
            counts["albums"] += 1

    # 3) Spotlight
    add_snaps(props.get("spotlightHighlights"), "Spotlight", "spotlight")

    # 4) tout autre bloc de snaps que Snapchat ajouterait sur la page
    for key, value in props.items():
        if key not in KNOWN_KEYS and key not in SKIP_KEYS:
            add_snaps(value, "Autres snaps", "other")

    if not counts["story"]:
        job.notes.append(f"@{username} n'a pas de story publique en ce moment.")
    if not job.items:
        raise ExtractError(
            f"Rien à récupérer pour @{username} : pas de story publique ni de story à la une "
            "(les stories visibles seulement par les amis ne sont pas accessibles)."
        )
    if counts["highlights"]:
        job.notes.append(f"{counts['highlights']} snaps enregistrés dans {counts['albums']} album(s) à la une.")
