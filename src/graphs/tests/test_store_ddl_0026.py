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


def test_spend_is_summed_per_account_from_the_start_on(store_url):
    c = connect(store_url)
    try:
        migrate(c, NOW, default_modules())
        for key, account, spend, used_at in (
            ("1", "a", 1.5, "2026-12-09T23:59:59Z"), ("2", "a", 2.0, "2026-12-10T01:00:00Z"),
            ("3", "a", 0.25, "2026-12-10T02:00:00Z"), ("4", "b", 7.0, "2026-12-10T02:00:00Z"),
        ):
            store_proxy_usage.record_usage_on(c, {**ROW, "key": key, "account_id": account, "spend_usd": spend, "used_at": used_at})
        assert store_proxy_usage.account_spend_on(c, "a", "2026-12-10T00:00:00Z") == 2.25
        assert store_proxy_usage.account_spend_on(c, "a", "2026-12-09T00:00:00Z") == 3.75
        assert store_proxy_usage.account_spend_on(c, "none", "2026-12-09T00:00:00Z") == 0.0
    finally:
        c.close()
