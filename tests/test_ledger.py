from manuscript_review_bot.config import Config
from manuscript_review_bot.ledger import Budget, Ledger, cost_of, worst_case_cost


def test_costs():
    cfg = Config()
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000}
    assert round(cost_of(cfg, "claude-opus-5-5", usage), 4) == 6.0
    assert round(cost_of(cfg, "claude-opus-5-5", usage, batch=True), 4) == 3.0
    # unknown models are charged at the highest listed price
    assert cost_of(cfg, "claude-mystery-9", usage) == cost_of(cfg, "claude-fable-5-2", usage)
    cfg.max_output_tokens = 64000
    assert round(worst_case_cost(cfg, 150_000), 2) == round(0.6 + 1.28, 2)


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
    assert len(led.entries()) == 2
