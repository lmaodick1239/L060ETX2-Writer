#!/usr/bin/env python3
"""Create a verified source archive using only the Python standard library."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED


ROOT = Path(__file__).resolve().parent
ARCHIVE = "L060ETX2_WRITER_project.zip"
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
             ".ruff_cache", ".agents", ".aws", ".codex", ".idea", "build", "dist"}
SKIP_FILES = {"pairing.bin", ".env", ".git", ".ds_store", "thumbs.db"}


def raise_walk_error(error):
    raise error


def project_files(root):
    for folder, dirs, files in os.walk(root, onerror=raise_walk_error):
        folder = Path(folder)
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and not (folder / d).is_symlink())
        for name in sorted(files):
            path = folder / name
            lower = name.lower()
            if (lower in SKIP_FILES or lower.startswith(".env.")
                    or lower.endswith((".zip", ".pyc", ".pyo", ".tmp", "~"))
                    or path.is_symlink() or not path.is_file()):
                continue
            yield path


def package(root=ROOT):
    output = root / "dist"
    output.mkdir(exist_ok=True)
    destination = output / ARCHIVE
    # Only replace the previous archive after the new one passes its CRC check.
    with TemporaryDirectory(dir=output) as staging:
        archive = Path(staging) / ARCHIVE
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
            for path in project_files(root):
                bundle.write(path, path.relative_to(root))
        with ZipFile(archive) as bundle:
            corrupt = bundle.testzip()
            if corrupt is not None:
                raise BadZipFile(f"Verification failed for {corrupt}")
        archive.replace(destination)
    return destination


if __name__ == "__main__":
    try:
        print("Packaging L060ETX2 Writer...", flush=True)
        print(f"Created and verified {package()}")
    except (OSError, BadZipFile, ValueError) as error:
        print(f"Packaging failed. {error}", file=sys.stderr)
        sys.exit(1)
    finally:
        if "--pause" in sys.argv and sys.stdin.isatty():
            input("Press Enter to close.")
