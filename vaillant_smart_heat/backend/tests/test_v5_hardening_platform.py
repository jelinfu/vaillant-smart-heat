"""V5.1.0 platform, API, security, persistence, migration, and HA client hardening tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from app.clock import VirtualClock
from app.database import Database
from app.ha_client import HAClient
from app.main import create_app
from app.migration import _create_atomic_v4_backup
from app.models import (
    AppConfig,
    GasBillingConfig,
    HAConfig,
    OccupancyConfig,
    ReliabilityConfig,
    RoomFanConfig,
    ScheduleBlock,
    redact_app_config,
)
from app.numerics import safe_elapsed_sec, safe_float, sanitize_sensitive_text


def _make_client(tmp_path: Path, name: str = "hardening.db") -> TestClient:
    clock = VirtualClock(datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc))
    app = create_app(db_path=tmp_path / name, start_background=False, clock=clock)
    return TestClient(app)


# ---------------------------------------------------------------------------
# numerics.py
# ---------------------------------------------------------------------------


def test_safe_float_rejects_invalid_and_non_finite():
    assert safe_float(3.5) == 3.5
    assert safe_float(" -12.25 ") == -12.25
    assert safe_float(0) == 0.0
    for bad in (
        None,
        True,
        False,
        "",
        "   ",
        "unavailable",
        "UNKNOWN",
        "none",
        "NaN",
        "nan",
        "inf",
        "+inf",
        "-inf",
        "infinity",
        float("nan"),
        float("inf"),
        float("-inf"),
        "abc",
        [],
        {},
    ):
        assert safe_float(bad) is None
        assert safe_float(bad, default=1.23) == 1.23


def test_sanitize_sensitive_text_redacts_urls_and_bearer_tokens():
    raw = (
        "fetch https://cal.example.com/private/abc?key=123 failed, "
        f"backup {':'.join(('webcal', '//ics.example.com/feed.ics'))}, "
        "http://ha.local:8123/api/states header Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.dummy"
    )
    sanitized = sanitize_sensitive_text(raw)
    assert "cal.example.com" not in sanitized
    assert "ics.example.com" not in sanitized
    assert "ha.local" not in sanitized
    assert "eyJhbGciOiJIUzI1NiJ9" not in sanitized
    assert sanitized.count("<redacted-url>") == 3
    assert "Bearer <redacted>" in sanitized


def test_safe_elapsed_sec_guards_rollback_and_invalid_values():
    assert safe_elapsed_sec(100.5, 90.0) == pytest.approx(10.5)
    assert safe_elapsed_sec(90.0, 100.0) == 0.0  # NTP rollback
    assert safe_elapsed_sec(100.0, None) == 0.0
    assert safe_elapsed_sec(float("nan"), 10.0) == 0.0
    assert safe_elapsed_sec(10.0, float("inf")) == 0.0
    assert safe_elapsed_sec(True, 0.0) == 0.0  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# models.py
# ---------------------------------------------------------------------------


def test_models_validation_constraints():
    # ScheduleBlock HH:MM & days 0..6
    with pytest.raises(ValidationError):
        ScheduleBlock(id="s1", name="bad", start_time="25:00", end_time="22:00")
    with pytest.raises(ValidationError):
        ScheduleBlock(id="s1", name="bad", start_time="08:00", end_time="8:00")
    with pytest.raises(ValidationError):
        ScheduleBlock(id="s1", name="bad", days=[0, 7])
    with pytest.raises(ValidationError):
        ScheduleBlock(id="s1", name="bad", days=[True])  # type: ignore[list-item]
    ok_sched = ScheduleBlock(id="s1", name="ok", start_time="07:30", end_time="22:00", days=[0, 6])
    assert ok_sched.days == [0, 6]

    # RoomFanConfig speed ordering
    with pytest.raises(ValidationError):
        RoomFanConfig(normal_speed_pct=60, boost_speed_pct=50, high_speed_pct=80)
    with pytest.raises(ValidationError):
        RoomFanConfig(normal_speed_pct=25, boost_speed_pct=85, high_speed_pct=75)
    assert RoomFanConfig(normal_speed_pct=25, boost_speed_pct=25, high_speed_pct=75).boost_speed_pct == 25

    # GasBillingConfig tier limits
    with pytest.raises(ValidationError):
        GasBillingConfig(tier1_limit_m3=500.0, tier2_limit_m3=500.0)
    with pytest.raises(ValidationError):
        GasBillingConfig(tier1_limit_m3=900.0, tier2_limit_m3=400.0)

    # ReliabilityConfig failsafe ordering
    with pytest.raises(ValidationError):
        ReliabilityConfig(failsafe_standby_temp=56.0, failsafe_max_flow_temp=55.0)
    assert ReliabilityConfig(failsafe_standby_temp=55.0, failsafe_max_flow_temp=55.0).failsafe_standby_temp == 55.0

    # OccupancyConfig eco_target_temp pet-safe lower bound >= 18.0
    assert OccupancyConfig().eco_target_temp == 19.9
    with pytest.raises(ValidationError):
        OccupancyConfig(eco_target_temp=17.9)
    assert OccupancyConfig(eco_target_temp=18.0).eco_target_temp == 18.0


def test_redact_app_config_deep_copies_and_marks_configured():
    sample_ics = "://".join(("webcal", "example.com/private.ics"))
    cfg = AppConfig(
        ha=HAConfig(ha_token="fake-secret-token"),
        occupancy=OccupancyConfig(ics_url=sample_ics),
    )
    redacted = redact_app_config(cfg)
    assert redacted.ha.ha_token == ""
    assert redacted.ha.ha_token_configured is True
    assert redacted.occupancy.ics_url == ""
    assert redacted.occupancy.ics_url_configured is True
    # Original config stays untouched
    assert cfg.ha.ha_token == "fake-secret-token"
    assert cfg.occupancy.ics_url == sample_ics

    empty_cfg = AppConfig(ha=HAConfig(ha_token="   "), occupancy=OccupancyConfig(ics_url=""))
    redacted_empty = redact_app_config(empty_cfg)
    assert redacted_empty.ha.ha_token_configured is False
    assert redacted_empty.occupancy.ics_url_configured is False


# ---------------------------------------------------------------------------
# api/routes.py
# ---------------------------------------------------------------------------


def test_config_and_write_routes_never_echo_plaintext_secrets(tmp_path: Path):
    client = _make_client(tmp_path)
    secret_token = "fake-token-do-not-echo"
    secret_ics = "://".join(("webcal", "secret.example.com/shift.ics"))

    r_ha = client.put(
        "/api/config/ha",
        json={
            "connection_mode": "demo",
            "ha_url": "http://homeassistant.local:8123",
            "ha_token": secret_token,
            "control_mode": "shadow",
        },
    )
    assert r_ha.status_code == 200
    assert r_ha.json()["ha"]["ha_token"] == ""
    assert r_ha.json()["ha"]["ha_token_configured"] is True
    assert secret_token not in r_ha.text

    r_occ = client.put(
        "/api/config/occupancy",
        json={
            "enabled": False,
            "ics_url": secret_ics,
            "eco_target_temp": 19.9,
        },
    )
    assert r_occ.status_code == 200
    assert r_occ.json()["occupancy"]["ics_url"] == ""
    assert r_occ.json()["occupancy"]["ics_url_configured"] is True
    assert secret_ics not in r_occ.text

    # Subsequent reads & other AppConfig-returning write routes must all redact
    for method, url, payload in (
        ("GET", "/api/config", None),
        ("POST", "/api/config/control-mode", {"control_mode": "shadow"}),
        ("PUT", "/api/config/entities", client.get("/api/config").json()["entities"]),
        ("PUT", "/api/config/profile", client.get("/api/config").json()["profile"]),
        ("POST", "/api/config/profile/reset-overrides", None),
        ("POST", "/api/override", {"active": False, "target_temp": 21.0, "duration_minutes": 60}),
        ("PUT", "/api/schedules", client.get("/api/config").json()["schedules"]),
        ("PUT", "/api/config/gas-billing", client.get("/api/config").json()["gas_billing"]),
        ("PUT", "/api/config/reliability", client.get("/api/config").json()["reliability"]),
    ):
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 200, f"{method} {url} failed: {resp.text}"
        body = resp.json()
        assert body["ha"]["ha_token"] == ""
        assert body["ha"]["ha_token_configured"] is True
        assert body["occupancy"]["ics_url"] == ""
        assert body["occupancy"]["ics_url_configured"] is True
        assert secret_token not in resp.text
        assert secret_ics not in resp.text


def test_upstream_502_sanitizes_and_truncates_error_detail(tmp_path: Path):
    client = _make_client(tmp_path)
    long_err = (
        "boom https://secret.example.com/path?tok=123 Bearer eyJhbGciOiJIUzI1NiJ9.xyz "
        + ("x" * 400)
    )
    with patch.object(client.app.state.engine, "scan_ha_entities", side_effect=RuntimeError(long_err)):
        r = client.get("/api/discovery/scan")
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert len(detail) <= 240
    assert "secret.example.com" not in detail
    assert "eyJhbGciOiJIUzI1NiJ9" not in detail
    assert "<redacted-url>" in detail
    assert "Bearer <redacted>" in detail


def test_telemetry_scope_literal_validation_and_default(tmp_path: Path):
    client = _make_client(tmp_path)
    r_default = client.get("/api/telemetry?hours=24")
    assert r_default.status_code == 200
    assert r_default.json()["scope"] == "today"

    r_rolling = client.get("/api/telemetry?hours=24&scope=rolling")
    assert r_rolling.status_code == 200
    assert r_rolling.json()["scope"] == "rolling"

    r_bad = client.get("/api/telemetry?hours=24&scope=invalid")
    assert r_bad.status_code == 422


# ---------------------------------------------------------------------------
# main.py (CORS & SPA path traversal)
# ---------------------------------------------------------------------------


def test_cors_disabled_by_default_and_safe_with_wildcard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SMARTHEAT_CORS_ORIGINS", raising=False)
    client = _make_client(tmp_path, "cors_default.db")
    r = client.get("/api/health", headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers

    monkeypatch.setenv("SMARTHEAT_CORS_ORIGINS", "*")
    client_wc = _make_client(tmp_path, "cors_wc.db")
    r_wc = client_wc.get("/api/health", headers={"Origin": "https://app.example.com"})
    assert r_wc.headers.get("access-control-allow-origin") == "*"
    assert r_wc.headers.get("access-control-allow-credentials") != "true"

    monkeypatch.setenv("SMARTHEAT_CORS_ORIGINS", "https://trusted.example.com")
    client_ok = _make_client(tmp_path, "cors_ok.db")
    r_ok = client_ok.get("/api/health", headers={"Origin": "https://trusted.example.com"})
    assert r_ok.headers.get("access-control-allow-origin") == "https://trusted.example.com"
    assert r_ok.headers.get("access-control-allow-credentials") == "true"


def test_serve_spa_blocks_path_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    index_html = dist_dir / "index.html"
    index_html.write_text("<html>SPA_INDEX</html>", encoding="utf-8")
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET", encoding="utf-8")

    monkeypatch.setenv("SMARTHEAT_FRONTEND_DIST", str(dist_dir))
    client = _make_client(tmp_path, "spa.db")

    # Direct traversal attempt falls back to SPA index.html
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/sub/../../secret.txt"):
        r = client.get(path)
        assert r.status_code == 200
        assert "TOP_SECRET" not in r.text
        assert "SPA_INDEX" in r.text

    # Legitimate static file inside dist_dir still served
    (dist_dir / "robots.txt").write_text("User-agent: *", encoding="utf-8")
    r_ok = client.get("/robots.txt")
    assert r_ok.status_code == 200
    assert "User-agent: *" in r_ok.text


# ---------------------------------------------------------------------------
# database.py (VACUUM OperationalError resilience)
# ---------------------------------------------------------------------------


def test_database_prune_tolerates_vacuum_operational_error(tmp_path: Path):
    db = Database(tmp_path / "vac.db")
    # Insert > 500 old rows to trigger the VACUUM branch
    old_ts = "2020-01-01T00:00:00+00:00"
    with db._connect() as conn:
        conn.executemany(
            """
            INSERT INTO telemetry (
                ts, target_temp, active_driver_mode, control_mode, room_temps_json, guard_reason
            ) VALUES (?, 20.0, 'flow_temp', 'shadow', '{}', 'old')
            """,
            [(old_ts,) for _ in range(520)],
        )

    orig_connect = db._connect

    class _ProxyConn:
        def __init__(self, real: sqlite3.Connection) -> None:
            self._real = real

        def execute(self, sql: str, *args, **kwargs):
            if sql.strip().upper().startswith("VACUUM"):
                raise sqlite3.OperationalError("cannot VACUUM from within a transaction")
            return self._real.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str):
            return getattr(self._real, name)

    from contextlib import contextmanager

    @contextmanager
    def _wrapped():
        with orig_connect() as conn:
            yield _ProxyConn(conn)

    db._connect = _wrapped  # type: ignore[method-assign]
    res = db.prune_old_records(retention_days=30)
    assert res["telemetry_deleted"] == 520
    db.close()


# ---------------------------------------------------------------------------
# migration.py (atomic backup + dirty room clamping)
# ---------------------------------------------------------------------------


def test_migration_atomic_backup_cleans_tmp_on_failure(tmp_path: Path):
    db_path = tmp_path / "smartheat.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()

    tmp_path_bak = tmp_path / "smartheat.v4.bak.db.tmp"
    with patch("app.migration.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            _create_atomic_v4_backup(db_path, conn)

    assert not (tmp_path / "smartheat.v4.bak.db").exists()
    assert not tmp_path_bak.exists()

    # Happy path creates backup atomically with no leftover .tmp file
    bak = _create_atomic_v4_backup(db_path, conn)
    assert bak is not None and bak.exists()
    assert not tmp_path_bak.exists()
    conn.close()


def test_migration_clamps_dirty_room_weights_fans_and_eco_temp(tmp_path: Path):
    db_path = tmp_path / "dirty_v4.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE kv_config (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        """
        CREATE TABLE telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, outdoor_temp REAL, forecast_temp_2h REAL,
            weighted_temp REAL, target_temp REAL, indoor_slope_c_per_h REAL, flow_temp REAL,
            return_temp REAL, boiler_burning INTEGER DEFAULT 0, active_driver_mode TEXT,
            recommended_output REAL, applied_output REAL, control_mode TEXT,
            room_temps_json TEXT, guard_reason TEXT
        )
        """
    )
    dirty_cfg = {
        "schema_version": 4,
        "ha": {"connection_mode": "demo", "ha_url": "http://example.local:8123", "ha_token": ""},
        "entities": {
            "rooms": [
                {
                    "id": "r1",
                    "name": "客厅",
                    "temp_entity": "sensor.r1",
                    "default_weight": 99.0,  # out of range
                    "fan": {
                        "enabled": True,
                        "fan_entity": "fan.r1",
                        "normal_speed_pct": 80,
                        "boost_speed_pct": 40,  # < normal
                        "high_speed_pct": 20,  # < boost
                        "quiet_start": "99:99",
                        "quiet_end": "07:00",
                    },
                },
                {
                    "id": "r2",
                    "name": "次卧",
                    "temp_entity": "sensor.r2",
                    "default_weight": -5.0,  # out of range
                },
            ]
        },
        "work_calendar": {
            "enabled": True,
            "eco_target_temp": 15.0,  # below new pet-safe ge=18.0
        },
    }
    conn.execute(
        "INSERT INTO kv_config VALUES ('app_config', ?, '2026-12-22T00:00:00+00:00')",
        (json.dumps(dirty_cfg),),
    )
    conn.commit()
    conn.close()

    db = Database(db_path, clock=VirtualClock(datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc)))
    cfg = db.load_config()
    r1 = next(r for r in cfg.entities.rooms if r.id == "r1")
    r2 = next(r for r in cfg.entities.rooms if r.id == "r2")
    assert r1.default_weight == 10.0
    assert r1.fan.normal_speed_pct <= r1.fan.boost_speed_pct <= r1.fan.high_speed_pct
    assert r1.fan.quiet_start == "22:00"
    assert r2.default_weight == 0.0
    assert cfg.occupancy.eco_target_temp == 18.0
    db.close()


# ---------------------------------------------------------------------------
# ha_client.py (force_refresh, Py3.9 TimeoutError, lazy lock, WS cache)
# ---------------------------------------------------------------------------


def test_ha_client_force_refresh_timeout_retry_and_lazy_lock():
    client = HAClient(
        HAConfig(connection_mode="ha", ha_url="http://ha.local:8123", ha_token="fake-token")
    )
    # No asyncio.Lock created at __init__ time (safe for Python 3.9 with no loop)
    assert client._session_lock is None

    async def _run():
        # 1. get_states_map(force_refresh=True) forwards force_refresh to get_states
        mock_get_states = AsyncMock(return_value=[{"entity_id": "sensor.t", "state": "21.0"}])
        client.get_states = mock_get_states  # type: ignore[method-assign]
        res = await client.get_states_map(force_refresh=True)
        mock_get_states.assert_awaited_once_with(force_refresh=True)
        assert "sensor.t" in res

        # 2. Lazy lock initializes inside running loop and reuses session safely
        s1, s2 = await asyncio.gather(
            client._get_session("http://ha.local:8123"),
            client._get_session("http://ha.local:8123"),
        )
        assert isinstance(client._session_lock, asyncio.Lock)
        assert s1 is s2
        await client.close()

        # 3. Restore real get_states and verify asyncio.TimeoutError triggers retry cleanly
        del client.get_states  # restore bound method
        calls = {"n": 0}

        class _FakeResp:
            status = 200

            def raise_for_status(self) -> None:
                return None

            async def json(self):
                return [{"entity_id": "sensor.recovered", "state": "20.5"}]

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class _FakeSession:
            closed = False

            def get(self, *args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise asyncio.TimeoutError("simulated py39 timeout")
                return _FakeResp()

            async def close(self) -> None:
                return None

        fake_session = _FakeSession()
        with patch.object(client, "_get_session", new=AsyncMock(return_value=fake_session)):
            states = await client.get_states(force_refresh=True)
        assert calls["n"] == 2
        assert states[0]["entity_id"] == "sensor.recovered"

    asyncio.run(_run())


def test_ha_client_ws_reconnect_invalidates_full_sync_cache():
    client = HAClient(
        HAConfig(connection_mode="ha", ha_url="http://ha.local:8123", ha_token="fake-token")
    )
    client._last_full_sync_at = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)

    class _FakeWS:
        def __init__(self) -> None:
            self._recv_count = 0
            self.sent = []

        async def receive_json(self):
            self._recv_count += 1
            if self._recv_count == 1:
                return {"type": "auth_required"}
            return {"type": "auth_ok"}

        async def send_json(self, payload):
            self.sent.append(payload)

        def __aiter__(self):
            return self

        async def __anext__(self):
            # Stop right after auth_ok + subscribe_events
            client._stopped = True
            raise StopAsyncIteration

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeWSSession:
        def ws_connect(self, *args, **kwargs):
            return _FakeWS()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def _run():
        with patch("app.ha_client.aiohttp.ClientSession", return_value=_FakeWSSession()):
            await client._ws_loop()

    asyncio.run(_run())
    assert client._last_full_sync_at is None
