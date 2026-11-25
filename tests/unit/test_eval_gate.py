from eval.review_eval import run_gate
from eval.review_harness.eval_gate import compare_to_baseline


def outcome(**overrides) -> dict:
    return {"score": 1.0, "tp": 1, "tp_strict": 1, "noise": 0, "blocking_noise": 0, "duplicates": 0, "forbidden": 0, **overrides}


def record(case_id: str = "case_a", agent: str = "review", stale: bool = False, error: str | None = None, **fields) -> dict:
    return {"case_id": case_id, "run": 1, "agent": agent, "stale": stale, "error": error, **outcome(**fields)}


def test_a_lost_bug_or_new_noise_is_a_regression_and_the_reverse_an_improvement():
    baseline = {"outcomes": {"case_a#run1#review": outcome(), "case_b#run1#review": outcome(noise=2)}}

    result = compare_to_baseline(baseline, [record("case_a", tp=0, score=0.0), record("case_b", noise=0)])

    assert result["regressions"] == ["case_a#run1#review: score 1.0 -> 0.0", "case_a#run1#review: tp 1 -> 0"]
    assert result["improvements"] == ["case_b#run1#review: noise 2 -> 0"]
    print("OK - fewer bugs found fails the gate; less noise is reported as an improvement")


def test_a_stale_case_is_listed_not_failed_and_a_gate_that_replays_nothing_fails():
    baseline = {"outcomes": {"case_a#run1#review": outcome()}}

    result = compare_to_baseline(baseline, [record("case_a", stale=True, error="partial review")])

    assert result["stale"] == ["case_a#run1#review"] and not result["regressions"]
    assert run_gate(baseline, [record("case_a", stale=True, error="partial review")]) == 1, "nothing was checked"
    assert run_gate(baseline, [record("case_a")]) == 0
    print("OK - changed requests are re-recorded, never reported as a regression, and never pass an empty gate")


def test_a_new_error_on_a_replayed_case_is_a_regression():
    baseline = {"outcomes": {"case_a#run1#review": outcome()}}

    result = compare_to_baseline(baseline, [record("case_a", error="partial review")])

    assert result["regressions"] == ["case_a#run1#review: error 'partial review'"]
    print("OK - an agent that now fails on recorded answers fails the gate")
