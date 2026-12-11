"""Migration 0026: `proxy_usage`, additive; the proxy writes one row per forwarded request."""
from harness import store_ddl_0026, store_proxy_usage
from harness.store_ddl_0026 import ADDITIVE, statements
from harness.store_dialect import POSTGRES, SQLITE, connect
from harness.store_migrate import additive_violations, default_modules, migrate

NOW = "2026-12-10T00:00:00Z"
ROW = {
    "key": "k1", "account_id": "claude-a", "host": "host-a", "lane": "lane-1", "run_id": "run-9", "model": "m",
    "input_tokens": 3, "output_tokens": 4, "status": 200, "spend_usd": 0.5, "used_at": NOW,
}


def test_the_migration_is_one_not_null_table_keyed_on_key_and_additive():
    assert store_ddl_0026.VERSION == 26 and default_modules()[25] is store_ddl_0026 and ADDITIVE is True
    for dialect in (SQLITE, POSTGRES):
        (create,) = statements(dialect)
        assert create.startswith("CREATE TABLE IF NOT EXISTS proxy_usage (")
        assert "PRIMARY KEY (key)" in create and "REFERENCES" not in create
        assert create.count("NOT NULL") == 11
        assert additive_violations((create,), {}) == ()


def test_a_usage_row_is_stored_once_per_key(store_url):
    c = connect(store_url)
    try:
        assert migrate(c, NOW, default_modules()) >= 26
        assert store_proxy_usage.record_usage_on(c, ROW) is True
        assert store_proxy_usage.record_usage_on(c, {**ROW, "spend_usd": 9.0}) is False
        assert c.query_all("SELECT account_id, host, lane, run_id, spend_usd FROM proxy_usage") == [
            ("claude-a", "host-a", "lane-1", "run-9", 0.5)
        ]
    finally:
        c.close()
