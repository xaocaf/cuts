import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    env = os.path.join(HERE, "env")
    if not os.path.isdir(env):
        print("creating the virtual environment...")
        subprocess.check_call([sys.executable, "-m", "venv", env])
    python = os.path.join(env, "Scripts" if sys.platform == "win32" else "bin", "python")
    print("installing the packages...")
    subprocess.check_call([python, "-m", "pip", "install", "-r", os.path.join(HERE, "requirements.txt"),
                           "scipy>=1.9"])
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("ffmpeg is missing: install it too, cuts needs it")
    print("done, run main.py")


if __name__ == "__main__":
    main()
