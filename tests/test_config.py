from datetime import date, time

import pytest

from donna.config import ConfigError, load_credentials, load_settings


def write(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_defaults_without_a_file(tmp_path):
    settings = load_settings(tmp_path / "missing.toml")
    assert settings.round_minutes == 20
    assert settings.hours[0] == [(time(9), time(21))]


def test_the_example_file_is_valid():
    from pathlib import Path

    settings = load_settings(Path(__file__).parents[1] / "config.example.toml")
    assert settings == load_settings(Path("missing.toml"))


def test_a_file_from_before_the_pool_still_works(tmp_path):
    old = "slack_percent = 30\ngap_minutes = 10\nmin_chunk_minutes = 25\nfreeze_minutes = 120\n"
    settings = load_settings(write(tmp_path, old + "[hours]\nsun = []"))
    assert settings.break_minutes == 15
    assert settings.windows(date(2026, 12, 27)) == []


@pytest.mark.parametrize(
    "text, message",
    [
        ("round_minutes = 900", "round_minutes"),
        ("slak = 1", "unknown setting"),
        ('[hours]\nmon = [["21:00", "09:00"]]', "not before"),
        ('[hours]\nmon = [["9", "x"]]', "hours.mon"),
        ('[hours]\nmon = [["09:00", "12:00"], ["11:00", "13:00"]]', "overlapping"),
        ("[hours]\nmonday = []", "unknown day"),
        ("oops", "config.toml"),
    ],
)
def test_mistakes_are_explained(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load_settings(write(tmp_path, text))


def test_the_model_in_env_is_used_and_can_change(tmp_path, monkeypatch):
    monkeypatch.delenv("DONNA_LLM_MODEL", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "none"))
    env = tmp_path / ".env"
    for model in ("one/model", "another-model"):
        env.write_text(f"DONNA_LLM_MODEL={model}\n")
        assert load_credentials(tmp_path).llm_model == model
    env.write_text("DONNA_LLM_MODEL=\n")
    assert load_credentials(tmp_path).llm_model == "nvidia/nemotron-3.5-lightning"
