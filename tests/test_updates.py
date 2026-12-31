import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/backend"))
from core import updates


class UpdatesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("build/version.json", "{}")
        self.body = buf.getvalue()
        self.info = {"name": "AudioWorkshop-1.0.0.13-desktop.zip", "size": len(self.body),
                     "sha256": hashlib.sha256(self.body).hexdigest()}
        self.doc = dict(version="1.0.0.13", schema=1, notes="news", packages={"desktop": self.info})
        self.u = updates.Updater("1.0.0.9", "desktop", self.path)

    def check(self):
        with patch.object(updates, "fetch", return_value=io.BytesIO(json.dumps(self.doc).encode())):
            return self.u.handle("check", {})

    def download(self, content):
        with patch.object(updates, "fetch", return_value=io.BytesIO(content)):
            return self.u.handle("download", {"version": self.doc["version"]})

    def test_version(self):
        r = self.check()
        self.assertTrue(r["available"])
        self.assertFalse(r["ahead"])
        for v in ["1.0.0.13", "1.0.1.0"]:
            self.u.current = v
            r = self.check()
            self.assertFalse(r["available"])
            self.assertEqual(r["ahead"], v == "1.0.1.0")
            self.assertIn("error", self.download(self.body))

    def test_verified_download(self):
        self.check()
        self.assertEqual(Path(self.download(self.body)["path"]).read_bytes(), self.body)

    def test_corrupt(self):
        self.check()
        for bad in [self.body[:-1], self.body+b"a", self.body[:-1]+b"z"]:
            self.assertIn("error", self.download(bad))
            self.assertEqual(list(self.path.iterdir()), [])

    def test_bad_name(self):
        self.info["name"] = "../other.zip"
        self.assertIn("error", self.check())

    def test_redirect(self):
        for url in ("https://example.org/a", "http://github.com/a", "https://github.com@evil.example/a"):
            with self.assertRaises(updates.UpdateError):
                updates.validate_url(url)

    def test_no_overwrite(self):
        self.check()
        p = self.path / self.info["name"]
        p.write_bytes(b"another file")
        self.assertIn("error", self.download(self.body))
        self.assertEqual(p.read_bytes(), b"another file")
