"""Configurazione condivisa da CLI, campagne e console locale."""
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    root: Path
    data: Path
    profiles: Path

    def profile(self, engine="camoufox"):
        return self.profiles / engine


def settings(root=None):
    root = Path(root or ROOT).resolve()
    try:
        from dotenv import load_dotenv
        load_dotenv(root / ".env", override=False)
    except ImportError:
        pass
    return Settings(root, (root / os.getenv("IG_DATA_DIR", "data")).resolve(),
                    (root / os.getenv("IG_PROFILE_DIR", "profiles")).resolve())
