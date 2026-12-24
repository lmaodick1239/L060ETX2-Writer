"""Run py build_exe.py on Windows to package the Writer desktop app."""
from pathlib import Path
import subprocess
import sys
import venv


ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"
NAME = "L060ETX2 Writer"


def package(python):
    subprocess.run([
        python, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--onefile", "--windowed", "--name", NAME,
        "--specpath", BUILD, "--workpath", BUILD / "work",
        "--distpath", ROOT / "dist",
        "--add-data", f"{ROOT / 'RC16x15.ttf'}:.",
        "--add-data", f"{ROOT / 'Weather Icon'}:Weather Icon",
        "--collect-data", "tzdata",
        ROOT / "gui.py",
    ], cwd=ROOT, check=True)


def main():
    if sys.platform != "win32" or sys.version_info < (3, 10):
        sys.exit("Run this script on Windows with Python 3.10 or newer.")

    # Keep the build tools separate from the editor's development environment.
    env = BUILD / "venv"
    python = env / "Scripts" / "python.exe"
    if not python.is_file():
        venv.create(env, with_pip=True)
    subprocess.run([
        python, "-m", "pip", "install", "-r", ROOT / "requirements.txt",
        "PyInstaller>=6.11,<7", "tzdata",
    ], cwd=ROOT, check=True)
    package(python)

    exe = ROOT / "dist" / f"{NAME}.exe"
    if not exe.is_file():
        sys.exit(f"Build failed. Expected output at {exe}")
    print(f"Built {exe}")


if __name__ == "__main__":
    main()
