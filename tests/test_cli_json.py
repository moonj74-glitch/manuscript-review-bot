import json

from manuscript_review_bot import cli
from manuscript_review_bot.ledger import Ledger, month_key


def _init_config(home, books):
    assert cli.main(["init"]) == 0
    cfg_path = home / "config.toml"
    text = cfg_path.read_text()
    assert "watch_folders" in text
    cfg_path.write_text(text.replace("watch_folders = [", f"watch_folders = ['{books}']\n_unused = [", 1))
    return cfg_path


def test_status_json_is_machine_readable(home, books, capsys):
    _init_config(home, books)
    capsys.readouterr()
    assert cli.main(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["month"] == month_key()
    assert payload["spent_usd"] == 0 and payload["reserved_usd"] == 0
    assert payload["monthly_cap_usd"] == 150.0
    assert payload["queue"] == {} and payload["items"] == [] and payload["open_batches"] == []
    assert payload["manuscripts_found"] == 0


def test_usage_json_is_machine_readable(home, capsys):
    home.mkdir(parents=True, exist_ok=True)
    (home / "usage.jsonl").write_text(
        json.dumps({"month": month_key(), "cost_usd": 1.5, "manuscript": "x"}) + "\n"
        + json.dumps({"month": month_key(), "cost_usd": 0.25, "manuscript": "y"}) + "\n",
        encoding="utf-8",
    )
    assert cli.main(["usage", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["months"] == [{"month": month_key(), "calls": 2, "usd": 1.75}]
    assert payload["total_usd"] == 1.75
    assert Ledger(home / "usage.jsonl").by_month()[month_key()] == (2, 1.75)
