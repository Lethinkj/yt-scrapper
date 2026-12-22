import io
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from yt_dlp.extractor.youtube import YoutubeTabIE

import app
import media

A, B = "AAAAAAAAAAA", "BBBBBBBBBBB"


class Validation(unittest.TestCase):
    def test_links(self):
        for link in [f"youtu.be/{A}?si=3", f"youtube.com/shorts/{A}",
                     f"https://music.youtube.com/watch?v={A}&list=PL123",
                     f"www.youtube.com/embed/{A}"]:
            self.assertEqual(app.parse_link(link, "single"), A)
        self.assertEqual(app.parse_link("youtube.com/watch?v=" + A + "&list=PL123", "playlist"), "PL123")

    def test_bad_inputs(self):
        for url in ["", "https://example.org/watch?v=" + A,
                    "https://youtube.com@other.com/watch?v=" + A,
                    "https://youtube.com/watch?v=incomplete", "file:///tmp/a"]:
            with self.assertRaises(ValueError):
                app.validate({"action": "single", "url": url})
        base = {"action": "download", "ids": [A], "choices": ["best"], "kind": "video"}
        for extra in [dict(ids=[A]*26), dict(ids=["../../a"]), dict(choices=["2160"]),
                      dict(choices=["mp3-128"]), dict(choices=[]), dict(kind="other")]:
            with self.assertRaises(ValueError):
                app.validate({**base, **extra})

    def test_formats(self):
        formats = [dict(width=w, height=h, url="v", acodec="none", vcodec="avc1")
                   for w, h in [(3840,2160), (1080,1920), (854,480), (1280,720)]]
        formats += [dict(url="a", acodec="opus", vcodec="none", format_id="251", abr=142),
                    dict(url="b", acodec="mp4a", vcodec="none", format_id="140", abr=128)]
        info = dict(id=A, formats=formats)
        self.assertEqual(media.describe(info)["video"], [1080,720,480])
        self.assertEqual(len(media.describe(info)["audio"]), 2)
        self.assertEqual(media.select(info, "audio", "source-251")[0]["url"], "a")
        self.assertEqual(media.select(info, "video", "best")[0]["width"], 1080)
        with self.assertRaises(media.Problem):
            media.select(info, "video", "2160")


class Mix(unittest.TestCase):
    url = "https://youtube.com/playlist?list=RDODaAFrVFlD4&playnext=1&si=example"

    def test_inline_mix(self):
        # Exercise yt-dlp's actual watch-page parser with an offline response.
        params = app.validate({"action": "playlist", "url": self.url})
        seed = "ODaAFrVFlD4"
        self.assertEqual(params["seed"], seed)
        self.assertEqual(app.parse_link(self.url, "single"), seed)
        panel = {"title": "Test Mix", "playlistId": params["list"], "contents": [
            {"playlistPanelVideoRenderer": {"videoId": v, "title": {"simpleText": "Song"}}}
            for v in (seed, A, B)]}
        response = {"contents": {"twoColumnWatchNextResults": {"playlist": {"playlist": panel}}}}
        with patch.object(YoutubeTabIE, "_extract_data", return_value=(response, {})) as request:
            result = media.playlist({**params, "size": 2})
        self.assertEqual(request.call_args.args[0],
                         "https://www.youtube.com/watch?v=ODaAFrVFlD4&list=RDODaAFrVFlD4")
        self.assertEqual([i["id"] for i in result["items"]], [seed, A])
        self.assertTrue(result["more"])
        self.assertTrue(result["mix"])

    def test_mix_video_and_normal_playlist(self):
        for link in [f"youtu.be/{A}?list=RDMM", f"music.youtube.com/watch?v={A}&list=RD{B}"]:
            self.assertEqual(app.validate({"action": "playlist", "url": link})["seed"], A)
        for link in ["youtube.com/playlist?list=RDMM", f"youtu.be/{A}?list=PL123"]:
            self.assertNotIn("seed", app.validate({"action": "playlist", "url": link}))

    def test_mix_unavailable(self):
        params = app.validate({"action": "playlist", "url": self.url})
        with patch.object(media.YoutubeDL, "extract_info", return_value={"_type": "url"}):
            result = media.playlist(params)
            self.assertIn("mixUnavailable", result)
            self.assertEqual(result["seed"], "ODaAFrVFlD4")
            self.assertNotIn("items", result)
        with patch.object(media.YoutubeDL, "extract_info", side_effect=media.DownloadError("HTTP 403")):
            with self.assertRaisesRegex(media.Restricted, "declined"):
                media.playlist(params)

    @patch.object(media, "progress", lambda message: None)
    def test_server_block_does_not_retry_entire_playlist(self):
        for reason in ("Sign in to confirm you’re not a bot", "HTTP Error 429: Too Many Requests"):
            with patch.object(media, "extract", side_effect=media.DownloadError(reason)) as fetch:
                with self.assertRaises(media.Restricted):
                    media.run({"action": "inspect", "ids": [A, B]})
                self.assertEqual(fetch.call_count, 1)

    @patch.object(media, "progress", lambda message: None)
    def test_private_item_does_not_stop_public_items(self):
        with patch.object(media, "extract", side_effect=[
                media.DownloadError("Private video. Sign in to access"), {"id": B}]), \
                patch.object(media, "describe", return_value={"id": B}):
            data = media.run({"action": "inspect", "ids": [A, B]})
            self.assertIn("error", data["items"][0])
            self.assertEqual(data["items"][1]["id"], B)

    @patch.object(media, "progress", lambda message: None)
    def test_interrupted_inspection_keeps_formats(self):
        with patch.object(media, "extract", side_effect=[
                {"id": A}, media.DownloadError("Sign in to confirm you're not a bot")]), \
                patch.object(media, "describe", return_value={"id": A}):
            data = media.run({"action": "inspect", "ids": [A, B]})
            self.assertEqual(data["items"], [{"id": A}])
            self.assertIn("1 of 2", data["partial"])


class Site(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        for filename, source, codec in [("video.mp4", "color=size=640x360", "libx264"),
                                        ("audio.webm", "sine=frequency=450", "libopus"),
                                        ("audio.m4a", "sine=frequency=440", "aac")]:
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source,
                            "-t", "0.5", "-c", codec, str(Path(temp.name)/filename)], check=True)
        cls.enterClassContext(patch.dict(os.environ, TEST_MEDIA=temp.name))
        cls.enterClassContext(patch.object(app, "worker", Path(__file__).with_name("local_worker.py").absolute()))

    def setUp(self):
        self.client = app.app.test_client()

    def call(self, data):
        response = self.client.post("/api/jobs", json=data)
        self.assertEqual(response.status_code, 202, response.data)
        path = "/api/jobs/" + response.json["id"]
        self.addCleanup(self.client.delete, path)
        for _ in range(200):
            result = self.client.get(path).json
            if result["state"] != "running":
                self.assertEqual(result["state"], "done", result)
                return result, path + "/file"
            time.sleep(.1)
        self.fail("Job timed out")

    def test_home(self):
        with self.client.get("/") as home:
            self.assertIn(b"YTDownloader", home.data)
        self.assertEqual(self.client.post("/api/jobs", json={}).status_code, 400)
        self.assertEqual(self.client.get("/api/jobs/missing/file").status_code, 404)

    def test_render_health_checks(self):
        for password in ("", "test"):
            with patch.dict(os.environ, ACCESS_PASSWORD=password):
                for path in ("/health", "/healthz"):
                    with self.subTest(path=path, protected=bool(password)):
                        response = self.client.get(path)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json, {"ok": True})

    def test_optional_login(self):
        with patch.dict(os.environ, ACCESS_PASSWORD="test"):
            self.assertEqual(self.client.get("/").status_code, 401)
            self.assertEqual(self.client.post("/api/jobs", json={}).status_code, 401)
            with self.client.get("/", auth=("yt", "test")) as page:
                self.assertEqual(page.status_code, 200)

    def test_cancel_and_busy(self):
        request = {"action": "single", "url": "youtu.be/" + A}
        response = self.client.post("/api/jobs", json=request)
        path = "/api/jobs/" + response.json["id"]
        self.assertEqual(self.client.post("/api/jobs", json=request).status_code, 429)
        self.assertEqual(self.client.delete(path).status_code, 204)
        for _ in range(100):
            if self.client.get(path).status_code == 404:
                return
            time.sleep(.05)
        self.fail("Cancellation did not finish")

    def test_playlist_and_formats(self):
        listing, _ = self.call(dict(action="playlist", url="youtube.com/playlist?list=PLabc"))
        self.assertEqual([item["id"] for item in listing["items"]], [A,B])
        info, _ = self.call(dict(action="single", url="youtu.be/" + A))
        self.assertEqual(info["items"][0]["video"], [360])
        self.assertEqual({f["key"] for f in info["items"][0]["audio"]}, {"source-140", "source-251"})

    def test_direct_video_and_audio(self):
        for kind, choice, suffix, codecs in [
            ("video", "360", ".mp4", ["h264", "aac"]),
            ("audio", "source-140", ".m4a", ["aac"]),
            ("audio", "source-251", ".webm", ["opus"]),
            ("audio", "mp3-192", ".mp3", ["mp3"])]:
            with self.subTest(kind=kind, choice=choice):
                result, path = self.call(dict(action="download", ids=[A], choices=[choice], kind=kind))
                self.assertTrue(result["name"].endswith(suffix))
                self.assertNotIn("/", result["name"])
                with self.client.get(path) as response:
                    self.assertIn("attachment", response.headers["Content-Disposition"])
                    output = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_name", "-of", "csv=p=0", "pipe:0"], input=response.data)
                    self.assertEqual(output.decode().split(), codecs)
                with self.client.get(path, headers={"Range": "bytes=0-15"}) as response:
                    self.assertEqual(response.status_code, 206)
                    self.assertEqual(len(response.data), 16)

    def test_zip(self):
        result, path = self.call(dict(action="download", ids=[A,B],
                                      choices=["mp3-128","mp3-192"], kind="audio"))
        self.assertTrue(result["name"].endswith(".zip"))
        with self.client.get(path) as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.namelist(), [f"01 - Demo _ {A}.mp3", f"02 - Demo _ {B}.mp3"])

    def test_server_restriction_and_partial_zip(self):
        blocked = "BLOCKED0000"
        response = self.client.post("/api/jobs", json=dict(action="inspect", ids=[blocked]))
        path = "/api/jobs/" + response.json["id"]
        self.addCleanup(self.client.delete, path)
        for _ in range(100):
            failure = self.client.get(path).json
            if failure["state"] != "running":
                break
            time.sleep(.1)
        self.assertEqual(failure["code"], "youtube_restricted")
        self.assertEqual(self.client.get(path + "/file").status_code, 404)
        result, path = self.call(dict(action="download", ids=[A, blocked, B],
                                      choices=["best"] * 3, kind="audio"))
        self.assertIn("1 of 3", result["partial"])
        self.assertTrue(result["name"].endswith("-partial.zip"))
        with self.client.get(path) as response:
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(len(archive.namelist()), 1)


if __name__ == "__main__":
    unittest.main()
