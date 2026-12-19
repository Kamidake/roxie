import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse, JSONResponse
import uvicorn

DATA_FILE = Path(os.getenv("STREAMS_FILE", "streams.json"))
PLAYLIST_FILE = Path("playlist.m3u")
STATUS_FILE = Path("status.json")
REFRESH_SECONDS = int(os.getenv("REFRESH_SECONDS", "900"))
app = FastAPI(title="RoxieM3U Playlist Host")
lock = threading.Lock()

def valid_http_url(url):
    p = urlsplit(url or "")
    return p.scheme in ("http", "https") and bool(p.netloc)

def load_streams():
    if not DATA_FILE.exists():
        return []
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("streams.json must contain a JSON array")
    result = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url", "")).strip()
        name = str(item.get("name", "Live channel")).strip()
        if not valid_http_url(url) or url in seen:
            continue
        seen.add(url)
        result.append({
            "name": name or "Live channel",
            "url": url,
            "group": str(item.get("group", "Live")).strip() or "Live",
            "logo": str(item.get("logo", "")).strip(),
            "tvg_id": str(item.get("tvg_id", "")).strip(),
            "referer": str(item.get("referer", "")).strip(),
            "user_agent": str(item.get("user_agent", "")).strip(),
        })
    return result

def safe(value):
    return " ".join(str(value).replace('"', "'").split())

def build_playlist(streams):
    lines = ["#EXTM3U"]
    for s in streams:
        attrs = [
            f'tvg-id="{safe(s["tvg_id"])}"',
            f'tvg-name="{safe(s["name"])}"',
            f'tvg-logo="{safe(s["logo"])}"',
            f'group-title="{safe(s["group"])}"',
        ]
        lines.append(f'#EXTINF:-1 {" ".join(attrs)},{safe(s["name"])}')
        if s["referer"]:
            lines.append(f'#EXTVLCOPT:http-referrer={s["referer"]}')
        if s["user_agent"]:
            lines.append(f'#EXTVLCOPT:http-user-agent={s["user_agent"]}')
        lines.append(s["url"])
    return "\n".join(lines) + "\n"

def refresh():
    with lock:
        try:
            streams = load_streams()
            playlist = build_playlist(streams)
            PLAYLIST_FILE.write_text(playlist, encoding="utf-8")
            status = {
                "status": "ok",
                "updated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "stream_count": len(streams),
                "source_file": str(DATA_FILE),
                "note": "Only user-supplied, authorized stream URLs are included."
            }
            STATUS_FILE.write_text(json.dumps(status, indent=2), encoding="utf-8")
            return status
        except Exception as exc:
            status = {"status": "error", "error": str(exc)}
            STATUS_FILE.write_text(json.dumps(status, indent=2), encoding="utf-8")
            raise

def refresh_loop():
    while True:
        try:
            refresh()
        except Exception:
            pass
        time.sleep(max(60, REFRESH_SECONDS))

@app.on_event("startup")
def startup():
    threading.Thread(target=refresh_loop, daemon=True).start()

@app.get("/")
def home():
    return {"service": "RoxieM3U", "playlist": "/playlist.m3u", "status": "/status.json"}

@app.get("/playlist.m3u", response_class=PlainTextResponse)
def playlist():
    if not PLAYLIST_FILE.exists():
        refresh()
    return PlainTextResponse(PLAYLIST_FILE.read_text(encoding="utf-8"),
                             media_type="audio/x-mpegurl")

@app.get("/status.json")
def status():
    if not STATUS_FILE.exists():
        return refresh()
    return JSONResponse(json.loads(STATUS_FILE.read_text(encoding="utf-8")))

@app.get("/health")
def health():
    return {"ok": True}

@app.post("/refresh")
def manual_refresh():
    try:
        return refresh()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

if __name__ == "__main__":
    uvicorn.run("server:app", host="0.0.0.0", port=int(os.getenv("PORT", "10000")))
