import sys
from pathlib import Path

# The function app's modules import each other by bare name, as they do when deployed.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "usagemetrics"))
