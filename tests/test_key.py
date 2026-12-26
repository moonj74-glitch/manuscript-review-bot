import pytest

from manuscript_review_bot.config import ConfigError
from manuscript_review_bot.runner import KEY_ENV, make_client


def test_key_env_name():
    assert KEY_ENV == "BACKGROUND_ANTHROPIC_API_KEY"


def test_missing_key_is_a_clear_error(home, monkeypatch):
    with pytest.raises(ConfigError, match="BACKGROUND_ANTHROPIC_API_KEY"):
        make_client()


def test_plain_anthropic_key_is_ignored(home, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-plain")
    with pytest.raises(ConfigError):
        make_client()


def test_background_key_is_used(home, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-plain")
    monkeypatch.setenv(KEY_ENV, "sk-ant-background")
    client = make_client()
    assert client.api_key == "sk-ant-background"


def test_cli_run_without_key_gives_a_plain_message(home, books, capsys):
    from manuscript_review_bot import cli
    from conftest import make_manuscript

    assert cli.main(["init"]) == 0
    cfg_path = home / "config.toml"
    text = cfg_path.read_text()
    cfg_path.write_text(text.replace(
        "watch_folders = [\n  'C:\\Users\\jason\\iCloudDrive\\Books',\n  'C:\\Users\\jason\\Dropbox\\Moon Book',\n]",
        f"watch_folders = ['{books}']"))
    make_manuscript(books, "TP Mv6 - The Third Presence.docx")
    capsys.readouterr()
    assert cli.main(["run"]) == 2
    assert "BACKGROUND_ANTHROPIC_API_KEY is not set" in capsys.readouterr().out
    from manuscript_review_bot.state import RunLock
    assert RunLock(home / "run.lock").acquire()  # it let go
