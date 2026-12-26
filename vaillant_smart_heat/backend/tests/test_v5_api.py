"""V5 FastAPI endpoint smoke & contract tests with deterministic VirtualClock."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.clock import VirtualClock
from app.main import create_app
from app.version import APP_VERSION


def _make_client(tmp_path: Path) -> TestClient:
    clock = VirtualClock(datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc))  # 12:00 BJT
    app = create_app(db_path=tmp_path / "api_v5.db", start_background=False, clock=clock)
    return TestClient(app)


def test_v5_health_status_profile_and_reset_overrides(tmp_path: Path):
    client = _make_client(tmp_path)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["version"] == APP_VERSION

    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    snap = r_status.json()
    assert "strategy" in snap and "thermal" in snap and "occupancy_status" in snap
    assert snap["resolved_profile"]["boiler_type"] == "standard_radiator"
    assert snap["resolved_profile"]["min_active_flow_temp"] == 64.0

    # Save profile with expert override
    cfg = client.get("/api/config").json()
    assert cfg["schema_version"] == 5
    cfg["profile"]["comfort_preset"] = "fast_penetrate"
    cfg["profile"]["expert_overrides"]["upper_deadband_c"] = 0.35
    r_put = client.put("/api/config/profile", json=cfg["profile"])
    assert r_put.status_code == 200
    updated = r_put.json()
    assert updated["profile"]["comfort_preset"] == "fast_penetrate"
    assert updated["profile"]["expert_overrides"]["upper_deadband_c"] == 0.35

    snap2 = client.get("/api/status").json()
    assert snap2["resolved_profile"]["upper_deadband_c"] == 0.35
    assert "upper_deadband_c" in snap2["resolved_profile"]["overridden_fields"]

    # Reset expert overrides
    r_reset = client.post("/api/config/profile/reset-overrides")
    assert r_reset.status_code == 200
    assert r_reset.json()["profile"]["expert_overrides"]["upper_deadband_c"] is None


def test_v5_fans_test_replay_occupancy_and_analytics_routes(tmp_path: Path):
    client = _make_client(tmp_path)

    # 1. Room fan 15s test spin + stop
    r_fan = client.post(
        "/api/fans/test",
        json={
            "room_id": "master_bedroom",
            "fan_entity": "fan.aqara_master_bedroom_radiator_fan",
            "action": "start",
            "speed_pct": 50,
            "duration_sec": 15,
        },
    )
    assert r_fan.status_code == 200
    assert r_fan.json()["ok"] is True

    r_stop = client.post(
        "/api/fans/test",
        json={
            "room_id": "master_bedroom",
            "fan_entity": "fan.aqara_master_bedroom_radiator_fan",
            "action": "stop",
        },
    )
    assert r_stop.status_code == 200
    assert r_stop.json()["ok"] is True

    # 2. Closed-loop historical replay sandbox
    cfg = client.get("/api/config").json()
    cand = dict(cfg["profile"])
    cand["boiler_type"] = "condensing_modulating"
    cand["comfort_preset"] = "eco_gentle"
    r_rep = client.post("/api/replay", json={"hours": 24, "candidate_profile": cand})
    assert r_rep.status_code == 200
    rep = r_rep.json()
    assert rep["baseline"]["sub_64c_burn_minutes"] == 0.0
    assert len(rep["series"]) > 0
    assert "gas_delta_pct" in rep

    # 3. Occupancy update
    occ = dict(cfg["occupancy"])
    occ["eco_target_temp"] = 19.9
    r_occ = client.put("/api/config/occupancy", json=occ)
    assert r_occ.status_code == 200
    assert r_occ.json()["occupancy"]["eco_target_temp"] == 19.9

    # 4. Discovery, hydronic balance, telemetry today, learning
    assert client.get("/api/discovery/scan").status_code == 200
    assert client.get("/api/analytics/hydronic-balance").status_code == 200
    assert client.get("/api/telemetry?hours=24&scope=today").status_code == 200
    r_learn = client.post("/api/learning/run?apply_changes=false")
    assert r_learn.status_code == 200
    assert set(r_learn.json()["new_params"].keys()) == {
        "curve_slope",
        "curve_intercept",
        "estimated_warmup_rate_c_per_h",
    }
