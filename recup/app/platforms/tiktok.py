"""TikTok : vidéos (sans filigrane), posts photo (diaporamas) et stories."""

from __future__ import annotations

import re

from ..common import SESSION, ExtractError, Job, cookie_file, gallerydl_download, gdl_handle, ytdlp_download
from ..detect import Detection, DetectionError, detect


def resolve_short_link(url: str) -> str:
    try:
        r = SESSION.get(url, allow_redirects=True, timeout=15, stream=True)
        final = r.url
        r.close()
    except Exception as e:
        raise ExtractError("Impossible d'ouvrir le lien court TikTok.") from e
    return final


def _author_from(url: str) -> str:
    m = re.search(r"/@([^/?#]+)", url)
    return m.group(1) if m else ""


def extract(det: Detection, job: Job) -> None:
    url = det.url
    if det.kind == "short":
        url = resolve_short_link(url)
        try:
            det = detect(url)
        except DetectionError as e:
            raise ExtractError(f"Le lien court mène vers une page non prise en charge : {url}") from e
        url = det.url
        job.label = det.label

    job.handle = det.handle or _author_from(url)
    job.post_id = det.ident
    job.author = job.handle
    cookies = cookie_file("tiktok")

    if det.kind == "photo":
        _photos(job, url, cookies)
        return

    try:
        info = ytdlp_download(job, url, cookiefile=cookies)
    except ExtractError as first_error:
        # Les stories et certains posts passent mieux par gallery-dl
        try:
            _photos(job, url, cookies)
            return
        except ExtractError:
            raise first_error

    job.title = (info.get("title") or info.get("description") or "")[:200]
    # yt-dlp : "uploader" = pseudo (@...), "channel" = nom affiché
    job.handle = job.handle or info.get("uploader") or ""
    job.post_id = job.post_id or str(info.get("id") or "")
    job.author = info.get("channel") or info.get("uploader") or job.author

    # Diaporama photo déguisé en vidéo : yt-dlp n'a récupéré que le son
    if not any(i.type == "video" for i in job.items):
        audio_only = list(job.items)
        job.items.clear()
        try:
            _photos(job, url, cookies)
        except ExtractError:
            job.items[:] = audio_only  # on garde au moins le son
            job.notes.append("Seul le son a pu être récupéré pour ce post.")
            return
        if not any(i.type == "audio" for i in job.items):
            for it in audio_only:
                it.section = "Son"
                job.items.append(it)


def _photos(job: Job, url: str, cookies) -> None:
    items = gallerydl_download(job, url, cookiefile=cookies)
    if not job.handle:
        job.handle = gdl_handle(items)
        job.author = job.author or job.handle
    if not job.post_id:
        m = re.search(r"/(?:video|photo|story)/(\d+)", url)
        job.post_id = m.group(1) if m else ""
    if not any(i.type == "image" for i in items) and not any(i.type == "video" for i in items):
        raise ExtractError("Aucune image trouvée dans ce post TikTok.")
    for it in items:
        if it.type == "audio":
            it.section = "Son"
