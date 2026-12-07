"""Run with: python main.py (or launch.bat on Windows)."""
import subprocess
import sys
from pathlib import Path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    raise SystemExit(subprocess.call([sys.executable, "-m", "streamlit", "run", str(root / "app.py"),
                                     "--server.address", "127.0.0.1"], cwd=root))
