from . import instagram, snapchat, tiktok, twitter

EXTRACTORS = {
    "tiktok": tiktok.extract,
    "snapchat": snapchat.extract,
    "twitter": twitter.extract,
    "instagram": instagram.extract,
}
