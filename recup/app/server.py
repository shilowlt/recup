"""Serveur web : sert la page et l'API (détection, récupération, fichiers, zip, Instagram)."""

from __future__ import annotations

import contextlib
import logging
import shutil
import threading
import time
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .common import (BASE_DIR, JOBS, SESSION, TEMP_DIR, ExtractError, cleanup_old_jobs, drop_job,
                     new_job, tool_versions)
from .detect import PLATFORM_NAMES, DetectionError, detect
from .platforms import EXTRACTORS
from .platforms.ig_client import CLIENT as IG
from .platforms.instagram import load_tab

log = logging.getLogger("social-dl")
STATIC_DIR = BASE_DIR / "static"
def cdn_headers(url: str) -> dict:
    if "snapchat" in url or "sc-cdn.net" in url:
        return {"Referer": "https://www.snapchat.com/", "Accept": "*/*"}
    return {"Referer": "https://www.instagram.com/", "Accept": "*/*"}


def _error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _job(request: Request):
    job = JOBS.get(request.path_params.get("job") or request.query_params.get("job", ""))
    if job:
        job.created = time.time()  # tant qu'on s'en sert, il n'expire pas
    return job


def _item(job, item_id: str):
    return next((i for i in job.items if i.id == item_id), None) if job else None


# --------------------------------------------------------------------- API

async def api_detect(request: Request) -> JSONResponse:
    q = request.query_params.get("q", "")
    try:
        det = detect(q)
    except DetectionError as e:
        return JSONResponse({"ok": False, "error": str(e)})
    return JSONResponse({"ok": True, **det.to_dict(), "platform_name": PLATFORM_NAMES[det.platform]})


async def api_resolve(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return _error("Requête invalide.")
    try:
        det = detect(str(body.get("input", "")))
    except DetectionError as e:
        return _error(str(e))

    job = new_job(det.platform, det.label)
    try:
        await run_in_threadpool(EXTRACTORS[det.platform], det, job)
    except ExtractError as e:
        drop_job(job)
        return _error(str(e), 422)
    except Exception as e:  # bug ou changement côté plateforme
        traceback.print_exc()
        drop_job(job)
        return _error(f"Erreur inattendue ({type(e).__name__}) : {e}", 500)

    public = job.extra.get("public") or {}
    if not job.items and public.get("view") != "profile":
        drop_job(job)
        return _error("Aucun média trouvé à cette adresse.", 422)
    job.handle = job.handle or det.handle
    job.post_id = job.post_id or det.ident
    job.finalize_names()
    data = job.to_dict()
    data.update(public)
    data["platform_name"] = PLATFORM_NAMES[det.platform]
    return JSONResponse(data)


async def api_status(request: Request) -> JSONResponse:
    data = tool_versions()
    if IG.connected and not IG.username:
        await run_in_threadpool(IG.ensure_username)
    data["instagram"] = {"connected": IG.connected, "username": IG.username}
    return JSONResponse(data)


# ------------------------------------------------------- compte Instagram

async def ig_session(request: Request) -> JSONResponse:
    if request.method == "DELETE":
        IG.logout()
        return JSONResponse({"connected": False})
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            return _error("Requête invalide.")
        try:
            username = await run_in_threadpool(IG.connect, str(body.get("cookie", "")))
        except ExtractError as e:
            return _error(str(e), 422)
        return JSONResponse({"connected": True, "username": username})
    return JSONResponse({"connected": IG.connected, "username": IG.username})


async def ig_tab(request: Request) -> JSONResponse:
    job = _job(request)
    if not job:
        return _error("Ce profil a expiré, relance la recherche.", 404)
    tab = request.query_params.get("tab", "")
    try:
        data = await run_in_threadpool(load_tab, job, tab, request.query_params.get("id"))
    except ExtractError as e:
        return _error(str(e), 422)
    except Exception as e:
        traceback.print_exc()
        return _error(f"Erreur inattendue ({type(e).__name__}) : {e}", 500)
    return JSONResponse(data)


# ----------------------------------------------------------- fichiers

def _proxy(url: str, request: Request, filename: str | None = None) -> Response:
    """Relaie un média distant (CDN) en gardant la lecture par morceaux (Range) pour les vidéos."""
    headers = cdn_headers(url)
    rng = request.headers.get("range")
    if rng:
        headers["Range"] = rng
    try:
        r = SESSION.get(url, headers=headers, stream=True, timeout=(10, 60))
    except Exception:
        return _error("Le média ne répond pas, réessaie.", 502)
    if r.status_code >= 400:
        r.close()
        msg = "Le lien du média a expiré : relance la recherche." if r.status_code in (403, 410) else \
            f"Le média n'a pas pu être chargé (HTTP {r.status_code})."
        return _error(msg, 502)
    out = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"}
    for h in ("Content-Type", "Content-Length", "Content-Range"):
        if r.headers.get(h):
            out[h] = r.headers[h]
    if filename:
        out["Content-Disposition"] = f'attachment; filename="{filename}"'
    return StreamingResponse(r.iter_content(64 * 1024), status_code=r.status_code,
                             headers=out, background=BackgroundTask(r.close))


async def media(request: Request):
    job = _job(request)
    if not job:
        return _error("Ce média a expiré, relance la recherche.", 404)
    item = _item(job, request.path_params["item"])
    if not item:
        return _error("Fichier introuvable.", 404)
    dl = bool(request.query_params.get("dl"))
    if item.path and item.path.exists():
        return FileResponse(item.path, filename=item.filename if dl else None)
    if item.remote_url:
        return await run_in_threadpool(_proxy, item.remote_url, request, item.filename if dl else None)
    return _error("Fichier introuvable.", 404)


async def thumb(request: Request):
    job = _job(request)
    item = _item(job, request.path_params["item"])
    if not item:
        return _error("Miniature introuvable.", 404)
    if item.thumb_url:
        return await run_in_threadpool(_proxy, item.thumb_url, request)
    if item.path and item.path.exists() and item.type == "image":
        return FileResponse(item.path)
    return _error("Miniature introuvable.", 404)


async def igimg(request: Request):
    """Photo de profil et couvertures des stories à la une."""
    job = _job(request)
    covers = ((job.extra.get("ig") or {}).get("covers") or {}) if job else {}
    url = covers.get(request.path_params["key"])
    if not url:
        return _error("Image introuvable.", 404)
    return await run_in_threadpool(_proxy, url, request)


def _fetch_local(job, item) -> None:
    """Télécharge un média distant sur le disque (nécessaire pour le zip)."""
    if item.path and item.path.exists():
        return
    path = job.dir / item.filename
    with SESSION.get(item.remote_url, headers=cdn_headers(item.remote_url), stream=True, timeout=(10, 120)) as r:
        if r.status_code >= 400:
            raise ExtractError(f"{item.filename} : le lien a expiré, relance la recherche.")
        with open(path, "wb") as f:
            for chunk in r.iter_content(256 * 1024):
                f.write(chunk)
    item.path = path


def _build_zip(job, section: str | None) -> Path:
    items = [i for i in job.items if section is None or i.section == section]
    if not items:
        raise ExtractError("Rien à mettre dans le zip.")
    remote = [i for i in items if not (i.path and i.path.exists())]
    if remote:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda it: _fetch_local(job, it), remote))
    suffix = ""
    if section:
        import unicodedata
        plain = unicodedata.normalize("NFKD", section.replace("hl:", "alaune")).encode("ascii", "ignore").decode()
        suffix = "_" + "".join(ch if ch.isalnum() else "_" for ch in plain).strip("_")[:40]
        while "__" in suffix:
            suffix = suffix.replace("__", "_")
    name = f"{job.base_name()}{suffix}_{len(items)}"
    path = job.dir / f"{name}.zip"
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        used: set[str] = set()
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as z:
            for it in items:
                arc, n = it.filename, 1
                while arc in used:  # sécurité : noms en double
                    stem, dot, ext = it.filename.rpartition(".")
                    arc = f"{stem}_{n}.{ext}" if dot else f"{it.filename}_{n}"
                    n += 1
                used.add(arc)
                z.write(it.path, arc)
        tmp.replace(path)
    return path


async def zip_all(request: Request):
    job = _job(request)
    if not job:
        return _error("Ces médias ont expiré, relance la recherche.", 404)
    section = request.query_params.get("section")
    try:
        path = await run_in_threadpool(_build_zip, job, section)
    except ExtractError as e:
        return _error(str(e), 422)
    return FileResponse(path, filename=path.name)


# --------------------------------------------------------------- démarrage

def _janitor() -> None:
    while True:
        time.sleep(600)
        try:
            cleanup_old_jobs()
        except Exception:
            traceback.print_exc()


@contextlib.asynccontextmanager
async def lifespan(app):
    shutil.rmtree(TEMP_DIR, ignore_errors=True)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_janitor, daemon=True).start()
    yield
    shutil.rmtree(TEMP_DIR, ignore_errors=True)


app = Starlette(
    routes=[
        Route("/api/detect", api_detect),
        Route("/api/resolve", api_resolve, methods=["POST"]),
        Route("/api/status", api_status),
        Route("/api/ig/session", ig_session, methods=["GET", "POST", "DELETE"]),
        Route("/api/ig/tab", ig_tab),
        Route("/media/{job}/{item}", media),
        Route("/thumb/{job}/{item}", thumb),
        Route("/igimg/{job}/{key}", igimg),
        Route("/zip/{job}", zip_all),
        Mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static"),
    ],
    lifespan=lifespan,
)
