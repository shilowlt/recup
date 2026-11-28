"""Démarre le site : http://localhost:8000 sur le PC, et l'adresse réseau pour le téléphone."""

import os
import socket
import sys
import threading
import webbrowser

import uvicorn

PORT = int(os.environ.get("PORT", "8000"))


def lan_ip() -> str | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


if __name__ == "__main__":
    ip = lan_ip()
    print()
    print("  Recup est lance.")
    print(f"  Sur ce PC        : http://localhost:{PORT}")
    if ip:
        print(f"  Sur ton telephone: http://{ip}:{PORT}  (meme Wi-Fi)")
    print("  Pour arreter : ferme cette fenetre (ou Ctrl+C).")
    print()
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    uvicorn.run("app.server:app", host="0.0.0.0", port=PORT, log_level="warning")
