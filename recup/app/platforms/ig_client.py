"""Client Instagram connecté avec la session de ton compte secondaire.

On appelle les mêmes adresses que le site web instagram.com quand tu es connecté
(profil, stories, à la une, publications, reels), avec les cookies de ton compte.
Pour Instagram, c'est exactement comme si tu naviguais sur le site depuis ton PC.

Bonnes pratiques intégrées pour éviter les blocages :
  - une requête à la fois, avec une pause entre deux appels ;
  - rien n'est chargé tant que tu n'ouvres pas l'onglet (publications, reels…) ;
  - les cookies renouvelés par Instagram sont réenregistrés automatiquement.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import threading
import time
from pathlib import Path
from urllib.parse import unquote

import requests

from ..common import BASE_DIR, BROWSER_UA, COOKIES_DIR, ExtractError

# Session du compte secondaire, utilisée automatiquement au démarrage.
# Elle n'est PAS écrite dans le code (pour pouvoir publier le projet sur GitHub) :
# elle est lue dans le fichier .env à la racine du projet (ignoré par git),
# ou dans la variable d'environnement IG_SESSIONID sur un hébergeur.
# Si elle expire : colle un nouveau sessionid via le bouton « Compte Instagram » du site.
def _read_env_sessionid() -> str:
    val = os.environ.get("IG_SESSIONID", "").strip()
    env_file = BASE_DIR / ".env"
    if not val and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("IG_SESSIONID="):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
    return val


SESSIONID_PAR_DEFAUT = _read_env_sessionid()

SESSION_FILE = COOKIES_DIR / "instagram_session.json"
NETSCAPE_FILE = COOKIES_DIR / "instagram.txt"  # utilisé par yt-dlp / gallery-dl en secours
BASE = "https://www.instagram.com"
APP_ID = "936619743392459"
MIN_INTERVAL = 1.0  # secondes minimum entre deux appels à Instagram

KEEP_COOKIES = ("sessionid", "csrftoken", "ds_user_id", "mid", "ig_did", "rur", "datr", "ig_nrcb", "shbid", "shbts")
SHORTCODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


class IGAuthError(ExtractError):
    """Session absente, expirée ou refusée."""


class IGRateLimit(ExtractError):
    """Instagram demande de ralentir."""


# ----------------------------------------------------------------- cookies

def parse_cookie_input(text: str) -> dict:
    """Accepte : la valeur seule de sessionid, une ligne « a=b; c=d », ou un fichier cookies.txt."""
    text = (text or "").strip().strip('"').strip("'")
    cookies: dict[str, str] = {}
    if not text:
        return cookies
    if "\t" in text:  # format Netscape (cookies.txt)
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("#HttpOnly_"):
                line = line[len("#HttpOnly_"):]
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7 and "instagram" in parts[0]:
                cookies[parts[5].strip()] = parts[6].strip()
    elif "=" in text:
        text = re.sub(r"^cookie:\s*", "", text, flags=re.I)
        for part in re.split(r";\s*", text):
            if "=" in part:
                k, v = part.split("=", 1)
                cookies[k.strip()] = v.strip()
    else:
        cookies["sessionid"] = text
    cookies = {k: v for k, v in cookies.items() if k in KEEP_COOKIES and v}
    sid = cookies.get("sessionid", "")
    if sid and "ds_user_id" not in cookies:
        m = re.match(r"^(\d+)", unquote(sid))
        if m:
            cookies["ds_user_id"] = m.group(1)
    return cookies


def write_netscape(cookies: dict) -> None:
    lines = ["# Netscape HTTP Cookie File", "# Généré par Récup depuis ta session Instagram"]
    expiry = str(int(time.time()) + 365 * 24 * 3600)
    for k, v in cookies.items():
        lines.append("\t".join([".instagram.com", "TRUE", "/", "TRUE", expiry, k, v]))
    NETSCAPE_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------ utilitaires

def shortcode_to_pk(code: str) -> str | None:
    code = code[:11]  # les liens de comptes privés ajoutent parfois un suffixe
    n = 0
    for ch in code:
        i = SHORTCODE_ALPHABET.find(ch)
        if i < 0:
            return None
        n = n * 64 + i
    return str(n)


def decode_share_highlight(token: str) -> str | None:
    """Liens instagram.com/s/<base64> : contiennent « highlight:<id> »."""
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8", "ignore")
    except Exception:
        return None
    m = re.search(r"highlight:(\d+)", raw)
    return m.group(1) if m else None


def _best_image(item: dict) -> tuple[str | None, str | None]:
    """(url pleine qualité, url miniature ~480 px)"""
    cands = (item.get("image_versions2") or {}).get("candidates") or []
    cands = [c for c in cands if c.get("url")]
    if not cands:
        return None, None
    cands.sort(key=lambda c: (c.get("width") or 0) * (c.get("height") or 0), reverse=True)
    full = cands[0]["url"]
    small = [c for c in cands if (c.get("width") or 0) >= 320]
    thumb = (min(small, key=lambda c: c.get("width") or 0) if small else cands[-1])["url"]
    return full, thumb


def _best_video(item: dict) -> str | None:
    vids = [v for v in item.get("video_versions") or [] if v.get("url")]
    if not vids:
        return None
    return max(vids, key=lambda v: (v.get("width") or 0) * (v.get("height") or 0))["url"]


def media_entries(item: dict, ident_mode: str = "code") -> list[dict]:
    """Transforme un média Instagram (photo, vidéo, carrousel) en liste de fichiers."""
    owner = (item.get("user") or item.get("owner") or {}).get("username", "")
    if ident_mode == "pk":
        ident = str(item.get("pk") or str(item.get("id", "")).split("_")[0])
    else:
        ident = item.get("code") or str(item.get("pk") or "")
    subs = item.get("carousel_media") or [item]
    out = []
    for sub in subs:
        video = _best_video(sub)
        image, thumb = _best_image(sub)
        url = video or image
        if not url:
            continue
        out.append({
            "type": "video" if video else "image",
            "url": url,
            "thumb": thumb or image,
            "handle": owner,
            "ident": ident,
            "taken_at": item.get("taken_at"),
        })
    for n, e in enumerate(out, 1):
        e["index"] = n if len(out) > 1 else 0
    return out


# ------------------------------------------------------------------ client

class IGClient:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_call = 0.0
        self._user_cache: dict[str, tuple[float, dict]] = {}
        self.username = ""
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": BROWSER_UA,
            "Accept": "*/*",
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
            "X-IG-App-ID": APP_ID,
            "X-ASBD-ID": "129477",
            "X-IG-WWW-Claim": "0",
            "X-Requested-With": "XMLHttpRequest",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Referer": BASE + "/",
        })
        self.load()

    # ---------- session
    @property
    def connected(self) -> bool:
        return bool(self.session.cookies.get("sessionid", domain=".instagram.com"))

    def _set_cookies(self, cookies: dict) -> None:
        self.session.cookies.clear()
        for k, v in cookies.items():
            self.session.cookies.set(k, v, domain=".instagram.com", path="/")

    def _cookie_dict(self) -> dict:
        out = {}
        for c in self.session.cookies:
            if "instagram" in (c.domain or "") and c.name in KEEP_COOKIES:
                out[c.name] = c.value
        return out

    def load(self) -> None:
        # 1) session enregistrée par le site (plus récente, cookies renouvelés)
        if SESSION_FILE.is_file():
            try:
                data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
                if data.get("logged_out"):
                    return  # tu as cliqué sur « Déconnecter » : on respecte ce choix
                if (data.get("cookies") or {}).get("sessionid"):
                    self._set_cookies(data["cookies"])
                    self.username = data.get("username", "")
                    return
            except Exception:
                pass
        # 2) sinon, le sessionid écrit dans le code
        if SESSIONID_PAR_DEFAUT:
            self._set_cookies(parse_cookie_input(SESSIONID_PAR_DEFAUT))

    def save(self) -> None:
        COOKIES_DIR.mkdir(parents=True, exist_ok=True)
        cookies = self._cookie_dict()
        SESSION_FILE.write_text(json.dumps({"username": self.username, "cookies": cookies,
                                            "saved_at": int(time.time())}, indent=2), encoding="utf-8")
        write_netscape(cookies)

    def logout(self) -> None:
        self.session.cookies.clear()
        self.username = ""
        self._user_cache.clear()
        try:
            NETSCAPE_FILE.unlink()
        except FileNotFoundError:
            pass
        # On garde une trace, sinon le sessionid du code reviendrait au prochain démarrage
        COOKIES_DIR.mkdir(parents=True, exist_ok=True)
        SESSION_FILE.write_text(json.dumps({"logged_out": True}), encoding="utf-8")

    def ensure_username(self) -> None:
        """Récupère le pseudo du compte si on ne le connaît pas encore (session du code)."""
        if self.connected and not self.username:
            try:
                self.username = self.whoami()
                self.save()
            except ExtractError:
                pass

    def connect(self, text: str) -> str:
        cookies = parse_cookie_input(text)
        if not cookies.get("sessionid"):
            raise IGAuthError("Je ne trouve pas de « sessionid » dans ce que tu as collé.")
        old = self._cookie_dict(), self.username
        self._set_cookies(cookies)
        try:
            self.username = self.whoami()
        except ExtractError as e:
            self._set_cookies(old[0])
            self.username = old[1]
            if isinstance(e, IGAuthError) and "vérification" not in str(e):
                raise IGAuthError("Instagram refuse ce sessionid : il est faux ou expiré. "
                                  "Reconnecte-toi au compte secondaire dans le navigateur et recopie-le.") from e
            raise
        self.save()
        return self.username

    # ---------- HTTP
    def _throttle(self) -> None:
        wait = self._last_call + MIN_INTERVAL + random.uniform(0, 0.4) - time.time()
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.time()

    def _call(self, method: str, path: str, params=None, data=None, referer: str | None = None) -> dict:
        if not self.connected:
            raise IGAuthError("Connecte ton compte Instagram secondaire (bouton « Compte Instagram » en haut).")
        headers = {}
        csrf = self.session.cookies.get("csrftoken", domain=".instagram.com")
        if csrf:
            headers["X-CSRFToken"] = csrf
        if referer:
            headers["Referer"] = referer
        if method == "POST":
            headers["Origin"] = BASE
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        before = self._cookie_dict()
        with self._lock:
            self._throttle()
            try:
                r = self.session.request(method, BASE + path, params=params, data=data,
                                         headers=headers, timeout=(10, 30), allow_redirects=False)
            except requests.RequestException as e:
                raise ExtractError("Instagram ne répond pas (connexion internet ?).") from e
        if self._cookie_dict() != before:
            try:
                self.save()  # Instagram renouvelle ses cookies : on garde les nouveaux
            except Exception:
                pass
        return self._parse(r)

    @staticmethod
    def _parse(r: requests.Response) -> dict:
        try:
            body = r.json()
        except ValueError:
            body = None
        msg = (body or {}).get("message", "") if isinstance(body, dict) else ""
        if r.status_code in (301, 302) or (body is None and "login" in (r.headers.get("Location", "") + r.text[:2000]).lower()):
            raise IGAuthError("Session Instagram expirée : reconnecte ton compte secondaire.")
        if msg == "checkpoint_required" or "challenge" in msg:
            raise IGAuthError("Instagram demande une vérification : ouvre le compte secondaire dans ton "
                              "navigateur, valide la vérification, puis recolle le sessionid.")
        if r.status_code == 401 or msg in ("login_required", "user_has_logged_out") or (isinstance(body, dict) and body.get("require_login")):
            raise IGAuthError("Session Instagram expirée : reconnecte ton compte secondaire.")
        if r.status_code == 429 or "wait a few minutes" in msg.lower() or msg == "rate_limited":
            raise IGRateLimit("Instagram demande de ralentir. Attends 10 à 15 minutes avant de recommencer.")
        if r.status_code == 404:
            raise ExtractError("Introuvable sur Instagram (compte supprimé, lien faux ou contenu retiré).")
        if "not authorized" in msg.lower() or msg == "Not authorized to view user":
            raise ExtractError("Compte privé : ton compte secondaire doit être abonné pour voir son contenu.")
        if r.status_code >= 400 or body is None:
            detail = msg or f"HTTP {r.status_code}"
            raise ExtractError(f"Instagram a refusé la requête ({detail}).")
        if isinstance(body, dict) and body.get("status") == "fail":
            raise ExtractError(f"Instagram a refusé la requête ({msg or 'erreur inconnue'}).")
        return body

    def get(self, path, params=None, referer=None) -> dict:
        return self._call("GET", path, params=params, referer=referer)

    def post(self, path, data=None, referer=None) -> dict:
        return self._call("POST", path, data=data, referer=referer)

    # ---------- endpoints
    def whoami(self) -> str:
        ds = self.session.cookies.get("ds_user_id", domain=".instagram.com") or ""
        attempts = [
            ("/api/v1/accounts/edit/web_form_data/", lambda b: (b.get("form_data") or {}).get("username")),
            ("/api/v1/accounts/current_user/?edit=true", lambda b: (b.get("user") or {}).get("username")),
        ]
        if ds:
            attempts.append((f"/api/v1/users/{ds}/info/", lambda b: (b.get("user") or {}).get("username")))
        last: Exception | None = None
        for path, pick in attempts:
            try:
                name = pick(self.get(path))
                if name:
                    return name
            except (IGAuthError, IGRateLimit):
                raise
            except ExtractError as e:
                last = e
        # Session acceptée mais nom introuvable : on garde l'id
        return f"id {ds}" if ds else "compte connecté"

    def user(self, username: str) -> dict:
        key = username.lower()
        hit = self._user_cache.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        body = self.get("/api/v1/users/web_profile_info/", params={"username": username},
                        referer=f"{BASE}/{username}/")
        user = (body.get("data") or {}).get("user")
        if not user:
            raise ExtractError(f"Le compte @{username} n'existe pas.")
        self._user_cache[key] = (time.time(), user)
        return user

    def reels_media(self, reel_id: str, referer: str) -> list[dict]:
        body = self.get("/api/v1/feed/reels_media/", params={"reel_ids": reel_id}, referer=referer)
        reels = body.get("reels") or {}
        reel = reels.get(str(reel_id))
        if not reel:
            for r in body.get("reels_media") or []:
                if str(r.get("id")) == str(reel_id):
                    reel = r
                    break
        return (reel or {}).get("items") or []

    def stories(self, user_id: str, username: str) -> list[dict]:
        return self.reels_media(str(user_id), f"{BASE}/stories/{username}/")

    def highlights(self, user_id: str, username: str) -> list[dict]:
        body = self.get(f"/api/v1/highlights/{user_id}/highlights_tray/", referer=f"{BASE}/{username}/")
        out = []
        for h in body.get("tray") or []:
            hid = str(h.get("id", "")).replace("highlight:", "")
            cover = ((h.get("cover_media") or {}).get("cropped_image_version") or {}).get("url") \
                or ((h.get("cover_media") or {}).get("full_image_version") or {}).get("url")
            out.append({"id": hid, "title": h.get("title") or "Sans titre",
                        "cover": cover, "count": h.get("media_count")})
        return out

    def highlight_items(self, highlight_id: str) -> list[dict]:
        return self.reels_media(f"highlight:{highlight_id}", f"{BASE}/stories/highlights/{highlight_id}/")

    def posts(self, user_id: str, username: str, max_id: str | None = None) -> tuple[list[dict], str | None]:
        params = {"count": 12}
        if max_id:
            params["max_id"] = max_id
        body = self.get(f"/api/v1/feed/user/{user_id}/", params=params, referer=f"{BASE}/{username}/")
        nxt = body.get("next_max_id") if body.get("more_available") else None
        return body.get("items") or [], nxt

    def reels(self, user_id: str, username: str, max_id: str | None = None) -> tuple[list[dict], str | None]:
        data = {"target_user_id": user_id, "page_size": 12, "include_feed_video": "true"}
        if max_id:
            data["max_id"] = max_id
        body = self.post("/api/v1/clips/user/", data=data, referer=f"{BASE}/{username}/reels/")
        items = [x.get("media") or x for x in body.get("items") or []]
        paging = body.get("paging_info") or {}
        nxt = paging.get("max_id") if paging.get("more_available") else None
        return items, nxt

    def media(self, shortcode: str) -> dict:
        pk = shortcode_to_pk(shortcode)
        if not pk:
            raise ExtractError("Lien de publication Instagram invalide.")
        body = self.get(f"/api/v1/media/{pk}/info/", referer=f"{BASE}/p/{shortcode}/")
        items = body.get("items") or []
        if not items:
            raise ExtractError("Publication introuvable (supprimée ou compte privé).")
        return items[0]


CLIENT = IGClient()
