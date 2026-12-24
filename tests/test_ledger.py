from manuscript_review_bot.config import Config
from manuscript_review_bot.ledger import Budget, Ledger, cost_of, worst_case_cost


def test_costs():
    cfg = Config()
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000}
    assert round(cost_of(cfg, "claude-opus-5-5", usage), 4) == 6.0
    assert round(cost_of(cfg, "claude-opus-5-5", usage, batch=True), 4) == 3.0
    # unknown models are charged at the highest listed price
    assert cost_of(cfg, "claude-mystery-9", usage) == cost_of(cfg, "claude-fable-5-1", usage)
    cfg.max_output_tokens = 64000
    assert round(worst_case_cost(cfg, 150_000, batch=True), 2) == round((0.6 + 1.28) / 2, 2)
    # a direct review may be declined partway and finished by Opus 5, and both are billed
    assert round(worst_case_cost(cfg, 150_000), 2) == round(0.6 + 1.28 + 0.75 + 1.6, 2)


def test_every_attempt_is_counted():
    first = {"model": "claude-opus-5-5", "input_tokens": 100_000, "output_tokens": 10_000}
    second = {"model": "claude-opus-5", "input_tokens": 100_000, "output_tokens": 20_000}
    usage = {**second, "iterations": [first, second]}
    assert round(cost_of(Config(), "claude-opus-5", usage), 4) == round(0.6 + 1.0, 4)


def test_long_prompts_to_haiku_are_priced_five_times_higher():
    cost = lambda n: cost_of(Config(), "claude-haiku-5-5", {"input_tokens": n, "output_tokens": 100_000})  # noqa: E731
    assert round(cost(100_000), 6) == 0.06 and round(cost(200_000), 6) == 0.35


def test_budget_never_lets_a_review_pass_a_cap():
    cfg = Config(monthly_cap_usd=10, per_run_cap_usd=5)
    b = Budget(cfg, spent_this_month=8.0)
    ok, why = b.fits(2.5)
    assert not ok and "monthly" in why
    b = Budget(cfg, spent_this_month=0)
    assert b.fits(4.0)[0]
    b.charge(4.0)
    ok, why = b.fits(1.5)
    assert not ok and "per-run" in why


def test_ledger_totals(tmp_path):
    cfg = Config()
    led = Ledger(tmp_path / "usage.jsonl")
    led.record(cfg, "a.docx", "claude-opus-5-5", {"input_tokens": 100_000, "output_tokens": 10_000}, "direct", "end_turn")
    led.record(cfg, "b.docx", "claude-opus-5-5", {"input_tokens": 100_000, "output_tokens": 10_000}, "batch", "end_turn", batch=True)
    assert round(led.spent(), 4) == round(0.6 + 0.3, 4)
    (tmp_path / "usage.jsonl").open("a").write("not json\n")
    assert len(led.entries()) == 2 and led.unreadable_lines() == [3]
