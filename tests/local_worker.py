"""Test-only worker. Simulate YouTube metadata for local FFmpeg fixtures."""
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import media

fixtures = Path(os.environ["TEST_MEDIA"])


def local_info(self, url, download):
    self.params["enable_file_urls"] = True
    if "playlist?" in url:
        return {"title": "My list", "entries": [
            {"id": "AAAAAAAAAAA", "title": "Test A"},
            {"id": "BBBBBBBBBBB", "title": "Test B"}]}
    key = url.split("=")[-1]
    if key == "BLOCKED0000":
        raise media.DownloadError("Sign in to confirm you're not a bot")
    formats = [
        {"url": (fixtures / "audio.webm").as_uri(), "format_id": "251",
         "acodec": "opus", "vcodec": "none", "abr": 145, "ext": "webm"},
        {"url": (fixtures / "audio.m4a").as_uri(), "format_id": "140",
         "acodec": "mp4a.40.2", "vcodec": "none", "abr": 128, "ext": "m4a"},
        {"url": (fixtures / "video.mp4").as_uri(), "format_id": "134",
         "vcodec": "avc1", "acodec": "none", "width": 640, "height": 360, "ext": "mp4"}
    ]
    return self.process_ie_result({"id": key, "title": "Demo / " + key, "formats": formats,
                                   "extractor": "youtube", "extractor_key": "Youtube"}, download=False)


media.YoutubeDL.extract_info = local_info
media.main()
