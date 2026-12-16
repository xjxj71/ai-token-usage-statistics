"""Shared test fixtures for the ai-token-usage-statistics project."""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from backend.db import database as db_module
from backend.main import app


@pytest.fixture(autouse=True)
def _isolated_multiplier_cache(tmp_path, monkeypatch):
    """Keep multiplier tests hermetic: reset registry state and keep any
    persistence inside tmp_path (never the repo's data/ directory)."""
    from backend.quota import multipliers as mult_module

    monkeypatch.setattr(
        mult_module, "_persist_path", lambda: tmp_path / "model_multipliers.json"
    )
    mult_module._reset_for_tests()
    yield
    mult_module._reset_for_tests()


@pytest.fixture(autouse=True)
def _isolated_pricing_overlay():
    """The pricing table of one test's database must not leak its prices into
    the next test through the module-level MODEL_PRICING."""
    from backend.pricing import model_pricing

    model_pricing.clear_pricing_overlay()
    yield
    model_pricing.clear_pricing_overlay()


@pytest.fixture(autouse=True)
def _isolated_runtime_state(tmp_path, monkeypatch):
    """Collector health and quota-alert state must never be persisted into the
    repo's data/ directory by a test — any test that runs a collection cycle
    would otherwise write collector_health.json next to the dev database."""
    from backend import config
    from backend.collectors import health
    from backend.quota import alerts

    monkeypatch.setattr(
        config.settings, "collector_health_path", tmp_path / "collector_health.json"
    )
    monkeypatch.setattr(
        config.settings, "quota_alerts_path", tmp_path / "quota_alerts.json"
    )
    health.reset_for_tests()
    alerts.reset_for_tests()
    yield
    health.reset_for_tests()
    alerts.reset_for_tests()


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    """Provide an HTTP client with a fresh temporary database."""
    from backend import config

    db_path = tmp_path / "test.db"
    monkeypatch.setattr(config.settings, "db_path", db_path)

    await db_module.close_db()
    await db_module.init_db()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    await db_module.close_db()
