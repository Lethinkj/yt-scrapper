"""One Render instance, one media job at a time. Run with one Gunicorn worker."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

from flask import Flask, jsonify, request, send_from_directory

app = Flask(__name__, static_folder="public", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 16384
PAGE = 25
LIMIT = int(os.getenv("MAX_MB", "750")) * 1024**2
TTL = 600
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
LIST = re.compile(r"[A-Za-z0-9_-]{2,100}")
QUALITY = re.compile(r"best|[1-9][0-9]{0,3}|mp3-(?:64|96|128|160|192|224|256|320)|source-[A-Za-z0-9_.-]{1,80}")
HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
         "youtu.be", "www.youtu.be", "www.youtube-nocookie.com"}
jobs = {}
lock = threading.Lock()
storage = tempfile.TemporaryDirectory(prefix="ytdownloader-")
root = Path(storage.name)
worker = Path(__file__).with_name("media.py").absolute()


def parse_link(value, mode):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError
    value = value.strip()
    url = urlsplit(value if "://" in value else "https://" + value)
    if url.scheme not in {"http", "https"} or url.netloc.lower() not in HOSTS:
        raise ValueError
    query = parse_qs(url.query)
    if mode == "playlist":
        key = query.get("list", [""])[0]
        if not LIST.fullmatch(key):
            raise ValueError("Paste a YouTube playlist link that includes list=.")
        return key
    parts = url.path.strip("/").split("/")
    if url.hostname in {"youtu.be", "www.youtu.be"}:
        key = parts[0]
    elif len(parts) == 2 and parts[0] in {"embed", "shorts", "live", "v"}:
        key = parts[1]
    elif parts == ["watch"]:
        key = query.get("v", [""])[0]
    else:
        key = ""
    # A shared video-based Mix may contain only list=RD<video id>.
    mix = query.get("list", [""])[0]
    if not key and parts in (["playlist"], ["watch"]) and mix.startswith("RD"):
        key = mix[2:]
    if not VIDEO.fullmatch(key):
        raise ValueError("Paste a video link, or switch to Playlist for a playlist URL.")
    return key


def validate(data):
    if not isinstance(data, dict):
        raise ValueError
    action = data.get("action")
    if action in ("single", "playlist"):
        key = parse_link(data.get("url"), action)
        if action == "single":
            return {"action": "inspect", "ids": [key]}
        page = data.get("page", 1)
        if type(page) is not int or not 1 <= page <= 1000:
            raise ValueError
        params = {"action": action, "list": key, "page": page, "size": PAGE}
        if key.startswith("RD"):
            try:
                params["seed"] = parse_link(data["url"], "single")
            except ValueError:
                # Some Mix IDs (e.g. RDMM) have no embedded video ID.
                pass
        return params
    ids = data.get("ids")
    if (action not in ("inspect", "download") or not isinstance(ids, list)
            or not 1 <= len(ids) <= PAGE
            or not all(isinstance(i, str) and VIDEO.fullmatch(i) for i in ids)):
        raise ValueError
    params = {"action": action, "ids": ids}
    if action == "download":
        kind, choices = data.get("kind"), data.get("choices")
        if (kind not in ("video", "audio") or not isinstance(choices, list)
                or len(choices) != len(ids)):
            raise ValueError
        for choice in choices:
            if not isinstance(choice, str) or not QUALITY.fullmatch(choice):
                raise ValueError
            if choice != "best" and (choice.isdigit() != (kind == "video")
                                    or (choice.isdigit() and int(choice) > 1080)):
                raise ValueError
        params.update(kind=kind, choices=choices, limit=LIMIT)
    return params


@app.before_request
def optional_login():
    password = os.getenv("ACCESS_PASSWORD")
    if not password or request.endpoint == "health":
        return None
    auth = request.authorization
    if (auth and auth.type == "basic" and auth.username == "yt"
            and secrets.compare_digest((auth.password or "").encode(), password.encode())):
        return None
    return "Sign in to use YTDownloader.", 401, {"WWW-Authenticate": 'Basic realm="YTDownloader"'}


@app.after_request
def headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' https://i.ytimg.com; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/health")
@app.get("/healthz")
def health():
    return {"ok": True}


def disk_usage():
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def supervise(key, params, cancel):
    folder = root / key
    error = None
    result = {}
    process = None
    try:
        deadline = time.monotonic() + (1800 if params["action"] == "download" else 600)
        process = subprocess.Popen(
            [sys.executable, str(worker)], cwd=folder, stdin=subprocess.PIPE,
            start_new_session=True, text=True,
            env={k: v for k, v in os.environ.items() if k != "ACCESS_PASSWORD"},
        )
        process.stdin.write(json.dumps(params))
        process.stdin.close()
        while process.poll() is None:
            if cancel.wait(.4):
                error = "Cancelled."
                break
            if time.monotonic() > deadline:
                error = "Processing timed out. Try fewer items or a lower quality."
                break
            try:
                if disk_usage() > LIMIT * 3 or shutil.disk_usage(root).free < 64 * 1024**2:
                    error = "Temporary storage is full. Try fewer items or a lower quality."
                    break
            except FileNotFoundError:
                pass  # A partial file was renamed during the scan.
        if not error:
            result = json.loads((folder / "result.json").read_text())
            error = result.get("error")
    except Exception:
        app.logger.exception("Media job failed")
        error = "Processing stopped unexpectedly. Try a smaller download."
    finally:
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        with lock:
            if error or cancel.is_set() or "file" not in result:
                shutil.rmtree(folder, ignore_errors=True)
            if cancel.is_set():
                jobs.pop(key, None)
            else:
                if error and not result.get("error"):
                    result = {"error": error}
                jobs[key] = {"expires": time.monotonic() + TTL,
                             "state": "error" if error else "done", "result": result}


def clean_expired():
    while True:
        time.sleep(30)
        with lock:
            for key, job in list(jobs.items()):
                if job.get("expires", float("inf")) < time.monotonic():
                    jobs.pop(key)
                    shutil.rmtree(root / key, ignore_errors=True)


threading.Thread(target=clean_expired, daemon=True).start()


@app.post("/api/jobs")
def start():
    try:
        params = validate(request.get_json(silent=True))
    except ValueError as exc:
        return {"error": str(exc) or "Check the YouTube link and your selection."}, 400
    key = secrets.token_urlsafe(24)
    with lock:
        if any(j["state"] == "running" for j in jobs.values()):
            return {"error": "Another request is running. Try again in a moment."}, 429
        if len(jobs) >= 200:
            return {"error": "Too many recent requests. Please try again later."}, 429
        if params["action"] == "download" and disk_usage() > LIMIT:
            return {"error": "Storage is busy. Retry after previous files expire in 10 minutes."}, 429
        (root / key).mkdir()
        cancel = threading.Event()
        jobs[key] = {"state": "running", "cancel": cancel}
    threading.Thread(target=supervise, args=(key, params, cancel), daemon=True).start()
    return jsonify(id=key), 202


@app.route("/api/jobs/<key>", methods=["GET", "DELETE"])
def status(key):
    with lock:
        job = jobs.get(key)
        if not job:
            return {"error": "This request expired. Fetch the link again."}, 404
        if request.method == "DELETE":
            if job["state"] == "running":
                job["cancel"].set()
            else:
                jobs.pop(key)
                shutil.rmtree(root / key, ignore_errors=True)
            return "", 204
        if job["state"] != "running":
            return {"state": job["state"], **job["result"]}
        try:
            progress = json.loads((root / key / "progress.json").read_text())
        except (OSError, ValueError):
            progress = {}
        return {"state": "running", **progress}


@app.get("/api/jobs/<key>/file")
def download(key):
    with lock:
        job = jobs.get(key, {})
        result = job.get("result", {})
        if "file" not in result:
            return {"error": "File unavailable or expired. Prepare it again."}, 404
        return send_from_directory(root / key, result["file"], as_attachment=True,
                                   download_name=result["name"], conditional=True)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "10000")), threaded=True)
