"""tools: lookup order, install from a fake download (sha256 check, pruning, unsafe archives)."""
import hashlib
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hf import tools


def _tarball(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeResp(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(tools, "TOOLS_DIR", Path(self.td.name) / "tools")
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.td.cleanup()

    def _pkg(self, data: bytes, **extra):
        pkg = {"repo": "r", "name": "fake", "version": "1.0", "provides": ["fakeprog"],
               "sha256": {tools.plat(): hashlib.sha256(data).hexdigest()}, **extra}
        return mock.patch.dict(tools.PACKAGES, {"fake": pkg})

    def test_install_prune_and_which(self):
        exe = tools._exe("fakeprog")
        data = _tarball({f"xpack-fake-1.0/bin/{exe}": b"x", "xpack-fake-1.0/bin/fake-gdb": b"x",
                         "xpack-fake-1.0/lib/thumb/v7-m/libc.a": b"x", "xpack-fake-1.0/lib/thumb/v6-m/libc.a": b"x"})
        with self._pkg(data, multilib={"dirs": ["lib/thumb"], "keep": ["v7-m"]}, prune=["bin/*gdb*"]), \
                mock.patch.object(tools, "_asset", return_value=("f.tar.gz", "u", hashlib.sha256(data).hexdigest())):
            tools.install(["fake"], opener=lambda url: FakeResp(data))
            top = tools.TOOLS_DIR / "xpack-fake-1.0"
            self.assertTrue((top / "lib/thumb/v7-m/libc.a").exists())
            self.assertFalse((top / "lib/thumb/v6-m").exists())
            self.assertFalse((top / "bin/fake-gdb").exists())
            self.assertEqual(tools.which("fakeprog"), str(top / "bin" / exe))
            self.assertTrue(tools.env()["PATH"].startswith(str(top / "bin")))

    def test_checksum_mismatch(self):
        data = _tarball({"xpack-fake-1.0/bin/fakeprog": b"x"})
        with self._pkg(data), mock.patch.object(tools, "_asset", return_value=("f.tar.gz", "u", "0" * 64)):
            with self.assertRaises(tools.ToolsError):
                tools.install(["fake"], opener=lambda url: FakeResp(data))
        self.assertFalse((tools.TOOLS_DIR / "xpack-fake-1.0").exists())

    def test_unsafe_archive(self):
        data = _tarball({"../evil": b"x"})
        with self._pkg(data), \
                mock.patch.object(tools, "_asset", return_value=("f.tar.gz", "u", hashlib.sha256(data).hexdigest())):
            with self.assertRaises(tools.ToolsError):
                tools.install(["fake"], opener=lambda url: FakeResp(data))

    def test_pinned_assets(self):
        for key in tools.PACKAGES:
            for pl, sha in tools.PACKAGES[key]["sha256"].items():
                self.assertRegex(sha, r"^[0-9a-f]{64}$", (key, pl))
        self.assertIn("linux-x64", tools.PACKAGES["gcc"]["sha256"])
        self.assertEqual(list(tools.PACKAGES["make"]["sha256"]), ["win32-x64"])


if __name__ == "__main__":
    unittest.main()
