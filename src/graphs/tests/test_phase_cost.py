from harness import phase_cost, store_phases
from harness.phase_cost import Estimate, Finished, PhaseShape
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

NOW = "2026-12-04T00:00:00Z"
PLAIN = PhaseShape(task_count=4, suites=(), runs_smoke=False)


def test_size_class_splits_at_the_band_edges():
    assert [phase_cost.size_class(n) for n in (0, 1, 2, 3, 6, 7, 20)] == [
        "small", "small", "small", "medium", "medium", "large", "large",
    ]


def test_no_history_gives_the_size_class_from_the_task_count_alone():
    assert phase_cost.estimate(PLAIN, []) == Estimate("medium", False, False, 0.0)


def test_similar_finished_phases_give_their_median():
    odd = [Finished(PLAIN, 100), Finished(PLAIN, 400), Finished(PLAIN, 200)]
    assert phase_cost.estimate(PLAIN, odd).expected_s == 200.0
    even = [Finished(PLAIN, 100), Finished(PLAIN, 300)]
    assert phase_cost.estimate(PLAIN, even).expected_s == 200.0


def test_a_phase_of_another_shape_is_ignored():
    smoky = PhaseShape(task_count=4, suites=(), runs_smoke=True)
    full = PhaseShape(task_count=4, suites=("full",), runs_smoke=False)
    big = PhaseShape(task_count=9, suites=(), runs_smoke=False)
    history = [Finished(smoky, 900), Finished(full, 800), Finished(big, 700), Finished(PLAIN, 50)]
    assert phase_cost.estimate(PLAIN, history).expected_s == 50.0


def test_a_task_count_in_the_same_class_counts_as_similar():
    assert phase_cost.estimate(PLAIN, [Finished(PhaseShape(6, (), False), 60)]).expected_s == 60.0


def test_smoke_on_a_large_phase_is_heavy_and_on_a_medium_one_is_not():
    assert phase_cost.estimate(PhaseShape(8, (), True), []).heavy_smoke is True
    assert phase_cost.estimate(PhaseShape(8, (), False), []).heavy_smoke is False
    assert phase_cost.estimate(PhaseShape(4, (), True), []).heavy_smoke is False


def test_the_full_suite_marker_sets_full_suite():
    assert phase_cost.estimate(PhaseShape(1, ("full",), False), []).full_suite is True
    assert phase_cost.estimate(PhaseShape(1, ("unit",), False), []).full_suite is False


def test_as_dict_is_the_plain_record():
    assert phase_cost.as_dict(Estimate("small", False, True, 12.0)) == {
        "size_class": "small", "heavy_smoke": False, "full_suite": True, "expected_s": 12.0,
    }


def test_the_ready_read_gives_each_ready_row_an_estimate_and_no_other_row(store_url):
    c = connect(store_url)
    try:
        migrate(c, NOW, default_modules())
        store_phases.apply_changes(c, [
            {"op": "insert", "initiative": "i", "phase": "p0", "band": 0, "seq": 0},
            {"op": "insert", "initiative": "i", "phase": "p1", "band": 1, "seq": 1},
            {"op": "insert", "initiative": "i", "phase": "p2", "band": 1, "seq": 2},
        ], "chair-loop")
        claim = store_phases.claim_next(c, "w", [], 1)
        assert claim is not None and claim.phase == "p0"
        assert store_phases.finish(c, claim, "w", "approved", "")
        rows = {r["phase"]: r for r in store_phases.list_rows(c)}
        assert "estimate" not in rows["p0"]
        assert rows["p1"]["estimate"] == rows["p2"]["estimate"] == {
            "size_class": "small", "heavy_smoke": False, "full_suite": False, "expected_s": 0.0,
        }
    finally:
        c.close()
