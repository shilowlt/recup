"""Détection automatique du réseau social à partir d'un lien ou d'un pseudo Snapchat."""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from urllib.parse import urlparse


class DetectionError(ValueError):
    """Le texte saisi ne correspond à aucun format pris en charge."""


@dataclass
class Detection:
    platform: str  # tiktok | snapchat | twitter | instagram
    kind: str      # video | photo | story | short | profile | spotlight | post | reel
    url: str       # lien nettoyé
    ident: str = ""  # id de la publication ou pseudo
    label: str = ""  # texte affiché dans l'interface
    handle: str = ""  # pseudo de l'auteur quand on le connaît dès le lien

    def to_dict(self) -> dict:
        return asdict(self)


PLATFORM_NAMES = {
    "tiktok": "TikTok",
    "snapchat": "Snapchat",
    "twitter": "X / Twitter",
    "instagram": "Instagram",
}

# Pseudo Snapchat : 3 à 15 caractères officiellement, on tolère un peu plus large.
USERNAME_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9._-]{1,29})$")
URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.I)

TIKTOK_HOSTS = {"tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}
SNAP_HOSTS = {"snapchat.com", "story.snapchat.com", "t.snapchat.com"}
TWITTER_HOSTS = {
    "twitter.com", "x.com", "fxtwitter.com", "vxtwitter.com",
    "fixupx.com", "fixvx.com", "twittpr.com",
}
INSTA_HOSTS = {"instagram.com", "instagr.am", "ddinstagram.com"}
INSTA_RESERVED = {
    "explore", "accounts", "direct", "reels", "reel", "p", "tv", "stories", "about", "legal",
    "developer", "web", "api", "emails", "challenge", "privacy", "terms", "directory", "session",
    "graphql", "static", "data", "ar", "topics", "locations", "s",
}


def _clean_host(host: str) -> str:
    host = (host or "").lower()
    for prefix in ("www.", "mobile.", "m."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host


def _normalise_input(raw: str) -> str | None:
    """Renvoie une URL si le texte en contient une (ou ressemble à un lien sans https)."""
    text = (raw or "").strip()
    match = URL_IN_TEXT_RE.search(text)
    if match:
        return match.group(0).rstrip(").,;")
    if " " not in text and "/" in text and "." in text.split("/")[0]:
        return "https://" + text
    return None


def detect(raw: str) -> Detection:
    text = (raw or "").strip()
    if not text:
        raise DetectionError("Colle un lien, ou tape un pseudo Snapchat.")

    url = _normalise_input(text)
    if url is None:
        m = USERNAME_RE.match(text)
        if m:
            user = m.group(1)
            return Detection("snapchat", "profile", f"https://www.snapchat.com/add/{user}",
                             user, f"Story Snapchat de @{user}", user)
        raise DetectionError("Ce n'est ni un lien, ni un pseudo Snapchat valide.")

    parsed = urlparse(url)
    host = _clean_host(parsed.hostname or "")
    path = parsed.path or "/"

    # ---------------- TikTok ----------------
    if host in TIKTOK_HOSTS or host.endswith(".tiktok.com"):
        if host in {"vm.tiktok.com", "vt.tiktok.com"} or path.startswith("/t/"):
            return Detection("tiktok", "short", url, "", "Lien court TikTok")
        m = re.search(r"/@([^/]+)/(video|photo)/(\d+)", path)
        if m:
            kind = "photo" if m.group(2) == "photo" else "video"
            label = "Images TikTok" if kind == "photo" else "Vidéo TikTok"
            return Detection("tiktok", kind, url, m.group(3), f"{label} de @{m.group(1)}", m.group(1))
        m = re.search(r"/(?:@([^/]+)/)?story/(\d+)", path)
        if m:
            who = f" de @{m.group(1)}" if m.group(1) else ""
            return Detection("tiktok", "story", url, m.group(2), f"Story TikTok{who}", m.group(1) or "")
        m = re.search(r"/(?:v|embed(?:/v2)?)/(\d+)", path)
        if m:
            return Detection("tiktok", "video", url, m.group(1), "Vidéo TikTok")
        if re.fullmatch(r"/@[^/]+/?", path):
            raise DetectionError("C'est un profil TikTok : colle plutôt le lien d'une vidéo, d'un post photo ou d'une story.")
        raise DetectionError("Lien TikTok reconnu, mais pas son format (vidéo, photo ou story attendue).")

    # ---------------- Snapchat ----------------
    if host in SNAP_HOSTS or host.endswith(".snapchat.com"):
        if host == "t.snapchat.com":
            return Detection("snapchat", "short", url, "", "Lien court Snapchat")
        m = re.search(r"/spotlight/([^/?#]+)", path)
        if m:
            return Detection("snapchat", "spotlight", url, m.group(1), "Spotlight Snapchat")
        m = re.search(r"^/(?:add|s)/([A-Za-z0-9._-]+)", path) or re.search(r"^/@([A-Za-z0-9._-]+)", path)
        if m:
            user = m.group(1)
            return Detection("snapchat", "profile", f"https://www.snapchat.com/add/{user}",
                             user, f"Story Snapchat de @{user}", user)
        raise DetectionError("Lien Snapchat non reconnu. Tape directement le pseudo, ça marche aussi.")

    # ---------------- X / Twitter ----------------
    if host in TWITTER_HOSTS:
        m = re.search(r"/status(?:es)?/(\d+)", path)
        if m:
            user = path.strip("/").split("/")[0]
            if user in {"i", "status", "statuses"}:
                user = ""
            who = f" de @{user}" if user else ""
            return Detection("twitter", "post", f"https://x.com/i/status/{m.group(1)}",
                             m.group(1), f"Publication X{who}", user)
        raise DetectionError("Colle le lien d'une publication X (il contient /status/).")

    # ---------------- Instagram ----------------
    if host in INSTA_HOSTS:
        m = re.search(r"^/(?:([^/]+)/)?(p|reel|reels|tv)/([A-Za-z0-9_-]+)", path)
        if m:
            kind = "reel" if m.group(2) in {"reel", "reels", "tv"} else "post"
            label = "Reel Instagram" if kind == "reel" else "Publication Instagram"
            section = "reel" if kind == "reel" else "p"
            return Detection("instagram", kind, f"https://www.instagram.com/{section}/{m.group(3)}/",
                             m.group(3), label, m.group(1) or "")
        m = re.search(r"^/stories/highlights/(\d+)", path)
        if m:
            return Detection("instagram", "highlight", f"https://www.instagram.com/stories/highlights/{m.group(1)}/",
                             m.group(1), "Story à la une Instagram")
        m = re.search(r"^/s/([A-Za-z0-9_=-]+)", path)
        if m:
            return Detection("instagram", "share", url, m.group(1), "Story à la une Instagram")
        m = re.search(r"^/stories/([^/]+)(?:/(\d+))?", path)
        if m:
            return Detection("instagram", "story", url, m.group(2) or "",
                             f"Story Instagram de @{m.group(1)}", m.group(1))
        m = re.match(r"^/([A-Za-z0-9._]{1,30})/?(?:(?:reels|tagged|guides|channel)/?)?$", path)
        if m and m.group(1).lower() not in INSTA_RESERVED:
            user = m.group(1)
            return Detection("instagram", "profile", f"https://www.instagram.com/{user}/",
                             user, f"Profil Instagram de @{user}", user)
        raise DetectionError("Lien Instagram non reconnu (profil, publication, reel ou story attendu).")

    raise DetectionError("Ce site n'est pas pris en charge (TikTok, Snapchat, X et Instagram uniquement).")
