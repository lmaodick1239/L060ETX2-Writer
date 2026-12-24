from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import BadZipFile, ZipFile

from package_project import package


class PackageTests(unittest.TestCase):
    def test_project_contents_and_repeat_build(self):
        with TemporaryDirectory(prefix="Writer project ") as folder:
            root = Path(folder)
            keep = {"gui.py", "Weather Icon/50.bmp", "forwarder/app.py", ".gitignore", "DEFAULT.json"}
            skip = {".venv/bin/python", ".git/config", "forwarder/__pycache__/app.pyc",
                    "old.zip", "forwarder/Archive.zip", "build/tmp", "dist/app.exe", "pairing.bin", ".env"}
            for name in keep | skip:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"original")
            output = package(root)
            (root / "gui.py").write_bytes(b"updated")
            self.assertEqual(package(root), output)
            with ZipFile(output) as bundle:
                self.assertEqual(set(bundle.namelist()), keep)
                self.assertEqual(bundle.read("gui.py"), b"updated")

    def test_failed_verification_preserves_previous_zip(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "gui.py").write_bytes(b"original")
            output = package(root)
            (root / "gui.py").write_bytes(b"updated")
            with patch.object(ZipFile, "testzip", return_value="gui.py"):
                with self.assertRaises(BadZipFile):
                    package(root)
            with ZipFile(output) as bundle:
                self.assertEqual(bundle.read("gui.py"), b"original")
