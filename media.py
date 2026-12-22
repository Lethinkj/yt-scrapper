"""Run one validated request in its own temporary directory and process group."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


class Problem(Exception):
    pass


class Restricted(Problem):
    """The current connection cannot retrieve media from YouTube."""


def restriction(exc):
    if not isinstance(exc, DownloadError):
        return None
    message = str(exc).lower()
    if "not a bot" in message or "unusual traffic" in message:
        return "YouTube requires human verification from this server. Try again later."
    if "http error 429" in message or "too many requests" in message or "http 429" in message:
        return "YouTube is rate-limiting this connection. Try again later."
    if "http error 403" in message or "403 forbidden" in message or "http 403" in message:
        return "YouTube declined the media request on this connection."


class Quiet:
    def debug(self, msg):
        pass

    warning = error = debug


OPTIONS = dict(quiet=True, logger=Quiet(), cachedir=False, noprogress=True,
               noplaylist=True, socket_timeout=15, retries=2, fragment_retries=2,
               extractor_retries=1, skip_unavailable_fragments=False, format="b/bv/ba")


def write_json(name, value):
    tmp = Path(name + ".tmp")
    tmp.write_text(json.dumps(value))
    tmp.replace(name)


def progress(message):
    write_json("progress.json", {"message": message})


def summary(info):
    return {"id": info["id"], "title": info.get("title") or info["id"],
            "channel": info.get("channel") or info.get("uploader") or "",
            "duration": info.get("duration")}


def playlist(params):
    size = params["size"]
    start = (params["page"] - 1) * size + 1
    key = params["list"]
    seed = params.get("seed")
    mix = key.startswith("RD")
    # YouTube exposes Mix tracks in the watch page's inline playlist.
    url = (f"https://www.youtube.com/watch?v={seed}&list={key}" if seed
           else f"https://www.youtube.com/playlist?list={key}")
    options = {**OPTIONS, "extract_flat": True, "noplaylist": False,
               "playliststart": start, "playlistend": start + size}
    with YoutubeDL(options) as ydl:
        try:
            data = ydl.extract_info(url, download=False) or {}
        except DownloadError as exc:
            if blocked := restriction(exc):
                raise Restricted(blocked) from exc
            reason = explain(exc, fallback=None)
            print(f"Playlist lookup failed (mix={mix}, page={params['page']}): "
                  f"{reason or 'unclassified extractor error'}",
                  file=sys.stderr)
            if not mix:
                raise
            return mix_unavailable(seed, reason)
    entries = list(data.get("entries") or [])
    items = [summary(e) for e in entries[:size] if e and
             re.fullmatch(r"[A-Za-z0-9_-]{11}", e.get("id") or "") and
             e.get("availability") not in ("private", "needs_auth", "premium_only") and
             e.get("live_status") not in ("is_live", "is_upcoming")]
    if mix and not items and len(entries) <= size:
        if start > 1:
            raise Problem("No more Mix tracks are available. YouTube can change the list between pages.")
        return mix_unavailable(seed)
    if not entries:
        raise Problem("No public items found. Check the playlist or try a public video.")
    return {"items": items, "title": data.get("title") or "Playlist",
            "more": len(entries) > size, "skipped": min(len(entries), size) - len(items),
            "mix": mix}


def mix_unavailable(seed, reason=None):
    message = "YouTube didn’t return this Mix. Try a public saved playlist"
    message += " or open the starting video." if seed else " or a Mix link with a video ID."
    if reason:
        message += " " + reason
    return {"mixUnavailable": message, "seed": seed}


def resolution(fmt):
    # YouTube names portrait qualities by the shorter edge.
    height = fmt.get("height") or 0
    return min(height, fmt.get("width") or height)


def streams(info):
    formats = [f for f in info.get("formats", []) if not f.get("has_drm") and f.get("url")]
    sounds = [f for f in formats if f.get("acodec") not in (None, "none")]
    audio = [f for f in sounds if f.get("vcodec") == "none"]
    video = [f for f in formats if f.get("vcodec") not in (None, "none")
             and 0 < resolution(f) <= 1080 and (audio or f in sounds)]
    return video, audio or [f for f in sounds if resolution(f) <= 1080]


def bitrate(fmt):
    return round(fmt.get("abr") or (fmt.get("tbr") if fmt.get("vcodec") == "none" else 0) or 0)


def describe(info):
    video, audio = streams(info)
    if not video and not audio:
        raise Problem("No downloadable formats available.")
    sources = []
    for f in reversed(audio):
        codec = f["acodec"]
        if codec.startswith("mp4a"):
            codec = "M4A · AAC"
        if codec.startswith("opus"):
            codec = "WebM · Opus"
        details = [codec, f.get("language") or "", f.get("format_note") or ""]
        if bitrate(f):
            details.insert(0, f"{bitrate(f)} kbps")
        sources.append({"key": "source-" + f["format_id"],
                        "label": " · ".join(filter(None, details))})
    return {**summary(info), "video": sorted({resolution(f) for f in video}, reverse=True),
            "audio": sources}


def select(info, kind, choice):
    video, audio = streams(info)
    if kind == "audio":
        if choice.startswith("source-"):
            audio = [f for f in audio if f["format_id"] == choice[7:]]
        if audio:
            return [audio[-1]]
    else:
        eligible = [f for f in video if choice == "best" or resolution(f) == int(choice)]
        if eligible:
            best = max(eligible, key=lambda f: (
                resolution(f), f["vcodec"].startswith("avc1"), f.get("fps") or 0,
                f.get("tbr") or 0))
            if best.get("acodec") not in (None, "none"):
                return [best]
            # Prefer a compatible track in the same language to avoid re-encoding on Render.
            aac = [f for f in audio if f["acodec"].startswith(("mp4a", "aac"))
                   and f.get("language") == audio[-1].get("language") and bitrate(f) >= 110]
            return [best, (aac or audio)[-1]]
    raise Problem("That quality is no longer available. Fetch the link again.")


def extract(ydl, key):
    data = ydl.extract_info("https://www.youtube.com/watch?v=" + key, download=False)
    if not data or data.get("live_status") in ("is_live", "is_upcoming"):
        raise Problem("Live or upcoming videos are unavailable. Try a completed video.")
    return data


def fetch_stream(ydl, info, fmt):
    item = {**info, **fmt}
    item.pop("requested_formats", None)
    item.pop("requested_downloads", None)
    ydl.process_info(item)
    file = Path(item.get("filepath") or ydl.prepare_filename(item))
    if not file.is_file():
        raise Problem("The stream could not be saved. Try another quality.")
    return file


def convert(paths, kind, choice, audio_codec, target):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for path in paths:
        command += ["-i", str(path)]
    if kind == "video":
        ext = "mp4"
        command += ["-map", "0:v:0", "-map", f"{len(paths)-1}:a:0", "-c:v", "copy"]
        command += ["-c:a", "copy"] if audio_codec.startswith(("mp4a", "aac")) else [
            "-c:a", "aac", "-b:a", "192k"]
    elif choice.startswith("mp3-"):
        ext = "mp3"
        command += ["-map", "0:a:0", "-c:a", "libmp3lame", "-b:a", choice[4:] + "k", "-ac", "2"]
    else:
        ext = ("webm" if audio_codec.startswith(("opus", "vorbis")) else
               "m4a" if audio_codec.startswith(("mp4a", "aac")) else "mka")
        command += ["-map", "0:a:0", "-c:a", "copy"]
    output = target.with_suffix("." + ext)
    subprocess.run(command + ["-threads", "1", str(output)], check=True)
    return output


def safe_title(title):
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", title).strip(". ")
    return title.encode()[:160].decode(errors="ignore").strip(". ") or "YTDownloader"


def download_one(key, kind, choice, label, remaining):
    last = 0

    def hook(event):
        nonlocal last
        if event["status"] != "downloading":
            return
        got = event.get("downloaded_bytes", 0)
        if got > remaining:
            raise Problem("Download too large. Choose fewer items or a lower quality.")
        if time.monotonic() - last > .5:
            last = time.monotonic()
            progress(f"{label} · {got / 1024**2:.1f} MB received")

    with tempfile.TemporaryDirectory(dir=".") as work:
        with YoutubeDL({**OPTIONS, "progress_hooks": [hook],
                        "outtmpl": work + "/%(format_id)s.%(ext)s"}) as ydl:
            info = extract(ydl, key)
            selected = select(info, kind, choice)
            if sum(f.get("filesize") or 0 for f in selected) > remaining:
                raise Problem("Download too large. Choose fewer items or a lower quality.")
            files = [fetch_stream(ydl, info, f) for f in selected]
        progress(label + " · Preparing file")
        output = convert(files, kind, choice, selected[-1]["acodec"], Path("media"))
    if output.stat().st_size > remaining:
        raise Problem("Download too large. Choose fewer items or a lower quality.")
    return output, safe_title(info.get("title") or key) + output.suffix


def download(params):
    count = len(params["ids"])
    remaining = params["limit"]
    kind = params["kind"]
    archive = Path("playlist.zip")
    for i, (key, choice) in enumerate(zip(params["ids"], params["choices"]), 1):
        label = f"Downloading {i} of {count}"
        progress(label)
        try:
            file, name = download_one(key, kind, choice, label, remaining)
        except (Problem, DownloadError) as exc:
            if blocked := restriction(exc):
                if i == 1:
                    raise Restricted(blocked) from exc
                # Each previous entry was closed successfully before this item started.
                return {"file": archive.name, "name": f"YTDownloader-{kind}-partial.zip",
                        "partial": f"{i - 1} of {count} files are ready. {blocked}"}
            raise Problem(f"Item {i} of {count} · {explain(exc)}") from exc
        if count == 1:
            return {"file": file.name, "name": name}
        remaining -= file.stat().st_size
        with zipfile.ZipFile(archive, "a", compression=zipfile.ZIP_STORED) as package:
            package.write(file, f"{i:02d} - {name}")
        file.unlink()
    return {"file": archive.name, "name": f"YTDownloader-{kind}.zip"}


def explain(exc, fallback="Could not read this item. Check the public link or try again later."):
    if isinstance(exc, Problem):
        return str(exc)
    message = str(exc).lower()
    if "sign in" in message:
        return "YouTube requires a signed-in viewer for this video. Choose a public video."
    if "private" in message or "unavailable" in message:
        return "This item is private or unavailable."
    if "network" in message or "resolve" in message or "name resolution" in message:
        return "Could not reach YouTube. Check the server connection and retry."
    if "unable to recognize tab page" in message or "playlist does not exist" in message:
        return "YouTube did not expose a public playlist at this link."
    return fallback


def run(params):
    if params["action"] == "playlist":
        return playlist(params)
    if params["action"] == "download":
        return download(params)
    items = []
    with YoutubeDL(OPTIONS) as ydl:
        for i, key in enumerate(params["ids"], 1):
            progress(f"Checking available qualities · {i} of {len(params['ids'])}")
            try:
                items.append(describe(extract(ydl, key)))
            except (Problem, DownloadError) as exc:
                if blocked := restriction(exc):
                    available = sum("error" not in item for item in items)
                    if not available:
                        raise Restricted(blocked) from exc
                    return {"items": items, "partial":
                            f"Showing {available} of {len(params['ids'])} tracks. {blocked}"}
                items.append({"id": key, "error": explain(exc)})
    if all(item.get("error") for item in items):
        raise Problem(items[0]["error"])
    return {"items": items}


def main():
    try:
        result = run(json.load(sys.stdin))
    except Restricted as err:
        print(f"Media access restricted: {err}", file=sys.stderr)
        result = {"error": str(err), "code": "youtube_restricted"}
    except (Problem, DownloadError) as err:
        result = {"error": explain(err)}
    except subprocess.CalledProcessError:
        result = {"error": "Media conversion failed. Try another quality or format."}
    except OSError:
        result = {"error": "Unable to write media. Check server storage and FFmpeg."}
    write_json("result.json", result)


if __name__ == "__main__":
    main()
