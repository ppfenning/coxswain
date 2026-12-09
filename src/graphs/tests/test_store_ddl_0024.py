"""Migration 0024: `phase_queue.cartridge_sha`, additive; a queued row carries it to the claim."""
from harness import store_ddl_0024, store_phases
from harness.store_ddl_0024 import ADDED, ADDITIVE, statements
from harness.store_dialect import POSTGRES, SQLITE, connect
from harness.store_migrate import additive_violations, default_modules, migrate

NOW = "2026-12-04T00:00:00Z"


def test_the_migration_is_one_defaulted_column_and_additive_on_both_dialects():
    alter = "ALTER TABLE phase_queue ADD COLUMN cartridge_sha TEXT NOT NULL DEFAULT ''"
    assert ADDITIVE is True and ADDED == (("phase_queue", "cartridge_sha"),)
    assert statements(SQLITE) == (alter,) and statements(POSTGRES)[0] == alter
    assert additive_violations(statements(SQLITE), {}) == ()
    assert additive_violations(statements(POSTGRES), store_ddl_0024.ADDITIVE_EXEMPT) == ()
    trigger = statements(POSTGRES)[1]
    assert trigger.endswith(" ON phase_queue FOR EACH STATEMENT EXECUTE FUNCTION cox_notify()")
    listed = trigger.split("UPDATE OF ")[1].split(" ON ")[0].split(", ")
    assert "cartridge_sha" in listed and "heartbeat_at" not in listed
    assert store_ddl_0024.VERSION == 24 and default_modules()[23] is store_ddl_0024


def test_an_insert_carries_the_sha_to_the_claim_and_one_without_gets_an_empty_one(store_url):
    c = connect(store_url)
    try:
        assert migrate(c, NOW, default_modules()) >= 24
        store_phases.apply_changes(c, [
            {"op": "insert", "initiative": "i", "phase": "p1", "cartridge_sha": "abc123"},
            {"op": "insert", "initiative": "i", "phase": "p2", "band": 1, "seq": 1},
        ], "chair-loop")
        rows = {r["phase"]: r["cartridge_sha"] for r in store_phases.list_rows(c)}
        assert rows == {"p1": "abc123", "p2": ""}
    finally:
        c.close()
