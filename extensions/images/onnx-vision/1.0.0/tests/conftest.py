"""Put the handler's src/ and the model_bundle helper on the path, as the Dockerfile does."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(ROOT / "layers" / "model-serving" / "python"))
