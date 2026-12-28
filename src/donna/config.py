"""Settings from config.toml, and model credentials from the environment or .env."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from pathlib import Path

from dotenv import dotenv_values

from .model import State

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
Window = tuple[time, time]
# Settings from before tasks were pooled. Old files may still have them.
RETIRED = ("slack_percent", "gap_minutes", "min_chunk_minutes", "freeze_minutes")


class ConfigError(Exception):
    pass


def _default_hours() -> list[list[Window]]:
    return [[(time(9), time(21))] for _ in DAYS]


@dataclass
class Settings:
    round_minutes: int = 20
    rest_minutes: int = 5
    break_minutes: int = 15
    recovery_minutes: int = 30
    longest_part_minutes: int = 120
    shortest_part_minutes: int = 40
    settled_minutes: int = 30
    confidence: float = 0.7
    hours: list[list[Window]] = field(default_factory=_default_hours)
    # Set from the calendar, not the file: days the user said they can work until another time.
    ends: dict[date, datetime] = field(default_factory=dict)

    def on(self, state: State) -> Settings:
        """These settings with the calendar's exceptions to the usual hours."""
        return replace(self, ends={day: known.end for day, known in state.ends.items()})

    def windows(self, day: date) -> list[tuple[datetime, datetime]]:
        usual = [
            (datetime.combine(day, start), datetime.combine(day, end))
            for start, end in self.hours[day.weekday()]
        ]
        if not (end := self.ends.get(day)):
            return usual
        kept = [(start, min(stop, end)) for start, stop in usual if start < end]
        start = kept.pop()[0] if kept else datetime.combine(day, time(9))
        return [*kept, (start, end)] if start < end else kept

    def with_rests(self, work: int) -> int:
        """How long this much work takes, with a short break between rounds."""
        return work + self.rest_minutes * (max(work - 1, 0) // self.round_minutes)

    def work_in(self, minutes: int) -> int:
        """How much work gets done in this long. The reverse of `with_rests`."""
        rounds, rest = divmod(minutes, self.round_minutes + self.rest_minutes)
        return rounds * self.round_minutes + min(rest, self.round_minutes)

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
    speech_model: str = "openai/whisper-large-v3-turbo"


@dataclass
class Server:
    port: int
    hosts: list[str]  # other names it may be reached by
    site: Path  # where the web UI's files are, once there are any
    own_site: bool = False  # the user chose that place, and looks after it


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "donna"


def database_path() -> Path:
    if override := os.environ.get("DONNA_DB"):
        return Path(override)
    return data_dir() / "donna.db"


def data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "donna"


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
        "round_minutes": (5, 240),
        "rest_minutes": (0, 60),
        "break_minutes": (0, 120),
        "recovery_minutes": (0, 240),
        "longest_part_minutes": (10, 720),
        "shortest_part_minutes": (5, 240),
        "settled_minutes": (0, 240),
        "confidence": (0, 1),
    }
    hours = raw.pop("hours", {})
    for name, value in raw.items():
        if name in RETIRED:
            continue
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


def _env(repo: Path):
    """A reader for settings kept in the environment or in .env."""
    # Real environment variables win, then ~/.config/donna/.env, then the .env in the repo.
    sources = [os.environ, dotenv_values(config_dir() / ".env"), dotenv_values(repo / ".env")]

    def setting(name: str, default: str) -> str:
        return next((source[name].strip() for source in sources if source.get(name)), default)

    return setting


REPO = Path(__file__).parents[2]


def load_server(repo: Path = REPO) -> Server:
    setting = _env(repo)
    port = setting("DONNA_PORT", "4747")
    if not port.isdecimal() or not 1024 <= int(port) <= 65535:
        raise ConfigError(f"DONNA_PORT should be a number from 1024 to 65535, not {port!r}")
    site = setting("DONNA_SITE", "")
    return Server(
        int(port),
        [name.strip() for name in setting("DONNA_HOSTS", "").split(",") if name.strip()],
        Path(site).expanduser() if site else data_dir() / "web",
        own_site=bool(site),
    )


def load_credentials(repo: Path = REPO) -> Credentials:
    """Read on every run, so an edit to .env takes effect straight away."""
    setting = _env(repo)
    return Credentials(
        llm_key=setting("DONNA_LLM_API_KEY", ""),
        llm_url=setting("DONNA_LLM_BASE_URL", "https://gen.pollinations.ai/v1").rstrip("/"),
        llm_model=setting("DONNA_LLM_MODEL", "nvidia/nemotron-3.5-lightning"),
        llm_reasoning=setting("DONNA_LLM_REASONING", "none").lower(),
        ollama_url=setting("DONNA_OLLAMA_URL", "http://localhost:11434").rstrip("/"),
        clef_model=setting("DONNA_CLEF_MODEL", "clef-flash"),
        speech_model=setting("DONNA_SPEECH_MODEL", "openai/whisper-large-v3-turbo"),
    )
