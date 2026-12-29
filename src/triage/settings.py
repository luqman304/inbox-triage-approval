"""Settings from config/ plus accounts and addresses from the environment."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = [
    "PUBLIC_URL",
    "ADMIN_PASSWORD",
    "INTAKE_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "MAILBOX",
    "GOOGLE_SERVICE_ACCOUNT_FILE",
    "GOOGLE_SHEET_ID",
    "SLACK_BOT_TOKEN",
    "SLACK_SIGNING_SECRET",
    "SLACK_CHANNEL",
]


def read_env_file(path: Path) -> dict:
    if not path.exists():
        return {}
    lines = (x for x in path.read_text().splitlines() if "=" in x and not x.lstrip().startswith("#"))
    pairs = (x.split("=", 1) for x in lines)
    return {k.strip(): v.strip().strip("'\"") for k, v in pairs if v.strip()}


@dataclass
class Settings:
    env: dict
    config: dict
    tone: str
    knowledge: dict[str, str]
    data_dir: Path
    tz: ZoneInfo = field(init=False)

    def __post_init__(self):
        self.tz = ZoneInfo(self.config["timezone"])
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def get(self, name: str, default: str = "") -> str:
        return self.env.get(name) or default

    def missing(self) -> list[str]:
        return [k for k in REQUIRED if not self.get(k)]


def load(env: dict | None = None) -> Settings:
    env = {**read_env_file(ROOT / ".env"), **os.environ} if env is None else env
    folder = ROOT / "config"
    knowledge = {p.stem: p.read_text() for p in sorted((folder / "knowledge").glob("*.md"))}
    config = json.loads((folder / "store.json").read_text())
    return Settings(
        env, config, (folder / "tone.md").read_text(), knowledge, Path(env.get("DATA_DIR") or ROOT / "data")
    )
