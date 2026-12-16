import pytest

from backend.db import database as db_module
from backend.db.models import TokenRecord, insert_records

# ── Auth middleware tests ────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_auth_disabled_when_no_api_key(client, monkeypatch):
    """Requests pass through when TOKEN_STAT_API_KEY is not set."""
    from backend import config
    monkeypatch.setattr(config.settings, "api_key", "")

    res = await client.get("/api/summary?range=custom&from=2026-01-01&to=2027-01-01")
    assert res.status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_auth_missing_key_returns_401(client, monkeypatch):
    """Returns 401 when API key is required but not provided."""
    from backend import config
    monkeypatch.setattr(config.settings, "api_key", "test-secret-key")

    res = await client.get("/api/summary?range=custom&from=2026-01-01&to=2027-01-01")
    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid or missing API key"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_auth_wrong_key_returns_401(client, monkeypatch):
    """Returns 401 when API key is wrong."""
    from backend import config
    monkeypatch.setattr(config.settings, "api_key", "test-secret-key")

    res = await client.get(
        "/api/summary?range=custom&from=2026-01-01&to=2027-01-01",
        headers={"X-API-Key": "wrong-key"},
    )
    assert res.status_code == 401


@pytest.mark.integration
@pytest.mark.asyncio
async def test_auth_correct_key_returns_200(client, monkeypatch):
    """Returns 200 when correct API key is provided."""
    from backend import config
    monkeypatch.setattr(config.settings, "api_key", "test-secret-key")

    res = await client.get(
        "/api/summary?range=custom&from=2026-01-01&to=2027-01-01",
        headers={"X-API-Key": "test-secret-key"},
    )
    assert res.status_code == 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_auth_skips_non_api_paths(client, monkeypatch):
    """Non /api/ paths skip authentication."""
    from backend import config
    monkeypatch.setattr(config.settings, "api_key", "test-secret-key")

    res = await client.get("/docs")
    assert res.status_code in (200, 404)  # 404 if frontend not mounted


# ── Global exception handler tests ──────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_http_exception_not_swallowed(client):
    """HTTPException returns correct status code, not 500."""
    res = await client.get("/api/summary?range=custom&from=invalid&to=invalid")
    # Should NOT be 500 — the handler should let HTTPException pass through
    assert res.status_code != 500 or "Internal" not in res.json().get("detail", "")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_summary_empty(client):
    res = await client.get("/api/summary?range=custom&from=2026-01-01&to=2027-01-01")
    assert res.status_code == 200
    data = res.json()
    assert data["total_tokens"] == 0
    assert data["call_count"] == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_summary_with_data(client):
    db = await db_module.get_db()
    records = [
        TokenRecord(
            timestamp="2026-05-02T10:00:00Z",
            agent="claude-code",
            model="claude-sonnet-4-6",
            session_id="s1",
            input_tokens=1000,
            output_tokens=500,
            cache_read_tokens=200,
            cost_usd=0.005,
        ),
        TokenRecord(
            timestamp="2026-05-02T11:00:00Z",
            agent="hermes",
            model="gpt-4o",
            session_id="s2",
            input_tokens=2000,
            output_tokens=1000,
            cost_usd=0.01,
        ),
    ]
    await insert_records(db, records)

    res = await client.get("/api/summary?range=custom&from=2026-01-01&to=2027-01-01")
    assert res.status_code == 200
    data = res.json()
    assert data["input_tokens"] == 3000
    assert data["output_tokens"] == 1500
    assert data["call_count"] == 2
    assert len(data["breakdown"]) == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_usage_pagination(client):
    db = await db_module.get_db()
    records = [
        TokenRecord(
            timestamp=f"2026-05-02T{10 + i}:00:00Z",
            agent="claude-code",
            model="claude-sonnet-4-6",
            session_id=f"page-{i}",
            input_tokens=i * 100,
            output_tokens=i * 50,
        )
        for i in range(5)
    ]
    await insert_records(db, records)

    res = await client.get("/api/usage?page=1&limit=3&from=2026-01-01&to=2027-01-01")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 5
    assert len(data["items"]) == 3
    assert data["page"] == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_agents_endpoint(client):
    db = await db_module.get_db()
    records = [
        TokenRecord(timestamp="2026-05-02T10:00:00Z", agent="claude-code", model="m1"),
        TokenRecord(timestamp="2026-05-02T10:00:00Z", agent="hermes", model="m2"),
    ]
    await insert_records(db, records)

    res = await client.get("/api/agents")
    assert res.status_code == 200
    data = res.json()
    assert "claude-code" in data
    assert "hermes" in data


@pytest.mark.unit
def test_supported_agents_covers_registered_collectors():
    """Every registered collector must be in the /api/agents whitelist.

    The whitelist silently hides agents it doesn't know — adding a
    collector without adding its name here made qoder's records invisible
    in the filter bar.
    """
    from backend.api.constants import SUPPORTED_AGENTS
    from backend.collectors.registry import COLLECTORS

    registered = {c.name for c in COLLECTORS}
    assert registered <= SUPPORTED_AGENTS, (
        f"collectors missing from SUPPORTED_AGENTS: {registered - SUPPORTED_AGENTS}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_agents_endpoint_shows_qoder(client):
    db = await db_module.get_db()
    await insert_records(db, [
        TokenRecord(timestamp="2026-11-23T05:48:10.642Z", agent="qoder", model="kmodel-latest"),
    ])

    res = await client.get("/api/agents")
    assert res.status_code == 200
    assert "qoder" in res.json()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pricing_endpoint(client):
    res = await client.get("/api/pricing")
    assert res.status_code == 200
    data = res.json()
    assert len(data) > 0
    assert any(p["model"] == "claude-sonnet-4-6" for p in data)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_filter_by_agent(client):
    db = await db_module.get_db()
    records = [
        TokenRecord(timestamp="2026-05-02T10:00:00Z", agent="claude-code", model="m1", input_tokens=100),
        TokenRecord(timestamp="2026-05-02T10:00:00Z", agent="hermes", model="m2", input_tokens=200),
    ]
    await insert_records(db, records)

    res = await client.get("/api/summary?range=custom&from=2026-01-01&to=2027-01-01&agent=claude-code")
    assert res.status_code == 200
    data = res.json()
    assert data["input_tokens"] == 100
    assert data["call_count"] == 1


# ── Project dimension tests ──────────────────────────────────────


async def _seed_project_rows(db):
    records = [
        TokenRecord(
            timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s1", project="repo-a", input_tokens=1000, output_tokens=500,
        ),
        TokenRecord(
            timestamp="2026-05-02T11:00:00Z", agent="claude-code", model="claude-sonnet-4-6",
            session_id="s2", project="repo-a", input_tokens=200, output_tokens=100,
        ),
        TokenRecord(
            timestamp="2026-05-02T12:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s3", project="repo-b", input_tokens=50, output_tokens=25,
        ),
        # No project data (e.g. hermes) — belongs to no project group
        TokenRecord(
            timestamp="2026-05-02T13:00:00Z", agent="hermes", model="gpt-4o",
            session_id="s4", input_tokens=999, output_tokens=999,
        ),
    ]
    await insert_records(db, records)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_summary_group_by_project(client):
    db = await db_module.get_db()
    await _seed_project_rows(db)

    res = await client.get("/api/summary?range=custom&from=2026-01-01&to=2027-01-01&group_by=project")
    assert res.status_code == 200
    data = res.json()

    # Totals still cover every row, including the no-project one
    assert data["call_count"] == 4
    # Breakdown only lists named projects
    projects = {b["project"] for b in data["breakdown"]}
    assert projects == {"repo-a", "repo-b"}
    repo_a = next(b for b in data["breakdown"] if b["project"] == "repo-a")
    assert repo_a["agent"] == "" and repo_a["model"] == ""
    assert repo_a["input_tokens"] == 1200
    assert repo_a["call_count"] == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_summary_project_filter(client):
    db = await db_module.get_db()
    await _seed_project_rows(db)

    res = await client.get("/api/summary?range=custom&from=2026-01-01&to=2027-01-01&project=repo-b")
    assert res.status_code == 200
    data = res.json()
    assert data["call_count"] == 1
    assert data["input_tokens"] == 50


@pytest.mark.integration
@pytest.mark.asyncio
async def test_usage_project_and_session_filters(client):
    db = await db_module.get_db()
    await _seed_project_rows(db)

    res = await client.get("/api/usage?from=2026-01-01&to=2027-01-01&project=repo-a")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 2
    assert all(item["project"] == "repo-a" for item in data["items"])

    res = await client.get("/api/usage?from=2026-01-01&to=2027-01-01&session_id=s3")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["items"][0]["session_id"] == "s3"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_projects_endpoint(client):
    db = await db_module.get_db()
    await _seed_project_rows(db)

    res = await client.get("/api/projects")
    assert res.status_code == 200
    data = res.json()
    assert data == ["repo-a", "repo-b"]


# ── Session drill-down tests ─────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sessions_endpoint(client):
    db = await db_module.get_db()
    records = [
        # Session s1 spans two records and two models
        TokenRecord(
            timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s1", project="repo-a", input_tokens=1000, output_tokens=500,
            reasoning_tokens=80,
        ),
        TokenRecord(
            timestamp="2026-05-02T10:30:00Z", agent="zcode", model="glm-5.2",
            session_id="s1", project="repo-a", input_tokens=200, output_tokens=100,
            reasoning_tokens=20,
        ),
        # A different session, more recent
        TokenRecord(
            timestamp="2026-05-02T11:00:00Z", agent="claude-code", model="claude-sonnet-4-6",
            session_id="s2", project="repo-b", input_tokens=300, output_tokens=150,
        ),
        # No session_id — must not appear
        TokenRecord(
            timestamp="2026-05-02T12:00:00Z", agent="hermes", model="gpt-4o",
            session_id="", input_tokens=400, output_tokens=200,
        ),
    ]
    await insert_records(db, records)

    res = await client.get("/api/sessions?from=2026-01-01&to=2027-01-01")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 2
    # Newest activity first
    assert data["items"][0]["session_id"] == "s2"
    s1 = data["items"][1]
    assert s1["agent"] == "zcode"
    assert s1["project"] == "repo-a"
    assert s1["models"] == ["glm-5.2", "glm-5.3"] or s1["models"] == ["glm-5.3", "glm-5.2"]
    assert s1["call_count"] == 2
    assert s1["input_tokens"] == 1200
    assert s1["reasoning_tokens"] == 100
    assert s1["first_ts"] == "2026-05-02T10:00:00Z"
    assert s1["last_ts"] == "2026-05-02T10:30:00Z"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_sessions_endpoint_filters_and_pagination(client):
    db = await db_module.get_db()
    records = [
        TokenRecord(
            timestamp=f"2026-05-02T1{i}:00:00Z", agent="zcode", model="glm-5.3",
            session_id=f"sess-{i}", project=f"repo-{i}", input_tokens=10, output_tokens=5,
        )
        for i in range(4)
    ]
    await insert_records(db, records)

    res = await client.get("/api/sessions?from=2026-01-01&to=2027-01-01&agent=zcode&limit=2&page=2")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 4
    assert len(data["items"]) == 2

    res = await client.get("/api/sessions?from=2026-01-01&to=2027-01-01&project=repo-2")
    data = res.json()
    assert data["total"] == 1
    assert data["items"][0]["session_id"] == "sess-2"


# ── Period comparison tests ──────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_summary_compare_previous_window(client):
    db = await db_module.get_db()
    records = [
        # Current window: 2026-05-02
        TokenRecord(
            timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s1", input_tokens=1000, output_tokens=500, reasoning_tokens=100,
        ),
        # Previous window: 2026-05-01 (equal length before custom range)
        TokenRecord(
            timestamp="2026-05-01T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s0", input_tokens=500, output_tokens=250, reasoning_tokens=50,
        ),
    ]
    await insert_records(db, records)

    res = await client.get("/api/summary?range=custom&from=2026-05-02&to=2026-05-02&compare=true")
    assert res.status_code == 200
    data = res.json()
    assert data["input_tokens"] == 1000
    assert "previous" in data
    assert data["previous"]["input_tokens"] == 500
    assert data["previous"]["reasoning_tokens"] == 50
    assert "breakdown" not in data["previous"]

    # Without compare, no previous block
    res = await client.get("/api/summary?range=custom&from=2026-05-02&to=2026-05-02")
    data = res.json()
    assert "previous" not in data


# ── Trend & cache-ratio tests ────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_trend_endpoint_with_range(client):
    """Regression: fetch_trend must apply the time range correctly
    (a positional-arg bug once mapped from_ts onto the project filter)."""
    db = await db_module.get_db()
    records = [
        TokenRecord(
            timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s1", input_tokens=1000, output_tokens=500, cache_read_tokens=200,
        ),
        TokenRecord(
            timestamp="2026-05-02T11:00:00Z", agent="claude-code", model="claude-sonnet-4-6",
            session_id="s2", input_tokens=2000, output_tokens=1000, cache_read_tokens=400,
        ),
    ]
    await insert_records(db, records)

    res = await client.get("/api/trend?range=custom&from=2026-05-02&to=2026-05-02&group_by=agent&granularity=day")
    assert res.status_code == 200
    data = res.json()
    # Both agents must appear in the series for the day bucket
    names = {s["name"] for s in data["series"]}
    assert names == {"总计", "zcode", "claude-code"}
    idx = data["dates"].index("2026-05-02")
    zcode_series = next(s for s in data["series"] if s["name"] == "zcode")
    assert zcode_series["data"][idx] == 1700  # 1000 + 500 + 200


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cache_ratio_endpoint_with_range(client):
    """Regression: fetch_cache_ratio must apply the time range correctly."""
    db = await db_module.get_db()
    records = [
        TokenRecord(
            timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s1", input_tokens=800, cache_read_tokens=200,
        ),
    ]
    await insert_records(db, records)

    res = await client.get("/api/cache-ratio?range=custom&from=2026-05-02&to=2026-05-02&view=by_agent")
    assert res.status_code == 200
    data = res.json()
    assert data["overall_cache_ratio"] > 0
    items = {i["agent"]: i for i in data["items"]}
    assert "zcode" in items
    assert abs(items["zcode"]["cache_ratio"] - 0.2) < 1e-6  # 200 / (800+200)


# ── Report tests ─────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_report_endpoint(client, monkeypatch):
    import backend.exchange_rate as fx

    monkeypatch.setattr(fx, "_fetch_live_blocking", lambda: 7.0)
    fx.reset_cache()

    db = await db_module.get_db()
    records = [
        TokenRecord(
            timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s1", project="repo-a", input_tokens=1000, output_tokens=500,
            reasoning_tokens=80,
        ),
        TokenRecord(
            timestamp="2026-05-02T11:00:00Z", agent="claude-code", model="claude-sonnet-4-6",
            session_id="s2", project="repo-b", input_tokens=5000, output_tokens=2500,
        ),
        TokenRecord(
            timestamp="2026-05-01T10:00:00Z", agent="zcode", model="glm-5.3",
            session_id="s0", project="repo-a", input_tokens=100, output_tokens=50,
        ),
    ]
    await insert_records(db, records)

    res = await client.get("/api/report?range=custom&from=2026-05-02&to=2026-05-02")
    assert res.status_code == 200
    data = res.json()

    # Shanghai dates, not the UTC slice (local midnight = 16:00Z previous day)
    assert data["label"] == "2026-05-02 ~ 2026-05-02"
    assert data["totals"]["input_tokens"] == 6000
    assert data["previous"]["input_tokens"] == 100
    # Top agent by tokens is claude-code (7500 vs 1500)
    assert data["top_agents"][0]["name"] == "claude-code"
    assert len(data["top_agents"]) <= 3
    assert data["top_projects"][0]["name"] == "repo-b"
    assert isinstance(data["quota"], list)
    assert "# AI Token 用量报告" in data["markdown"]
    assert "¥" in data["markdown"]


# ── Quota config write-guard tests ───────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_quota_config_loopback_allowed(client, tmp_path, monkeypatch):
    """Loopback requests may update quota config without an API key."""
    import backend.api.quota as quota_api

    cfg = tmp_path / "quota_providers.yaml"
    cfg.write_text("", encoding="utf-8")
    monkeypatch.setattr(quota_api, "_CONFIG_YAML", cfg)

    res = await client.put(
        "/api/quota/config",
        json={"provider": "zhipu", "enabled": True, "session_token": "secret-value"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    # Credential must never be echoed back
    assert "session_token" not in body["config"]
    assert body["config"]["has_session_token"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_quota_config_remote_requires_key(tmp_path, monkeypatch):
    """Non-loopback requests need TOKEN_STAT_API_KEY set and X-API-Key sent."""
    from httpx import ASGITransport, AsyncClient

    import backend.api.quota as quota_api
    from backend import config
    from backend.main import app

    monkeypatch.setattr(config.settings, "api_key", "")
    cfg = tmp_path / "quota_providers.yaml"
    cfg.write_text("", encoding="utf-8")
    monkeypatch.setattr(quota_api, "_CONFIG_YAML", cfg)

    transport = ASGITransport(app=app, client=("10.0.0.5", 1234))
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        res = await c.put("/api/quota/config", json={"provider": "zhipu", "enabled": True})
        assert res.status_code == 403

        monkeypatch.setattr(config.settings, "api_key", "test-secret-key")
        res = await c.put(
            "/api/quota/config",
            json={"provider": "zhipu", "enabled": True},
            headers={"X-API-Key": "test-secret-key"},
        )
        assert res.status_code == 200


# ── Usage records: model filter + whole-range search ───────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_usage_model_filter_survives_pricing_join(client):
    """Regression: ``fetch_usage_page`` LEFT JOINs ``model_pricing``, which has
    its own ``model`` column — an unqualified ``model IN (...)`` filter raised
    "ambiguous column name" and the endpoint answered 500 (records view went
    blank whenever a model filter was active)."""
    db = await db_module.get_db()
    await insert_records(
        db,
        [
            TokenRecord(timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.4"),
            TokenRecord(timestamp="2026-05-02T11:00:00Z", agent="codex", model="gpt-5.1"),
        ],
    )

    res = await client.get("/api/usage?from=2026-01-01&to=2027-01-01&model=glm-5.4")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["items"][0]["model"] == "glm-5.4"

    # agent + model together must combine with AND as before
    res = await client.get(
        "/api/usage?from=2026-01-01&to=2027-01-01&agent=codex&model=glm-5.4"
    )
    assert res.status_code == 200
    assert res.json()["total"] == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_usage_search_spans_whole_range(client):
    """``q`` matches agent / model / project / session across every page of the
    selected range, and LIKE wildcards typed by the user are matched literally."""
    db = await db_module.get_db()
    await insert_records(
        db,
        [
            TokenRecord(
                timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.4",
                session_id="sess-alpha", project="ai-token-usage-statistics",
            ),
            TokenRecord(
                timestamp="2026-05-02T11:00:00Z", agent="codex", model="gpt-5.1",
                session_id="sess-beta", project="repo-b",
            ),
            TokenRecord(
                timestamp="2026-05-02T12:00:00Z", agent="qoder", model="mimo_100",
                session_id="sess-gamma", project="repo-c",
            ),
        ],
    )

    base = "/api/usage?from=2026-01-01&to=2027-01-01"

    res = await client.get(base + "&q=GLM")
    assert res.status_code == 200
    assert [r["model"] for r in res.json()["items"]] == ["glm-5.4"]

    res = await client.get(base + "&q=repo")
    assert res.json()["total"] == 2

    res = await client.get(base + "&q=sess-beta")
    assert res.json()["total"] == 1

    # "_" / "%" are LIKE wildcards: they must not widen the match
    res = await client.get(base + "&q=mimo_100")
    assert res.json()["total"] == 1
    res = await client.get(base + "&q=%")
    assert res.json()["total"] == 0

    # blank search = no search filter
    res = await client.get(base + "&q=%20%20")
    assert res.json()["total"] == 3


# ── Pricing page: per-model usage ──────────────────────────────


@pytest.mark.asyncio
async def test_pricing_usage_counts_records_per_model(client):
    """The pricing page defaults to "used models only" and sorts by spend, so
    it needs record counts per model — archived rows included."""
    from backend.db.models import fetch_model_usage_stats

    db = await db_module.get_db()
    await insert_records(
        db,
        [
            TokenRecord(timestamp="2026-05-02T10:00:00Z", agent="zcode", model="glm-5.4", input_tokens=10),
            TokenRecord(timestamp="2026-05-02T11:00:00Z", agent="zcode", model="glm-5.4", input_tokens=10),
            TokenRecord(timestamp="2026-05-02T12:00:00Z", agent="codex", model="gpt-5.1", input_tokens=10),
        ],
    )

    stats = await fetch_model_usage_stats(db)
    assert stats["glm-5.4"]["records"] == 2
    assert stats["glm-5.4"]["last_used"] == "2026-05-02T11:00:00Z"
    assert "cost_usd" in stats["gpt-5.1"]

    res = await client.get("/api/pricing/usage")
    assert res.status_code == 200
    assert res.json()["gpt-5.1"]["records"] == 1


# ── Sessions: duration / cache ratio / activity / sorting ─────


@pytest.mark.asyncio
async def test_sessions_report_duration_cache_ratio_and_sort(client):
    db = await db_module.get_db()
    await insert_records(
        db,
        [
            TokenRecord(timestamp="2026-05-02T10:00:00Z", agent="zcode", model="m1", session_id="long",
                        input_tokens=100, cache_read_tokens=900),
            TokenRecord(timestamp="2026-05-02T11:30:00Z", agent="zcode", model="m1", session_id="long",
                        input_tokens=100, cache_read_tokens=100),
            TokenRecord(timestamp="2026-05-02T12:00:00Z", agent="codex", model="m1", session_id="short",
                        input_tokens=50),
        ],
    )
    base = "/api/sessions?from=2026-01-01&to=2027-01-01"

    # default order: most recent activity first
    res = await client.get(base)
    assert [i["session_id"] for i in res.json()["items"]] == ["short", "long"]

    res = await client.get(base + "&sort=tokens")
    items = res.json()["items"]
    assert [i["session_id"] for i in items] == ["long", "short"]

    long = items[0]
    assert long["total_tokens"] == 1200
    assert long["duration_seconds"] == pytest.approx(5400)
    # same definition as the cache-ratio charts: cache_read / (input + cache_read + cache_write)
    assert long["cache_ratio"] == pytest.approx(1000 / 1200, abs=1e-3)
    assert long["activity"] == "ended"  # last activity is months ago

    # an unknown sort key falls back to the default instead of reaching SQL
    res = await client.get(base + "&sort=last_ts;DROP%20TABLE%20token_usage")
    assert res.status_code == 200
    assert [i["session_id"] for i in res.json()["items"]] == ["short", "long"]


# ── Heatmap: daily totals + weekday×hour matrix ───────────────


@pytest.mark.asyncio
async def test_heatmap_buckets_by_shanghai_day_and_hour(client):
    from backend.db import database as db_mod

    db = await db_mod.get_db()
    # 2026-12-15 22:30Z = 12-16 06:30 in Shanghai (a Wednesday); 01:00Z = 09:00
    await insert_records(
        db,
        [
            TokenRecord(timestamp="2026-12-15T22:30:00Z", agent="zcode", model="m", input_tokens=100),
            TokenRecord(timestamp="2026-12-16T01:00:00Z", agent="zcode", model="m", input_tokens=300),
            TokenRecord(timestamp="2026-12-16T01:10:00Z", agent="codex", model="m", input_tokens=50),
        ],
    )

    res = await client.get("/api/heatmap?from=2026-12-15&to=2026-12-17")
    assert res.status_code == 200
    data = res.json()

    # one entry per calendar day, zero-filled
    assert [d["date"] for d in data["days"]] == ["2026-12-15", "2026-12-16", "2026-12-17"]
    assert [d["tokens"] for d in data["days"]] == [0, 450, 0]

    # weekday index 0 = Monday … 6 = Sunday → Wednesday = 2
    assert data["hours"][2][6] == 100
    assert data["hours"][2][9] == 350
    assert sum(sum(row) for row in data["hours"]) == 450

    summary = data["summary"]
    assert summary["peak_date"] == "2026-12-16"
    assert summary["peak_weekday"] == 2
    assert summary["peak_hour"] == 9
    assert summary["active_days"] == 1
    assert summary["avg_per_active_day"] == pytest.approx(450)


@pytest.mark.asyncio
async def test_heatmap_rejects_out_of_range_window(client):
    res = await client.get("/api/heatmap?days=5000")
    assert res.status_code == 422
