"""Quota monitoring API routes.

Provides endpoints for the frontend to:
  - GET  /api/quota            — fetch all provider snapshots (cached)
  - POST /api/quota/refresh    — force-refresh all providers
  - GET  /api/quota/providers  — list configured providers + status
  - PUT  /api/quota/config     — update a provider's config (e.g. session_token)
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend import paths
from backend.api.deps import require_local_or_key as _require_local_or_key
from backend.quota.base import ModelMultiplier, QuotaSnapshot, QuotaWindow
from backend.quota.forecast import forecast_window
from backend.quota.registry import get_registry

logger = logging.getLogger(__name__)

router = APIRouter(tags=["quota"])

# Kept as a module attribute so tests can point it at tmp_path.
_CONFIG_YAML = paths.quota_providers_path()


# ── Serialisation helpers ──────────────────────────────────────


def _window_to_dict(w: QuotaWindow | None) -> dict[str, Any] | None:
    if w is None:
        return None
    return {
        "used": w.used,
        "total": w.total,
        "remaining": w.remaining,
        "ratio": round(w.ratio, 4),
        "unit": w.unit,
        "reset_at": w.reset_at,
        "label": w.label,
        # 按当前消耗速度推算到重置时的用量；窗口缺少周期长度时为 null
        "forecast": forecast_window(w),
    }


def _multiplier_to_dict(m: ModelMultiplier) -> dict[str, Any]:
    return m.to_dict()


def _snapshot_to_dict(s: QuotaSnapshot) -> dict[str, Any]:
    return {
        "provider": s.provider,
        "display_name": s.display_name,
        "plan_name": s.plan_name,
        "plan_type": s.plan_type,
        "main_window": _window_to_dict(s.main_window),
        "extra_windows": [_window_to_dict(w) for w in s.extra_windows],
        "balance": s.balance,
        "free_balance": s.free_balance,
        "model_multipliers": [_multiplier_to_dict(m) for m in s.model_multipliers],
        "multiplier_note": s.multiplier_note,
        "multiplier_source": s.multiplier_source,
        "multiplier_updated_at": s.multiplier_updated_at,
        "expires_at": s.expires_at,
        "auto_renew": s.auto_renew,
        "fetched_at": s.fetched_at,
        "source": s.source,
        "error": s.error,
    }


# ── Routes ─────────────────────────────────────────────────────


@router.get("/quota")
async def get_quota():
    """Return cached quota snapshots for all enabled providers."""
    registry = get_registry()
    snapshots = await registry.fetch_all(force_refresh=False)
    return {
        "items": [_snapshot_to_dict(s) for s in snapshots],
        "total": len(snapshots),
    }


@router.post("/quota/refresh")
async def refresh_quota(request: Request):
    """Force-refresh quota data from all providers (local or API key only)."""
    _require_local_or_key(request)
    registry = get_registry()
    snapshots = await registry.fetch_all(force_refresh=True)
    return {
        "items": [_snapshot_to_dict(s) for s in snapshots],
        "total": len(snapshots),
    }


@router.post("/quota/multipliers/refresh")
async def refresh_multipliers(request: Request):
    """Re-fetch model multipliers from the vendors' documentation centres."""
    _require_local_or_key(request)
    from backend.quota import multipliers as mult_module

    updated = await mult_module.refresh()
    return {
        "updated": updated,
        "items": [s.to_dict() for s in mult_module.get_all_sets()],
    }


@router.get("/quota/providers")
async def get_providers():
    """List all configured providers with their enabled status."""
    registry = get_registry()
    result = []
    for pid, provider in registry.providers.items():
        result.append({
            "provider_id": pid,
            "display_name": provider.display_name,
            "enabled": provider.enabled,
            "has_credential": bool(provider.credential),
            "plan_type": provider.config.get("plan_type", ""),
        })
    return result


# ── Config update ──────────────────────────────────────────────


class ProviderConfigUpdate(BaseModel):
    provider: str = Field(..., description="Provider ID, e.g. 'zhipu' or 'xiaomi'")
    enabled: bool | None = None
    plan_type: str | None = None
    session_token: str | None = None
    # 百炼团队版：阿里云 AccessKey 对（RAM 子用户，只读权限）
    access_key_id: str | None = None
    access_key_secret: str | None = None


@router.put("/quota/config")
async def update_provider_config(body: ProviderConfigUpdate, request: Request):
    """Update a provider's configuration and persist to YAML.

    Only the fields that are provided (non-None) will be updated.
    """
    _require_local_or_key(request)
    pid = body.provider

    # Read current config from YAML (or env-derived values won't be persisted).
    raw: dict[str, Any] = {}
    if _CONFIG_YAML.exists():
        try:
            def _read() -> Any:
                with open(_CONFIG_YAML, "r", encoding="utf-8") as f:
                    return yaml.safe_load(f)
            raw = await asyncio.to_thread(_read) or {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to read %s: %s", _CONFIG_YAML, exc)

    providers = raw.setdefault("providers", {})
    if not isinstance(providers, dict):
        providers = {}
        raw["providers"] = providers

    prov_cfg = providers.setdefault(pid, {})
    if not isinstance(prov_cfg, dict):
        prov_cfg = {}
        providers[pid] = prov_cfg

    # Apply updates.
    if body.enabled is not None:
        prov_cfg["enabled"] = body.enabled
    if body.plan_type is not None:
        prov_cfg["plan_type"] = body.plan_type
    if body.session_token is not None:
        # Allow clearing by sending an empty string.
        prov_cfg["session_token"] = body.session_token
    if body.access_key_id is not None:
        prov_cfg["access_key_id"] = body.access_key_id
    if body.access_key_secret is not None:
        prov_cfg["access_key_secret"] = body.access_key_secret

    # Persist to YAML atomically (temp file + rename): a crash mid-write must
    # not leave a truncated config that drops every provider's credentials.
    _CONFIG_YAML.parent.mkdir(parents=True, exist_ok=True)

    def _write_atomic() -> None:
        import os
        import tempfile

        text = yaml.dump(raw, default_flow_style=False, allow_unicode=True, sort_keys=False)
        fd, tmp = tempfile.mkstemp(dir=_CONFIG_YAML.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, _CONFIG_YAML)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    try:
        await asyncio.to_thread(_write_atomic)
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to write %s: %s", _CONFIG_YAML, exc)
        raise HTTPException(status_code=500, detail=f"Failed to persist config: {exc}")

    # Reload registry to pick up new config.
    get_registry().reload()

    # Never echo the credential back in the response.
    return {
        "status": "ok",
        "provider": pid,
        "config": {
            "enabled": prov_cfg.get("enabled"),
            "plan_type": prov_cfg.get("plan_type"),
            "has_session_token": bool(prov_cfg.get("session_token")),
            "has_access_key": bool(
                prov_cfg.get("access_key_id") and prov_cfg.get("access_key_secret")
            ),
        },
    }
