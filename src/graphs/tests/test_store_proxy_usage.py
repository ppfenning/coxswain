"""`account_spend_on`: what one proxy account spent from a time on."""
from harness import store_proxy_usage
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

NOW = "2026-12-10T00:00:00Z"


def _row(key: str, account: str, spend: float, used_at: str) -> dict[str, object]:
    return {
        "key": key, "account_id": account, "host": "host-a", "lane": "lane-1", "run_id": "run-9", "model": "m",
        "input_tokens": 1, "output_tokens": 1, "status": 200, "spend_usd": spend, "used_at": used_at,
    }


def test_spend_is_summed_per_account_from_the_start_on(store_url):
    c = connect(store_url)
    try:
        migrate(c, NOW, default_modules())
        for row in (
            _row("1", "a", 1.5, "2026-12-09T23:59:59Z"), _row("2", "a", 2.0, "2026-12-10T01:00:00Z"),
            _row("3", "a", 0.25, "2026-12-10T02:00:00Z"), _row("4", "b", 7.0, "2026-12-10T02:00:00Z"),
        ):
            store_proxy_usage.record_usage_on(c, row)
        assert store_proxy_usage.account_spend_on(c, "a", "2026-12-10T00:00:00Z") == 2.25
        assert store_proxy_usage.account_spend_on(c, "a", "2026-12-09T00:00:00Z") == 3.75
        assert store_proxy_usage.account_spend_on(c, "none", "2026-12-09T00:00:00Z") == 0.0
    finally:
        c.close()
