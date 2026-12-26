import httpx
import pytest

from donna import cli


@pytest.fixture
def donna(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("DONNA_DB", str(tmp_path / "donna.db"))
    monkeypatch.setenv("DONNA_LLM_API_KEY", "sk_secret")
    monkeypatch.setenv("COLUMNS", "200")

    def refuse(*args, **kwargs):
        raise httpx.ConnectError("nobody home")

    monkeypatch.setattr(httpx.Client, "post", refuse)

    def run(*words):
        monkeypatch.setattr("sys.argv", ["donna", *words])
        try:
            cli.main()
            code = 0
        except SystemExit as stop:
            code = stop.code
        finally:
            cli.log.parent.handlers.clear()
            cli.log.parent.setLevel(0)
        return code, capsys.readouterr().out

    return run


def test_dev_mode_shows_the_steps_but_not_the_key(donna):
    code, out = donna("--dev", "read", "for", "an", "hour")
    assert code == 1
    assert "read for an hour" in out
    assert "nobody home" in out
    assert "Traceback" in out
    assert "sk_secret" not in out


def test_normal_mode_stays_quiet(donna):
    code, out = donna("read for an hour")
    assert code == 1
    assert "Is it running?" in out
    assert "Traceback" not in out and "nobody home" not in out


def test_a_bug_is_reported_without_a_wall_of_text(donna, monkeypatch):
    monkeypatch.setattr(cli.Donna, "run", lambda *_: 1 / 0)
    code, out = donna("today")
    assert code == 1
    assert "ZeroDivisionError" in out and "--dev" in out
    assert "Traceback" not in out
    assert "Traceback" in donna("--dev", "today")[1]


def test_help(donna):
    code, out = donna("--help")
    assert code == 0
    assert "--dev" in out


def test_dev_mode_can_come_last(donna):
    out = donna("read for an hour", "--dev")[1]
    assert "Traceback" in out
    assert "--dev" not in out
