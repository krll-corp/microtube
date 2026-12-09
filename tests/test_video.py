import io
import json
import runpy
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from support import account, address, client, compose, make_clip, request, upload


class VideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        creator = account()
        cls.clip = make_clip(2)
        cls.description = "Відео <1> & кадр"
        cls.video = upload(creator, "Range test clip", cls.clip, description=cls.description, tags="second first")
        upload(creator, "Catalog pagination clip", cls.clip)
        cls.url = f"/api/video/videos?id={cls.video['id']}"

    def setUp(self):
        self.guest = client()

    def get(self, path, **options):
        return request(self.guest, "main", path, **options)

    def test_public_playback_and_head(self):
        body, headers = self.get(self.url)
        self.assertEqual(body, self.clip)
        self.assertEqual(headers["Content-Type"], "video/mp4")
        body, headers = self.get(self.url, method="HEAD")
        self.assertEqual(body, b"")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        self.assertEqual(int(headers["Content-Length"]), len(self.clip))

    def test_closed_and_suffix_ranges(self):
        size = len(self.clip)
        for spec, start, end in (("7-21", 7, 22), ("-25", size - 25, size)):
            with self.subTest(spec=spec):
                body, headers = self.get(self.url, headers={"Range": f"bytes={spec}"}, status=206)
                self.assertEqual(body, self.clip[start:end])
                self.assertEqual(headers["Content-Range"], f"bytes {start}-{end - 1}/{size}")

    def test_multipart_ranges(self):
        body, headers = self.get(self.url, headers={"Range": "bytes=2-8,31-37"}, status=206)
        message = f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body
        parts = list(BytesParser(policy=policy.default).parsebytes(message).iter_parts())
        self.assertEqual([part.get_payload(decode=True) for part in parts],
                         [self.clip[2:9], self.clip[31:38]])
        size = len(self.clip)
        self.assertEqual([part["Content-Range"] for part in parts],
                         [f"bytes 2-8/{size}", f"bytes 31-37/{size}"])

    def test_range_past_end_reports_file_size(self):
        size = len(self.clip)
        _, headers = self.get(self.url, headers={"Range": f"bytes={size}-"}, status=416)
        self.assertEqual(headers["Content-Range"], f"bytes */{size}")

    def test_metadata_and_conditional_request(self):
        path = f"/api/video/metadata?id={self.video['id']}"
        body, headers = self.get(path)
        metadata = json.loads(body)
        self.assertEqual(metadata["title"], "Range test clip")
        self.assertEqual(metadata["duration_seconds"], 2)
        self.assertEqual(metadata["tags"], ["second", "first"])
        self.assertEqual(set(metadata["channel"]), {"handle", "name"})
        body, _ = self.get(path, headers={"If-None-Match": headers["ETag"]}, status=304)
        self.assertEqual(body, b"")

    def test_playback_progress_is_private_to_the_viewer(self):
        video_id = self.video["id"]
        path = f"/api/video/progress?id={video_id}"
        viewer = account()
        other = account()
        self.get(path, status=401)
        body, headers = request(viewer, "main", path)
        progress = json.loads(body)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(set(progress), {"position_seconds", "playback_key"})
        self.assertIsNone(progress["position_seconds"])

        data = json.dumps({**progress, "position_seconds": 1.2}).encode()
        options = {"data": data, "headers": {"Content-Type": "application/json"}}
        self.get(path, **options, status=401)
        request(other, "main", path, **options, status=409)
        request(viewer, "main", path, **options, status=204)
        request(viewer, "main", f"/api/video/history?id={video_id}", method="POST", status=204)
        self.assertEqual(json.loads(request(viewer, "main", path)[0])["position_seconds"], 1.2)
        other_progress = json.loads(request(other, "main", path)[0])
        self.assertIsNone(other_progress["position_seconds"])
        metadata = json.loads(self.get(f"/api/video/metadata?id={video_id}")[0])
        self.assertTrue(metadata.keys().isdisjoint(progress))

        request(other, "main", path, data=json.dumps({**other_progress, "position_seconds": 1.2}).encode(),
                headers=options["headers"], status=204)
        for opener, initial in ((viewer, progress), (other, other_progress)):
            request(opener, "main", path, data=json.dumps(initial).encode(), headers=options["headers"], status=204)
            self.assertIsNone(json.loads(request(opener, "main", path)[0])["position_seconds"])
        remaining = compose(
            "exec", "-T", "db-videos", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "ci", "-d", "videos",
            "-v", f"video_id={video_id}", input="SELECT first_watched_at IS NOT NULL AND position_seconds IS NULL "
            "FROM watch_history WHERE video_id = :'video_id';", text=True, capture_output=True,
        ).stdout.strip()
        self.assertEqual(remaining, "t")

    def test_upload_provides_a_jpeg_thumbnail(self):
        body, headers = self.get(f"/api/video/thumbnail?id={self.video['id']}")
        self.assertEqual(headers.get_content_type(), "image/jpeg")
        self.assertTrue(body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9"))

    def test_catalog_continues_after_first_card(self):
        path = "/api/video/catalog?limit="
        expected = json.loads(self.get(path + "2")[0])["items"]
        self.assertEqual(len(expected), 2)
        path += "1"
        page = json.loads(self.get(path)[0])
        self.assertEqual(page["items"], expected[:1])
        first_id = expected[0]["id"]
        self.assertEqual(page["next_after"], first_id)
        second = json.loads(self.get(f"{path}&after={first_id}")[0])
        self.assertEqual(second["items"], expected[1:])

    def test_sitemap_lists_public_watch_urls_and_video_details(self):
        origin = address("main")
        robots, _ = self.get("/robots.txt")
        self.assertIn(f"Sitemap: {origin}/sitemap.xml".encode(), robots)
        self.get("/.well-known/change-password", status=404)

        body, headers = self.get("/sitemap.xml")
        self.assertEqual(headers.get_content_type(), "application/xml")
        namespaces = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9",
                      "v": "http://www.google.com/schemas/sitemap-video/1.1"}
        entries = {entry.findtext("s:loc", namespaces=namespaces): entry
                   for entry in fromstring(body).findall("s:url", namespaces)}
        self.assertIn(origin + "/", entries)
        video_id = self.video["id"]
        entry = entries[f"{origin}/?video={video_id}"]
        self.assertEqual(entry.findtext("v:video/v:description", namespaces=namespaces), self.description)
        self.assertEqual(entry.findtext("v:video/v:content_loc", namespaces=namespaces), origin + self.url)


class StorageTests(unittest.TestCase):
    def test_seekable_reads_span_multiple_storage_parts(self):
        module = Path(__file__).resolve().parents[1] / "backend/shared/microtube_storage.py"
        storage = runpy.run_path(str(module))
        save = storage["save_video"]
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(save.__globals__, VIDEO_STORAGE_DIR=Path(directory).resolve(), CHUNK_SIZE=4):
                data = b"abcdefghij"
                self.assertEqual(save("range001", io.BytesIO(data)), len(data))
                path = storage["find_video"]("range001")
                with storage["open_video"](path) as source:
                    source.seek(3)
                    self.assertEqual(source.read(4), b"defg")
                    source.seek(-2, io.SEEK_END)
                    self.assertEqual(source.read(), b"ij")

                (path / "000002").unlink()
                size, chunk_size, count, _ = storage["read_video_manifest"](path)
                _, info = storage["inspect_video_parts"](path, size, chunk_size, [0, 1])
                self.assertEqual(set(info), {0, 1})
                with self.assertRaises((OSError, ValueError)):
                    storage["inspect_video_parts"](path, size, chunk_size, range(count), complete=True)
