"""Migration 0025: `workers.cartridge_sha`, additive; a worker's launch records the snapshot it built with there."""
from harness import store_ddl_0025, store_phases
from harness.store_ddl_0025 import ADDED, ADDITIVE, statements
from harness.store_dialect import POSTGRES, SQLITE, connect
from harness.store_migrate import additive_violations, default_modules, migrate

NOW = "2026-12-05T00:00:00Z"


def test_the_migration_is_one_defaulted_column_and_additive_on_both_dialects():
    alter = "ALTER TABLE workers ADD COLUMN cartridge_sha TEXT NOT NULL DEFAULT ''"
    assert ADDITIVE is True and ADDED == (("workers", "cartridge_sha"),)
    assert statements(SQLITE) == (alter,) and statements(POSTGRES)[0] == alter
    assert additive_violations(statements(SQLITE), {}) == ()
    assert additive_violations(statements(POSTGRES), store_ddl_0025.ADDITIVE_EXEMPT) == ()
    trigger = statements(POSTGRES)[1]
    assert trigger.endswith(" ON workers FOR EACH STATEMENT EXECUTE FUNCTION cox_notify()")
    listed = trigger.split("UPDATE OF ")[1].split(" ON ")[0].split(", ")
    assert "cartridge_sha" in listed and "machine_id" in listed and "beat_at" not in listed
    assert store_ddl_0025.VERSION == 25 and default_modules()[24] is store_ddl_0025


def test_a_registered_worker_starts_with_none_and_keeps_what_its_launch_recorded(store_url):
    c = connect(store_url)
    try:
        assert migrate(c, NOW, default_modules()) >= 25
        assert store_phases.register(c, "w1", [], 1, "up", "v", {}, machine_id="m1").ok
        assert store_phases.list_workers(c)[0]["cartridge_sha"] == ""
        assert store_phases.record_cartridges(c, "w1", "abc123") is True
        assert store_phases.record_cartridges(c, "nobody", "abc123") is False
        assert store_phases.register(c, "w1", [], 2, "up", "v", {}, machine_id="m1").ok
        assert store_phases.list_workers(c)[0]["cartridge_sha"] == "abc123"
    finally:
        c.close()
