"""Data retention, backup maintenance, and runtime app settings.

Retention aggregates raw ``token_usage`` rows older than the cutoff into
``usage_daily`` (one row per Shanghai day × agent × model × project) and then
deletes them — aggregate reads UNION both tables (see
``backend.db.models._usage_source``) so trends and totals keep full history
while the raw-detail tables stay bounded.

Backups use SQLite's online backup API into ``data/backups/``, keeping the
newest N files.  A background task runs retention + auto-backup at most once
every 24 hours.

Runtime app settings (``data/app_settings.json``, defaults ← file ← env)
also live here: retention/backup knobs plus ``theme`` (theme id shared with
the desktop widget) and ``widget`` (cards / agents / on_top / bounds / opacity).
Reads tolerate corrupt values (fall back to defaults); PUT updates are
strictly validated.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite

from backend.config import settings
from backend.db import database as db_module

logger = logging.getLogger(__name__)

_MAINTENANCE_INTERVAL_SECONDS = 3600
_MAINTENANCE_MIN_GAP_SECONDS = 24 * 3600

_BACKUP_NAME_RE = re.compile(r"^token_statistic_\d{8}_\d{6}\.db$")

# Shanghai-day expression shared with fetch_trend (UTC → +8 → date part)
_DAY_EXPR = "substr(datetime(replace(substr(timestamp,1,19),'T',' '),'+8 hours'),1,10)"

WIDGET_CARD_IDS = (
    "today_tokens", "today_cost", "cache_ratio",
    "request_count", "quota_summary", "agent_top",
)
THEME_IDS = ("classic", "obsidian", "daylight", "amber", "neon")

_BOUNDS_KEYS = ("x", "y", "width", "height")
_DOCK_EDGES = ("left", "right", "top")

_DEFAULT_APP_SETTINGS: dict = {
    "retention_days": 0,  # 0 = keep raw records forever
    "backup_keep": 10,
    "auto_backup": True,
    "theme": "amber",
    "widget": {
        "cards": ["today_tokens", "today_cost", "cache_ratio", "request_count"],
        "agents": [],        # 空 = 默认「库里有数据的全部 agent」，由前端解析
        "on_top": True,
        "bounds": None,      # {x, y, width, height} 整数，或 None（自由浮动位置）
        "opacity": 1.0,      # 整窗不透明度 [0.3, 1.0]（Form.Opacity，LWA_ALPHA）
        "auto_dock": True,   # 拖到屏幕边缘自动贴边收起
        "dock": None,        # None 或 {edge: left/right/top, monitor, offset}
        "hotkey": "Ctrl+Alt+W",  # 显示/隐藏小组件的全局快捷键；None = 禁用
    },
}

_ENV_OVERRIDES = {
    "retention_days": "TOKEN_STAT_RETENTION_DAYS",
    "backup_keep": "TOKEN_STAT_BACKUP_KEEP",
    "auto_backup": "TOKEN_STAT_AUTO_BACKUP",
}

_task: asyncio.Task | None = None

# 串行化设置的读-校验-写：并发 PUT（拖拽 bounds × 切主题 × 设置弹层）
# 在 to_thread 写盘处让出事件循环，无锁时后写会覆盖先写 → 丢失更新。
# 所有写者都经同一后端进程的 HTTP 路由，进程内锁足够。
# Python 3.10+ 的 asyncio.Lock 创建时不绑定 loop，模块级定义安全。
_settings_lock = asyncio.Lock()


# ── App settings (runtime-editable, persisted next to the DB) ───────


def _app_settings_path() -> Path:
    return settings.db_path.parent / "app_settings.json"


def _write_settings_file(path: Path, data: dict) -> None:
    """原子替换写盘：同目录 tmp 写入 + os.replace。

    崩溃中途写不能留下截断的 app_settings.json——读路径对损坏 JSON
    静默回退默认值，等于全部设置丢失。失败时清理 tmp。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=str(path.parent), prefix=".app_settings_", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False))
            f.flush()
        os.replace(tmp_path, str(path))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_app_settings_file() -> dict:
    try:
        data = json.loads(_app_settings_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in _DEFAULT_APP_SETTINGS if k in data}


def _is_bounds_dict(b) -> bool:
    """True iff b is {x, y, width, height} with plain ints (bool is an int subclass)."""
    return isinstance(b, dict) and all(
        isinstance(b.get(k), int) and not isinstance(b.get(k), bool)
        for k in _BOUNDS_KEYS
    )


def _is_dock_dict(d) -> bool:
    """True iff d is a valid persisted dock anchor."""
    if not isinstance(d, dict) or set(d) != {"edge", "monitor", "offset"}:
        return False
    edge = d.get("edge")
    monitor = d.get("monitor")
    offset = d.get("offset")
    return (
        edge in _DOCK_EDGES
        and isinstance(monitor, str)
        and isinstance(offset, (int, float))
        and not isinstance(offset, bool)
        and 0.0 <= offset <= 1.0
    )


def _sanitize_widget(raw) -> dict:
    """Tolerant cleanup for values read from disk (corrupt → defaults)."""
    from backend.collectors.registry import COLLECTORS

    valid_agents = {c.name for c in COLLECTORS}
    w = dict(_DEFAULT_APP_SETTINGS["widget"])
    # 无条件重建列表：浅拷贝的 cards/agents 与模块级默认值是同一对象，
    # 早退分支若直接返回会让调用方原地修改永久污染默认值。
    w["cards"] = list(w["cards"])
    w["agents"] = list(w["agents"])
    if not isinstance(raw, dict):
        return w
    if isinstance(raw.get("cards"), list):
        w["cards"] = [c for c in raw["cards"] if c in WIDGET_CARD_IDS]
    if isinstance(raw.get("agents"), list):
        # isinstance 守卫在前：set 成员判断对不可哈希项（dict/list）抛 TypeError
        w["agents"] = [a for a in raw["agents"] if isinstance(a, str) and a in valid_agents]
    if isinstance(raw.get("on_top"), bool):
        w["on_top"] = raw["on_top"]
    b = raw.get("bounds")
    if _is_bounds_dict(b):
        w["bounds"] = {k: b[k] for k in _BOUNDS_KEYS}
    o = raw.get("opacity")
    if isinstance(o, (int, float)) and not isinstance(o, bool) and 0.3 <= o <= 1.0:
        w["opacity"] = float(o)
    if isinstance(raw.get("auto_dock"), bool):
        w["auto_dock"] = raw["auto_dock"]
    if _is_dock_dict(raw.get("dock")):
        d = raw["dock"]
        w["dock"] = {
            "edge": d["edge"], "monitor": d["monitor"], "offset": float(d["offset"]),
        }
    if "hotkey" in raw:
        hk = raw.get("hotkey")
        if hk is None:
            w["hotkey"] = None
        elif isinstance(hk, str):
            try:
                from backend.hotkey import normalize_hotkey

                w["hotkey"] = normalize_hotkey(hk)
            except ValueError:
                pass  # 损坏值 → 保留默认快捷键
    return w


def _validate_widget_update(incoming: dict, current: dict) -> dict:
    """Strict partial-merge validation for PUT (invalid → ValueError)."""
    from backend.collectors.registry import COLLECTORS

    valid_agents = {c.name for c in COLLECTORS}
    unknown = set(incoming) - {
        "cards", "agents", "on_top", "bounds", "opacity",
        "auto_dock", "dock", "hotkey",
    }
    if unknown:
        raise ValueError(f"unknown widget keys: {sorted(unknown)}")
    out = dict(current)
    if "cards" in incoming:
        cards = incoming["cards"]
        if not isinstance(cards, list) or any(c not in WIDGET_CARD_IDS for c in cards):
            raise ValueError(f"cards must be a list of {WIDGET_CARD_IDS}")
        out["cards"] = list(cards)
    if "agents" in incoming:
        agents = incoming["agents"]
        if not isinstance(agents, list) or any(
            not isinstance(a, str) or a not in valid_agents for a in agents
        ):
            raise ValueError("agents must be a list of registered agent ids")
        out["agents"] = list(agents)
    if "on_top" in incoming:
        if not isinstance(incoming["on_top"], bool):
            raise ValueError("on_top must be a boolean")
        out["on_top"] = incoming["on_top"]
    if "bounds" in incoming:
        b = incoming["bounds"]
        if b is not None:
            if not _is_bounds_dict(b):
                raise ValueError("bounds must be null or {x,y,width,height} integers")
            b = {k: b[k] for k in _BOUNDS_KEYS}
        out["bounds"] = b
    if "opacity" in incoming:
        o = incoming["opacity"]
        if not isinstance(o, (int, float)) or isinstance(o, bool) or not (0.3 <= o <= 1.0):
            raise ValueError("opacity must be a number in [0.3, 1.0]")
        out["opacity"] = float(o)
    if "auto_dock" in incoming:
        if not isinstance(incoming["auto_dock"], bool):
            raise ValueError("auto_dock must be a boolean")
        out["auto_dock"] = incoming["auto_dock"]
    if "dock" in incoming:
        d = incoming["dock"]
        if d is not None:
            if not _is_dock_dict(d):
                raise ValueError(
                    "dock must be null or {edge: left/right/top, monitor: string, offset: 0..1}"
                )
            d = {
                "edge": d["edge"], "monitor": d["monitor"], "offset": float(d["offset"]),
            }
        out["dock"] = d
    if "hotkey" in incoming:
        hk = incoming["hotkey"]
        if hk is None or hk == "":
            out["hotkey"] = None
        else:
            if not isinstance(hk, str):
                raise ValueError("hotkey must be a string or null")
            from backend.hotkey import normalize_hotkey

            try:
                out["hotkey"] = normalize_hotkey(hk)
            except ValueError as e:
                raise ValueError(f"invalid hotkey: {e}") from e
    return out


def get_app_settings() -> dict:
    """Effective settings: defaults ← persisted file ← environment variables."""
    merged = dict(_DEFAULT_APP_SETTINGS)
    merged.update(_read_app_settings_file())
    for key, env_name in _ENV_OVERRIDES.items():
        raw = os.environ.get(env_name)
        if raw is None or raw == "":
            continue
        # bool must be checked before int — bool is an int subclass
        if isinstance(_DEFAULT_APP_SETTINGS[key], bool):
            merged[key] = raw.strip().lower() in ("1", "true", "yes", "on")
        else:
            try:
                merged[key] = int(raw)
            except ValueError:
                logger.warning("Ignoring invalid %s=%r", env_name, raw)
    if merged.get("theme") not in THEME_IDS:
        merged["theme"] = _DEFAULT_APP_SETTINGS["theme"]
    merged["widget"] = _sanitize_widget(merged.get("widget"))
    return merged


async def update_app_settings(updates: dict) -> dict:
    """Validate and persist a partial settings update, returning effective values."""
    async with _settings_lock:
        current = _read_app_settings_file()

        for key in ("retention_days", "backup_keep"):
            if key in updates and updates[key] is not None:
                value = int(updates[key])
                if value < 0 or (key == "backup_keep" and value < 1):
                    raise ValueError(f"{key} must be a positive integer")
                current[key] = value
        if "auto_backup" in updates and updates["auto_backup"] is not None:
            current["auto_backup"] = bool(updates["auto_backup"])

        if "theme" in updates and updates["theme"] is not None:
            if updates["theme"] not in THEME_IDS:
                raise ValueError(f"theme must be one of {THEME_IDS}")
            current["theme"] = updates["theme"]
        if "widget" in updates and updates["widget"] is not None:
            if not isinstance(updates["widget"], dict):
                raise ValueError("widget must be an object")
            current["widget"] = _validate_widget_update(
                updates["widget"], _sanitize_widget(current.get("widget"))
            )

        path = _app_settings_path()
        try:
            await asyncio.to_thread(_write_settings_file, path, current)
        except OSError as e:
            raise RuntimeError(f"Failed to persist settings: {e}") from e
        return get_app_settings()


# ── Retention ───────────────────────────────────────────────────


# Agents whose stored cost_usd may be the vendor-reported actual spend —
# archiving must preserve it, not replace it with a list-price computation
# (same convention as data_migrations.REPORTED_COST_AGENTS, extended to the
# collectors that prefer actual cost when the source reports one).
_REPORTED_COST_AGENTS = ("hanako", "hermes", "hermes-win", "openclaw")

# Open Hermes sessions are re-derived from session_marks on every poll: the
# collector re-upserts ALL their hour rows, including ones older than the
# cutoff.  Archiving those hours would leave the same usage in both tables
# (aggregate reads UNION them) → double counting.  Only rows of closed
# sessions (raw_data "ended": true) are safe to archive; open-session hour
# rows stay raw until the session closes and rewrites them as ended rows.
# Bare column names (no alias): shared by the archive SELECT and the DELETE,
# and SQLite's DELETE target cannot carry an alias.
_ARCHIVABLE_WHERE = """
    timestamp < :cutoff
    AND NOT (agent IN ('hermes', 'hermes-win')
             AND COALESCE(raw_data, '') NOT LIKE '%"ended": true%')
"""


async def run_retention(retention_days: int) -> dict:
    """Archive-then-delete raw records older than ``retention_days`` days."""
    if retention_days <= 0:
        return {"disabled": True, "archived_rows": 0, "deleted_rows": 0}

    cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db = await db_module.get_db()

    reported = ",".join(f"'{a}'" for a in _REPORTED_COST_AGENTS)
    archive_sql = f"""
        INSERT INTO usage_daily
            (date, agent, model, project,
             input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
             reasoning_tokens, cost_usd, call_count)
        SELECT {_DAY_EXPR}, t.agent, t.model, t.project,
               SUM(t.input_tokens), SUM(t.output_tokens),
               SUM(t.cache_read_tokens), SUM(t.cache_write_tokens),
               SUM(t.reasoning_tokens),
               SUM(
                   CASE WHEN t.agent IN ({reported}) THEN t.cost_usd
                   ELSE (
                       t.input_tokens      * COALESCE(p.input_price, 0)      +
                       t.output_tokens     * COALESCE(p.output_price, 0)     +
                       t.cache_read_tokens * COALESCE(p.cache_read_price, 0) +
                       t.cache_write_tokens* COALESCE(p.cache_write_price,0)
                   ) / 1000000.0 END
               ),
               COUNT(*)
        FROM token_usage t
        LEFT JOIN model_pricing p ON t.model = p.model
        WHERE {_ARCHIVABLE_WHERE}
        GROUP BY 1, t.agent, t.model, t.project
        ON CONFLICT(date, agent, model, project) DO UPDATE SET
            input_tokens       = input_tokens       + excluded.input_tokens,
            output_tokens      = output_tokens      + excluded.output_tokens,
            cache_read_tokens  = cache_read_tokens  + excluded.cache_read_tokens,
            cache_write_tokens = cache_write_tokens + excluded.cache_write_tokens,
            reasoning_tokens   = reasoning_tokens   + excluded.reasoning_tokens,
            cost_usd           = cost_usd           + excluded.cost_usd,
            call_count         = call_count         + excluded.call_count
    """
    archive_cur = await db.execute(archive_sql, {"cutoff": cutoff})
    archived = archive_cur.rowcount or 0

    # Delete exactly what was archived — the same guard, or open-session
    # hour rows would be dropped without being aggregated (data loss).
    delete_cur = await db.execute(
        f"DELETE FROM token_usage WHERE {_ARCHIVABLE_WHERE}", {"cutoff": cutoff}
    )
    deleted = delete_cur.rowcount or 0
    await db.commit()

    # Reclaim disk space; harmless to fail (e.g. locked file on Windows)
    try:
        await db.execute("VACUUM")
    except aiosqlite.Error as e:
        logger.warning("VACUUM after retention failed: %s", e)

    logger.info("Retention: archived %d rows / deleted %d rows older than %s", archived, deleted, cutoff)
    return {"retention_days": retention_days, "cutoff": cutoff,
            "archived_rows": archived, "deleted_rows": deleted}


# ── Backups ─────────────────────────────────────────────────────


def _backup_dir() -> Path:
    d = settings.db_path.parent / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_backups() -> list[dict]:
    """Newest-first list of backup files with size and mtime."""
    items = []
    for f in _backup_dir().iterdir():
        if not _BACKUP_NAME_RE.match(f.name):
            continue
        try:
            stat = f.stat()
        except OSError:
            continue
        items.append({
            "name": f.name,
            "size_bytes": stat.st_size,
            "created_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
        })
    items.sort(key=lambda x: x["name"], reverse=True)
    return items


def _prune_backups(keep: int) -> int:
    removed = 0
    for item in list_backups()[max(keep, 0):]:
        try:
            (_backup_dir() / item["name"]).unlink()
            removed += 1
        except OSError as e:
            logger.warning("Failed to prune backup %s: %s", item["name"], e)
    return removed


def is_valid_backup_name(name: str) -> bool:
    return bool(_BACKUP_NAME_RE.match(name))


async def create_backup() -> dict:
    """Snapshot the live database via SQLite's online backup API."""
    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    dest_path = _backup_dir() / f"token_statistic_{timestamp}.db"

    src = await db_module.get_db()
    dest = await aiosqlite.connect(str(dest_path))
    try:
        await src.backup(dest)
    finally:
        await dest.close()

    keep = int(get_app_settings().get("backup_keep", _DEFAULT_APP_SETTINGS["backup_keep"]))
    pruned = _prune_backups(keep)

    info = {
        "name": dest_path.name,
        "size_bytes": dest_path.stat().st_size,
        "created_at": datetime.now(UTC).isoformat(),
    }
    logger.info("Backup created: %s (%d old backups pruned)", info["name"], pruned)
    return info


# ── Background task ──────────────────────────────────────────────


def _state_path() -> Path:
    return settings.db_path.parent / "maintenance_state.json"


def _seconds_since_last_run() -> float:
    try:
        state = json.loads(_state_path().read_text(encoding="utf-8"))
        last = datetime.fromisoformat(state["last_run"])
        return (datetime.now(UTC) - last).total_seconds()
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        return float("inf")


def _mark_run() -> None:
    path = _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"last_run": datetime.now(UTC).isoformat()}), encoding="utf-8"
        )
    except OSError as e:
        logger.warning("Failed to persist maintenance state: %s", e)


async def run_maintenance_cycle() -> dict:
    """One retention + auto-backup pass, honoring current settings."""
    app = get_app_settings()
    result: dict = {"retention": None, "backup": None}
    if app["retention_days"] > 0:
        result["retention"] = await run_retention(app["retention_days"])
    if app["auto_backup"]:
        result["backup"] = await create_backup()
    _mark_run()
    return result


async def _maintenance_loop() -> None:
    while True:
        try:
            if _seconds_since_last_run() >= _MAINTENANCE_MIN_GAP_SECONDS:
                await run_maintenance_cycle()
        except Exception:
            logger.exception("Maintenance cycle failed")
        await asyncio.sleep(_MAINTENANCE_INTERVAL_SECONDS)


def start_maintenance() -> bool:
    global _task
    if _task is not None and not _task.done():
        return False
    _task = asyncio.get_running_loop().create_task(_maintenance_loop())
    return True


def stop_maintenance() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        _task = None
