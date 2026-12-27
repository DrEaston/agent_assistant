"""Run the isolated control-plane drill suite and print its JSON result."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.security.control_drills import render_control_drills


if __name__ == "__main__":
    print(render_control_drills())
