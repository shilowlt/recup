"""Outils partagés : dossiers temporaires, téléchargements HTTP, yt-dlp et gallery-dl."""

from __future__ import annotations

import importlib.util
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
# Sur un hébergeur « serverless » (Vercel…), seul /tmp est inscriptible.
ON_SERVERLESS = bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))
if ON_SERVERLESS:
    TEMP_DIR = Path("/tmp/recup_temp")
    COOKIES_DIR = Path("/tmp/recup_cookies")
else:
    TEMP_DIR = BASE_DIR / "telechargements_temp"
    COOKIES_DIR = BASE_DIR / "cookies"
JOB_TTL_SECONDS = 60 * 60  # les fichiers sont supprimés au bout d'une heure

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".avif"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".opus", ".ogg", ".wav"}
IGNORED_EXT = {".part", ".ytdl", ".json", ".txt", ".zip", ".tmp"}

CONTENT_TYPE_EXT = {
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/gif": ".gif", "image/heic": ".heic", "image/avif": ".avif",
    "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/aac": ".aac",
}


NETWORK_TAG = {"tiktok": "tiktok", "snapchat": "snapchat", "twitter": "x", "instagram": "instagram"}


def clean_handle(handle: str) -> str:
    handle = (handle or "").strip().lstrip("@")
    handle = re.sub(r"[^A-Za-z0-9._-]+", "_", handle).strip("._-")
    return handle[:40] or "inconnu"


def clean_ident(ident) -> str:
    ident = re.sub(r"[^A-Za-z0-9-]+", "", str(ident or ""))
    return ident[:40] or "media"


class ExtractError(Exception):
    """Erreur affichée telle quelle à l'utilisateur."""


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": BROWSER_UA,
        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
    })
    return s


SESSION = new_session()


def safe_name(text: str, max_len: int = 60) -> str:
    text = re.sub(r"[^\w.-]+", "_", text or "", flags=re.UNICODE).strip("._")
    return (text or "media")[:max_len]


def media_type_for(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    if ext in AUDIO_EXT:
        return "audio"
    return None


def cookie_file(platform: str) -> Path | None:
    """cookies/<plateforme>.txt, au format Netscape (exporté depuis le navigateur)."""
    p = COOKIES_DIR / f"{platform}.txt"
    return p if p.is_file() and p.stat().st_size > 0 else None


# --------------------------------------------------------------------------- jobs

@dataclass
class Item:
    id: str
    path: Path | None
    type: str
    filename: str
    section: str = ""
    handle: str = ""  # pseudo propre à ce média (ex. publication citée sur X)
    ident: str = ""   # identifiant propre à ce média (ex. id d'un snap)
    remote_url: str = ""   # média servi en direct depuis le CDN (Instagram)
    thumb_url: str = ""    # miniature légère pour la planche
    fixed_name: bool = False
    extra: dict = field(default_factory=dict)

    def to_dict(self, job_id: str) -> dict:
        size = self.path.stat().st_size if self.path and self.path.exists() else 0
        d = {
            "id": self.id,
            "type": self.type,
            "filename": self.filename,
            "section": self.section,
            "size": size,
            "url": f"/media/{job_id}/{self.id}",
            "download": f"/media/{job_id}/{self.id}?dl=1",
            "thumb": f"/thumb/{job_id}/{self.id}" if self.thumb_url else None,
        }
        d.update(self.extra)
        return d


@dataclass
class Job:
    id: str
    dir: Path
    platform: str
    label: str = ""
    title: str = ""
    author: str = ""
    handle: str = ""   # pseudo de l'auteur -> utilisé dans les noms de fichiers
    post_id: str = ""  # identifiant de la publication
    notes: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    extra: dict = field(default_factory=dict)  # état propre à une plateforme (profil Instagram…)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_file(self, path: Path, section: str = "", type_: str | None = None,
                 filename: str | None = None, handle: str = "", ident: str = "") -> Item | None:
        kind = type_ or media_type_for(path)
        if kind is None or not path.exists() or path.stat().st_size == 0:
            return None
        item = Item(uuid.uuid4().hex[:10], path, kind, filename or path.name, section, handle, ident)
        with self._lock:
            self.items.append(item)
        return item

    def add_remote(self, url: str, type_: str, filename: str, section: str = "",
                   thumb_url: str = "", extra: dict | None = None) -> Item:
        item = Item(uuid.uuid4().hex[:10], None, type_, filename, section,
                    remote_url=url, thumb_url=thumb_url, fixed_name=True, extra=extra or {})
        with self._lock:
            self.items.append(item)
        return item

    def add_folder(self, folder: Path, section: str = "") -> list[Item]:
        added = []
        if not folder.exists():
            return added
        for p in sorted(folder.rglob("*")):
            if p.is_file() and p.suffix.lower() not in IGNORED_EXT:
                it = self.add_file(p, section)
                if it:
                    added.append(it)
        return added

    def subdir(self, prefix: str) -> Path:
        d = self.dir / f"{prefix}_{uuid.uuid4().hex[:6]}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def base_name(self, handle: str = "", ident: str = "") -> str:
        """pseudo_reseau_identifiant"""
        return "_".join([
            clean_handle(handle or self.handle),
            NETWORK_TAG.get(self.platform, self.platform),
            clean_ident(ident or self.post_id),
        ])

    def finalize_names(self) -> None:
        """Renomme chaque média en pseudo_reseau_identifiant[_01].ext (noms de téléchargement)."""
        groups: dict[str, list[Item]] = {}
        for it in self.items:
            if it.fixed_name:
                continue
            groups.setdefault(self.base_name(it.handle, it.ident), []).append(it)
        for base, items in groups.items():
            for n, it in enumerate(items, 1):
                ext = (it.path.suffix if it.path else "").lower().replace(".jpeg", ".jpg")
                it.filename = f"{base}{ext}" if len(items) == 1 else f"{base}_{n:02d}{ext}"

    def to_dict(self) -> dict:
        return {
            "job": self.id,
            "platform": self.platform,
            "label": self.label,
            "title": self.title,
            "author": self.author,
            "handle": clean_handle(self.handle) if self.handle else "",
            "notes": self.notes,
            "items": [i.to_dict(self.id) for i in self.items],
            "zip": f"/zip/{self.id}" if len(self.items) > 1 else None,
        }


JOBS: dict[str, Job] = {}
_JOBS_LOCK = threading.Lock()


def new_job(platform: str, label: str = "") -> Job:
    job_id = uuid.uuid4().hex[:12]
    d = TEMP_DIR / job_id
    d.mkdir(parents=True, exist_ok=True)
    job = Job(job_id, d, platform, label)
    with _JOBS_LOCK:
        JOBS[job_id] = job
    return job


def drop_job(job: Job) -> None:
    with _JOBS_LOCK:
        JOBS.pop(job.id, None)
    shutil.rmtree(job.dir, ignore_errors=True)


def cleanup_old_jobs() -> None:
    now = time.time()
    with _JOBS_LOCK:
        old = [j for j in JOBS.values() if now - j.created > JOB_TTL_SECONDS]
    for j in old:
        drop_job(j)
    # dossiers orphelins (serveur relancé)
    if TEMP_DIR.exists():
        for d in TEMP_DIR.iterdir():
            if d.is_dir() and d.name not in JOBS and now - d.stat().st_mtime > JOB_TTL_SECONDS:
                shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ HTTP direct

def download_url(job: Job, url: str, stem: str, section: str = "",
                 headers: dict | None = None, type_hint: str | None = None,
                 session: requests.Session | None = None,
                 handle: str = "", ident: str = "") -> Item | None:
    """Télécharge une URL directe (CDN) dans le dossier du job."""
    s = session or SESSION
    with s.get(url, headers=headers or {}, stream=True, timeout=(10, 60)) as r:
        if r.status_code >= 400:
            raise ExtractError(f"Le serveur du média a refusé le téléchargement (HTTP {r.status_code}).")
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = CONTENT_TYPE_EXT.get(ctype) or mimetypes.guess_extension(ctype or "") or ""
        if not ext:
            ext = {"video": ".mp4", "image": ".jpg", "audio": ".mp3"}.get(type_hint or "", ".bin")
        path = job.dir / f"{safe_name(stem)}{ext}"
        with open(path, "wb") as f:
            for chunk in r.iter_content(chunk_size=256 * 1024):
                if chunk:
                    f.write(chunk)
    return job.add_file(path, section, handle=handle, ident=ident)


def download_many(job: Job, specs: list[dict], workers: int = 6) -> list[Item]:
    """specs = [{url, stem, section, type_hint, headers}] — garde l'ordre d'origine."""
    results: list[Item | None] = [None] * len(specs)
    errors: list[str] = []

    def run(i: int, spec: dict) -> None:
        try:
            results[i] = download_url(job, spec["url"], spec["stem"], spec.get("section", ""),
                                      spec.get("headers"), spec.get("type_hint"),
                                      handle=spec.get("handle", ""), ident=spec.get("ident", ""))
        except Exception as e:  # un média raté ne doit pas tout bloquer
            errors.append(str(e))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, spec in enumerate(specs):
            pool.submit(run, i, spec)

    items = [r for r in results if r]
    # Réordonne job.items dans l'ordre des specs (les threads finissent dans le désordre)
    order = {it.id: n for n, it in enumerate(items)}
    with job._lock:
        job.items.sort(key=lambda it: order.get(it.id, -1))
    if errors and not items:
        raise ExtractError(errors[0])
    if errors:
        job.notes.append(f"{len(errors)} média(s) n'ont pas pu être récupérés.")
    return items


# ---------------------------------------------------------------------- yt-dlp

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _clean_err(msg: str) -> str:
    msg = _ANSI.sub("", str(msg)).replace("ERROR: ", "").strip()
    return msg.splitlines()[-1] if msg else "erreur inconnue"


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def ytdlp_download(job: Job, url: str, section: str = "", cookiefile: Path | None = None) -> dict:
    try:
        import yt_dlp
    except ImportError as e:
        raise ExtractError("yt-dlp n'est pas installé : relance lancer.bat.") from e

    out = job.subdir("ytdlp")
    ffmpeg = has_ffmpeg()
    opts = {
        "outtmpl": str(out / "%(uploader_id,uploader,extractor)s_%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "restrictfilenames": True,
        "windowsfilenames": True,
        "retries": 3,
        "socket_timeout": 30,
        # Meilleure qualité dispo ; à résolution égale on préfère le H.264 (lisible partout).
        "format": "bv*+ba/b" if ffmpeg else "b",
        "format_sort": ["res", "vcodec:h264", "acodec:aac"],
        "merge_output_format": "mp4",
    }
    if cookiefile:
        opts["cookiefile"] = str(cookiefile)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True) or {}
    except Exception as e:
        raise ExtractError(f"yt-dlp : {_clean_err(e)}") from e

    job.add_folder(out, section)
    return info


# ------------------------------------------------------------------- gallery-dl

def gallerydl_available() -> bool:
    return importlib.util.find_spec("gallery_dl") is not None


def gallerydl_download(job: Job, url: str, section: str = "", cookiefile: Path | None = None,
                       options: list[str] | None = None, timeout: int = 180) -> list[Item]:
    if not gallerydl_available():
        raise ExtractError("gallery-dl n'est pas installé : relance lancer.bat.")
    out = job.subdir("gdl")
    cmd = [sys.executable, "-m", "gallery_dl", "-D", str(out), "--no-mtime", "--write-metadata"]
    if cookiefile:
        cmd += ["--cookies", str(cookiefile)]
    for opt in options or []:
        cmd += ["-o", opt]
    cmd.append(url)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as e:
        raise ExtractError("gallery-dl a mis trop de temps à répondre.") from e

    items = job.add_folder(out, section)
    if not items:
        err = (proc.stderr or proc.stdout or "").strip()
        lines = [l for l in err.splitlines() if "error" in l.lower()] or err.splitlines()
        raise ExtractError(f"gallery-dl : {lines[-1] if lines else 'aucun média trouvé'}")
    return items


def gdl_meta(item: Item) -> dict:
    """Métadonnées écrites par gallery-dl à côté du fichier (fichier.ext.json)."""
    import json
    for p in (item.path.with_name(item.path.name + ".json"), item.path.with_suffix(".json")):
        if p.is_file():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return {}
    return {}


def gdl_handle(items: list[Item]) -> str:
    """Retrouve le pseudo de l'auteur dans les métadonnées gallery-dl."""
    for it in items:
        meta = gdl_meta(it)
        for key in ("username", "owner_username", "uniqueId", "screen_name", "nick"):
            val = meta.get(key)
            if isinstance(val, str) and val:
                return val
        for key in ("author", "user", "owner"):
            val = meta.get(key)
            if isinstance(val, dict):
                for sub in ("uniqueId", "username", "name", "nick"):
                    if isinstance(val.get(sub), str) and val[sub]:
                        return val[sub]
    return ""


def tool_versions() -> dict:
    out = {"ffmpeg": has_ffmpeg()}
    try:
        import yt_dlp.version
        out["yt_dlp"] = yt_dlp.version.__version__
    except Exception:
        out["yt_dlp"] = None
    try:
        from importlib.metadata import version
        out["gallery_dl"] = version("gallery-dl")
    except Exception:
        out["gallery_dl"] = None
    out["cookies"] = sorted(p.stem for p in COOKIES_DIR.glob("*.txt")) if COOKIES_DIR.exists() else []
    return out
