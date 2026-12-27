from configparser import ConfigParser
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import BadZipFile, ZipFile

from package_project import package


class PackageTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop launcher")
    def test_desktop_packages_without_a_terminal(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "Writer project"
            root.mkdir()
            for name in ("Package Project.desktop", "package_project.py"):
                shutil.copy(Path(__file__).with_name(name), root)
            launcher = root / "Package Project.desktop"
            config = ConfigParser(interpolation=None)
            config.read(launcher)
            entry = config["Desktop Entry"]
            # Xfce Terminal consumes Python's -c when KDE wraps this command.
            self.assertFalse(entry.getboolean("Terminal"))
            command = [launcher.as_uri() if arg == "%k" else arg for arg in shlex.split(entry["Exec"])]
            notify = Path(folder) / "notify-send"
            notify.write_text('#!/bin/sh\necho "$@" > "$NOTICE"\n')
            notify.chmod(0o755)
            notice = Path(folder) / "notice"
            env = dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"], NOTICE=str(notice))
            subprocess.run(command, cwd=folder, env=env, check=True, capture_output=True, timeout=10)
            archive = root / "dist" / "L060ETX2_WRITER_project.zip"
            with ZipFile(archive) as bundle:
                self.assertIn("package_project.py", bundle.namelist())
            self.assertIn(str(archive), notice.read_text())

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
