"""Settings from config.toml, and model credentials from the environment or .env."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

from dotenv import dotenv_values

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
Window = tuple[time, time]


class ConfigError(Exception):
    pass


def _default_hours() -> list[list[Window]]:
    return [[(time(9), time(21))] for _ in DAYS]


@dataclass
class Settings:
    slack_percent: int = 30
    gap_minutes: int = 10
    recovery_minutes: int = 30
    min_chunk_minutes: int = 25
    freeze_minutes: int = 120
    confidence: float = 0.7
    hours: list[list[Window]] = field(default_factory=_default_hours)

    def windows(self, day: date) -> list[tuple[datetime, datetime]]:
        return [
            (datetime.combine(day, start), datetime.combine(day, end))
            for start, end in self.hours[day.weekday()]
        ]

    def end_of_hours(self, day: date) -> datetime:
        """What "by Friday" means: the end of that day's available hours."""
        windows = self.windows(day)
        return windows[-1][1] if windows else datetime.combine(day, time(23, 59))


@dataclass
class Credentials:
    llm_key: str
    llm_url: str
    llm_model: str
    llm_reasoning: str  # how long the model may think first; "default" leaves it alone
    ollama_url: str
    clef_model: str


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "donna"


def database_path() -> Path:
    if override := os.environ.get("DONNA_DB"):
        return Path(override)
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "donna" / "donna.db"


def _parse_window(day: str, raw: object) -> Window:
    try:
        start, end = (time.fromisoformat(value) for value in raw)
    except (TypeError, ValueError):
        raise ConfigError(f'hours.{day}: expected ["09:00", "21:00"], got {raw!r}') from None
    if start >= end:
        raise ConfigError(f"hours.{day}: {start:%H:%M} is not before {end:%H:%M}")
    return start, end


def load_settings(path: Path | None = None) -> Settings:
    path = path or config_dir() / "config.toml"
    settings = Settings()
    if not path.exists():
        return settings
    try:
        raw = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from None

    limits = {
        "slack_percent": (0, 90),
        "gap_minutes": (0, 120),
        "recovery_minutes": (0, 240),
        "min_chunk_minutes": (5, 240),
        "freeze_minutes": (0, 1440),
        "confidence": (0, 1),
    }
    hours = raw.pop("hours", {})
    for name, value in raw.items():
        if name not in limits:
            raise ConfigError(f"{path}: unknown setting {name!r}")
        low, high = limits[name]
        kinds = (int, float) if name == "confidence" else (int,)
        if isinstance(value, bool) or not isinstance(value, kinds) or not low <= value <= high:
            raise ConfigError(f"{path}: {name} must be a number from {low} to {high}")
        setattr(settings, name, value)
    for day, windows in hours.items():
        if day not in DAYS:
            raise ConfigError(f"{path}: unknown day {day!r}, use {', '.join(DAYS)}")
        parsed = sorted(_parse_window(day, window) for window in windows)
        for (_, end), (start, _) in zip(parsed, parsed[1:], strict=False):
            if start < end:
                raise ConfigError(f"{path}: hours.{day} has overlapping times")
        settings.hours[DAYS.index(day)] = parsed
    return settings


def load_credentials(repo: Path = Path(__file__).parents[2]) -> Credentials:
    """Read on every run, so an edit to .env takes effect straight away."""
    # Real environment variables win, then ~/.config/donna/.env, then the .env in the repo.
    sources = [os.environ, dotenv_values(config_dir() / ".env"), dotenv_values(repo / ".env")]

    def setting(name: str, default: str) -> str:
        return next((source[name].strip() for source in sources if source.get(name)), default)

    return Credentials(
        llm_key=setting("DONNA_LLM_API_KEY", ""),
        llm_url=setting("DONNA_LLM_BASE_URL", "https://gen.pollinations.ai/v1").rstrip("/"),
        llm_model=setting("DONNA_LLM_MODEL", "nvidia/nemotron-3.5-lightning"),
        llm_reasoning=setting("DONNA_LLM_REASONING", "none").lower(),
        ollama_url=setting("DONNA_OLLAMA_URL", "http://localhost:11434").rstrip("/"),
        clef_model=setting("DONNA_CLEF_MODEL", "clef-flash"),
    )
