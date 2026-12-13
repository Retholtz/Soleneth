from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent


def repo_path(*parts: str) -> Path:
    return REPO_ROOT.joinpath(*parts)


if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
