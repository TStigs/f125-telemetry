"""Phase 1 tests: Pit Wall layouts CRUD & migration 002, enriched live snapshot, track outline, and capture replay."""

import asyncio
import glob
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from urllib.parse import urlsplit

from alembic import command
from alembic.config import Config
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from backend.app import listener as listener_module
from backend.app import main as main_module
from backend.app.capture_replay import CaptureReplayController
from backend.app.database import create_db_engine, get_db
from backend.app.init_db import ALEMBIC_INI_PATH, bootstrap_db
from backend.app.listener import (
    DirectTelemetryListener,
    F126PacketCarStatusData,
    F126PacketCarTelemetry2Data,
    F126PacketCarTelemetryData,
    F126PacketLapData,
    F126PacketMotionData,
    F126PacketParticipantsData,
    F126PacketSessionData,
)
from backend.app.models import (
    Driver,
    Lap,
    PitWallLayout,
    Session,
    SessionParticipant,
    TelemetryFrame,
    Track,
)
from backend.app.raw_capture import RawCaptureWriter, iter_raw_capture


class _ASGIResponse:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self.content = body
        self.text = body.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)


class _ASGIClient:
    def __init__(self, asgi_app):
        self.app = asgi_app

    def request(self, method: str, url: str, json_body=None) -> _ASGIResponse:
        parts = urlsplit(url)
        raw_body = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        headers = [(b"host", b"testserver")]
        if json_body is not None:
            headers.append((b"content-type", b"application/json"))
            headers.append((b"content-length", str(len(raw_body)).encode("ascii")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": parts.path,
            "raw_path": parts.path.encode("ascii"),
            "query_string": parts.query.encode("ascii"),
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }

        sent = False
        status_holder = [500]
        chunks: list[bytes] = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                status_holder[0] = message["status"]
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        asyncio.run(self.app(scope, receive, send))
        return _ASGIResponse(status_holder[0], b"".join(chunks))

    def get(self, url: str) -> _ASGIResponse:
        return self.request("GET", url)

    def post(self, url: str, json=None) -> _ASGIResponse:
        return self.request("POST", url, json_body=json)

    def put(self, url: str, json=None) -> _ASGIResponse:
        return self.request("PUT", url, json_body=json)

    def delete(self, url: str) -> _ASGIResponse:
        return self.request("DELETE", url)


def _make_enriched_race_packets(session_uid: int = 777111222) -> list[bytes]:
    """Build realistic multi-car F1 2026 race packets exercising weather, marshal zones, track map, battles, fuel/ERS, and PB delta."""
    pkts: list[bytes] = []

    # 1. Session packet with 4 weather forecast samples (wetting crossover at +10m) & 3 marshal zones (1 yellow)
    ps = F126PacketSessionData()
    ps.header.packet_format = 2026
    ps.header.game_year = 26
    ps.header.packet_version = 1
    ps.header.packet_id = 1
    ps.header.session_uid = session_uid
    ps.header.session_time = 100.0
    ps.header.player_car_index = 1
    ps.weather = 1  # Light Cloud
    ps.track_temperature = 31
    ps.air_temperature = 22
    ps.total_laps = 20
    ps.track_length = 5000
    ps.session_type = 15  # Race
    ps.track_id = 27  # Imola
    ps.sector2_lap_distance_start = 1650.0
    ps.sector3_lap_distance_start = 3350.0
    ps.pit_speed_limit = 80
    ps.pit_stop_window_ideal_lap = 8
    ps.pit_stop_window_latest_lap = 12
    ps.pit_stop_rejoin_position = 5
    ps.num_marshal_zones = 3
    ps.marshal_zones[0].zone_start = 0.0
    ps.marshal_zones[0].zone_flag = 1  # green
    ps.marshal_zones[1].zone_start = 0.35
    ps.marshal_zones[1].zone_flag = 3  # yellow
    ps.marshal_zones[2].zone_start = 0.70
    ps.marshal_zones[2].zone_flag = 0  # none
    ps.forecast_accuracy = 0
    ps.num_weather_forecast_samples = 5
    # Include 1 non-matching session sample to verify filtering
    ps.weather_forecast_samples[0].session_type = 5
    ps.weather_forecast_samples[0].time_offset = 0
    ps.weather_forecast_samples[0].weather = 5
    ps.weather_forecast_samples[0].rain_percentage = 95
    # Matching race samples
    for idx, (off, wcode, rain, ttemp, tchg) in enumerate(
        [(0, 1, 10, 31, 1), (5, 2, 25, 30, 1), (10, 3, 55, 28, 1), (15, 4, 75, 26, 2)],
        start=1,
    ):
        s = ps.weather_forecast_samples[idx]
        s.session_type = 15
        s.time_offset = off
        s.weather = wcode
        s.rain_percentage = rain
        s.track_temperature = ttemp
        s.track_temperature_change = tchg
        s.air_temperature = 21
        s.air_temperature_change = 2
    pkts.append(bytes(ps))

    # 2. Participants: Car 0 = Verstappen (P1), Car 1 = Alex (Player, P2), Car 2 = Norris (P3)
    pp = F126PacketParticipantsData()
    pp.header.packet_format = 2026
    pp.header.packet_id = 4
    pp.header.session_uid = session_uid
    pp.header.session_time = 100.1
    pp.header.player_car_index = 1
    pp.num_active_cars = 3
    for idx, (ai, did, tid, num, name) in enumerate([
        (1, 9, 478, 1, b"VERSTAPPEN"),
        (0, 65535, 484, 88, b"Alex"),
        (1, 54, 484, 4, b"NORRIS"),
    ]):
        pp.participants[idx].ai_controlled = ai
        pp.participants[idx].driver_id = did
        pp.participants[idx].team_id = tid
        pp.participants[idx].race_number = num
        pp.participants[idx].name = name
        pp.participants[idx].show_online_names = 1
    pkts.append(bytes(pp))

    # 3. Car Status & Telemetry2 (F1 2026 ERS harvest limit, Active Aero, Overtake, Fuel)
    def make_status(stime: float, fuel_kg: float, fuel_margin: float) -> bytes:
        st = F126PacketCarStatusData()
        st.header.packet_format = 2026
        st.header.packet_id = 7
        st.header.session_uid = session_uid
        st.header.session_time = stime
        st.header.player_car_index = 1
        for idx, (vis, act, age) in enumerate([(17, 18, 6), (17, 18, 5), (16, 16, 1)]):
            st.car_status_data[idx].visual_tyre_compound = vis
            st.car_status_data[idx].actual_tyre_compound = act
            st.car_status_data[idx].tyre_age_laps = age
        pcs = st.car_status_data[1]
        pcs.fuel_mix = 1  # Standard
        pcs.front_brake_bias = 56
        pcs.fuel_in_tank = fuel_kg
        pcs.fuel_capacity = 110.0
        pcs.fuel_remaining_laps = fuel_margin
        pcs.drs_allowed = 1
        pcs.drs_activation_distance = 140
        pcs.ers_store_energy = 3000000.0  # 75%
        pcs.ers_deploy_mode = 3  # Overtake
        pcs.ers_deployed_this_lap = 2400000.0  # 2400 kJ
        pcs.ers_harvested_this_lap_mguk = 3100000.0  # 3100 kJ
        pcs.ers_harvested_this_lap_mguh = 0.0
        pcs.ers_harvest_limit_per_lap = 7000000.0  # 7000 kJ
        return bytes(st)

    t2 = F126PacketCarTelemetry2Data()
    t2.header.packet_format = 2026
    t2.header.packet_id = 16
    t2.header.session_uid = session_uid
    t2.header.session_time = 100.2
    t2.header.player_car_index = 1
    t2.car_telemetry2_data[1].active_aero_mode = 1
    t2.car_telemetry2_data[1].active_aero_available = 1
    t2.car_telemetry2_data[1].overtake_available = 1
    t2.car_telemetry2_data[1].overtake_active = 1
    t2.car_telemetry2_data[1].is_2026_regulations = 1
    pkts.append(bytes(t2))

    # 4. Simulate Lap 1 (building a 20-point reference distance trace, 80.0s lap) -> Lap 2 (79.0s, faster than Verstappen's 80.0s) -> Lap 3 in progress
    pkts.append(make_status(100.2, 24.0, 0.45))

    frame_id = 1000
    # Lap 1 points from 0m..4750m in 250m steps (20 points)
    for step in range(20):
        dist = step * 250.0
        t_ms = int(step * 4000)  # 4s per 250m => 80,000 ms lap
        pl = F126PacketLapData()
        pl.header.packet_format = 2026
        pl.header.packet_id = 2
        pl.header.session_uid = session_uid
        pl.header.session_time = 100.5 + step * 4.0
        pl.header.frame_identifier = frame_id
        pl.header.player_car_index = 1

        # Car 0 (P1 Verstappen)
        pl.lap_data[0].car_position = 1
        pl.lap_data[0].current_lap_num = 1
        pl.lap_data[0].lap_distance = (dist + 180.0) % 5000.0
        pl.lap_data[0].delta_to_race_leader_ms_part = 0
        pl.lap_data[0].result_status = 2

        # Car 1 (P2 Alex)
        pl.lap_data[1].car_position = 2
        pl.lap_data[1].current_lap_num = 1
        pl.lap_data[1].lap_distance = dist
        pl.lap_data[1].current_lap_time_in_ms = t_ms
        pl.lap_data[1].sector1_time_ms_part = 26400 if dist >= 1650.0 else 0
        pl.lap_data[1].sector2_time_ms_part = 27200 if dist >= 3350.0 else 0
        pl.lap_data[1].sector = 0 if dist < 1650.0 else (1 if dist < 3350.0 else 2)
        pl.lap_data[1].delta_to_car_in_front_ms_part = 2400
        pl.lap_data[1].delta_to_race_leader_ms_part = 2400
        pl.lap_data[1].result_status = 2

        # Car 2 (P3 Norris, fresh tyres, 1 stop, close behind)
        pl.lap_data[2].car_position = 3
        pl.lap_data[2].current_lap_num = 1
        pl.lap_data[2].lap_distance = max(0.0, dist - 140.0)
        pl.lap_data[2].delta_to_car_in_front_ms_part = 1800
        pl.lap_data[2].delta_to_race_leader_ms_part = 4200
        pl.lap_data[2].num_pit_stops = 1
        pl.lap_data[2].result_status = 2
        pkts.append(bytes(pl))

        # Motion packet for all 3 cars along a clean circular loop
        import math
        pm = F126PacketMotionData()
        pm.header.packet_format = 2026
        pm.header.packet_id = 0
        pm.header.session_uid = session_uid
        pm.header.session_time = 100.5 + step * 4.0
        pm.header.frame_identifier = frame_id
        pm.header.player_car_index = 1
        for c_i, c_dist in ((0, (dist + 180.0) % 5000.0), (1, dist), (2, max(0.0, dist - 140.0))):
            ang = (c_dist / 5000.0) * 2.0 * math.pi
            pm.car_motion_data[c_i].world_position_x = float(math.cos(ang) * 400.0)
            pm.car_motion_data[c_i].world_position_z = float(math.sin(ang) * 250.0)
            pm.car_motion_data[c_i].yaw = float(ang)
        pkts.append(bytes(pm))

        ct = F126PacketCarTelemetryData()
        ct.header.packet_format = 2026
        ct.header.packet_id = 6
        ct.header.session_uid = session_uid
        ct.header.session_time = 100.5 + step * 4.0
        ct.header.frame_identifier = frame_id
        ct.header.player_car_index = 1
        ct.car_telemetry_data[1].speed = 240
        ct.car_telemetry_data[1].gear = 6
        ct.car_telemetry_data[1].throttle = 0.9
        pkts.append(bytes(ct))
        frame_id += 1

    # Start of Lap 2: fuel dropped from 24.0 -> 22.6 kg (burn = 1.40 kg/lap), player completed Lap 1 in 80.0s, Verstappen in 80.5s, Norris in 79.4s
    pkts.append(make_status(181.0, 22.6, 0.42))
    pl2 = F126PacketLapData()
    pl2.header.packet_format = 2026
    pl2.header.packet_id = 2
    pl2.header.session_uid = session_uid
    pl2.header.session_time = 181.5
    pl2.header.frame_identifier = frame_id
    pl2.header.player_car_index = 1

    pl2.lap_data[0].car_position = 1
    pl2.lap_data[0].current_lap_num = 2
    pl2.lap_data[0].last_lap_time_in_ms = 80500
    pl2.lap_data[0].lap_distance = 1200.0
    pl2.lap_data[0].result_status = 2

    pl2.lap_data[1].car_position = 2
    pl2.lap_data[1].current_lap_num = 2
    pl2.lap_data[1].last_lap_time_in_ms = 80000
    pl2.lap_data[1].current_lap_time_in_ms = 15500  # vs 16000ms on Lap 1 at 1000m => -500ms live delta!
    pl2.lap_data[1].lap_distance = 1000.0
    pl2.lap_data[1].sector1_time_ms_part = 26100  # Faster than 26400 => purple/green!
    pl2.lap_data[1].delta_to_car_in_front_ms_part = 1900
    pl2.lap_data[1].delta_to_race_leader_ms_part = 1900
    pl2.lap_data[1].result_status = 2

    pl2.lap_data[2].car_position = 3
    pl2.lap_data[2].current_lap_num = 2
    pl2.lap_data[2].last_lap_time_in_ms = 79400  # 0.6s/lap faster than player!
    pl2.lap_data[2].lap_distance = 860.0
    pl2.lap_data[2].delta_to_car_in_front_ms_part = 1200
    pl2.lap_data[2].delta_to_race_leader_ms_part = 3100
    pl2.lap_data[2].num_pit_stops = 1
    pl2.lap_data[2].result_status = 2
    pkts.append(bytes(pl2))

    return pkts


class TestPitWallPhase1(unittest.TestCase):
    def _setup_temp_db(self):
        tmpdir = tempfile.mkdtemp(prefix="f1_pitwall_p1_")
        db_path = os.path.join(tmpdir, "test_p1.db")
        db_url = f"sqlite:///{db_path}"
        bootstrap_db(db_url=db_url)
        eng = create_db_engine(db_url)
        TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=eng)
        return tmpdir, db_path, db_url, eng, TestSessionLocal

    def test_alembic_002_upgrade_downgrade_and_defaults(self):
        tmpdir, db_path, db_url, eng, TestSessionLocal = self._setup_temp_db()
        try:
            db = TestSessionLocal()
            try:
                rows = db.query(PitWallLayout).order_by(PitWallLayout.sort_order.asc()).all()
                self.assertEqual(len(rows), 4)
                slugs = [r.slug for r in rows]
                self.assertEqual(slugs, ["race-wall", "quali-hotlap", "strategy-stints", "diagnostics"])
                self.assertEqual(rows[0].auto_switch_rule, "race")
                self.assertEqual(rows[1].auto_switch_rule, "quali")
                strategy_widgets = json.loads(rows[2].layout_json)
                ltw_widgets = [w for w in strategy_widgets if w["type"] == "lap-time-wear"]
                self.assertEqual(len(ltw_widgets), 1)
                self.assertEqual(
                    (ltw_widgets[0]["x"], ltw_widgets[0]["y"], ltw_widgets[0]["w"], ltw_widgets[0]["h"]),
                    (5, 0, 7, 3),
                )
                self.assertFalse(any(w["type"] == "weather-forecast" for w in strategy_widgets))
            finally:
                db.close()

            # Verify downgrade 001 drops pit_wall_layouts cleanly and re-upgrade restores it
            eng.dispose()
            cfg = Config(ALEMBIC_INI_PATH)
            cfg.set_main_option("sqlalchemy.url", db_url)
            command.downgrade(cfg, "001")
            conn = sqlite3.connect(db_path)
            tables_after_down = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            conn.close()
            self.assertNotIn("pit_wall_layouts", tables_after_down)

            command.upgrade(cfg, "head")
            conn = sqlite3.connect(db_path)
            tables_after_up = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            conn.close()
            self.assertIn("pit_wall_layouts", tables_after_up)
        finally:
            eng.dispose()

    def test_pitwall_layouts_crud_reorder_import_and_reset(self):
        tmpdir, _db_path, _db_url, eng, TestSessionLocal = self._setup_temp_db()

        def override_get_db():
            db = TestSessionLocal()
            try:
                yield db
            finally:
                db.close()

        prev_override = main_module.app.dependency_overrides.get(get_db)
        main_module.app.dependency_overrides[get_db] = override_get_db
        client = _ASGIClient(main_module.app)
        try:
            # 1. List default 4 starter pages
            res = client.get("/api/pitwall/layouts")
            self.assertEqual(res.status_code, 200)
            layouts = res.json()
            self.assertEqual(len(layouts), 4)
            race_wall_id = layouts[0]["id"]

            # 2. Create custom iPad page claiming 'race' auto_switch_rule (should clear race-wall's rule)
            create_res = client.post(
                "/api/pitwall/layouts",
                json={
                    "name": "iPad Race",
                    "description": "Compact glance screen for iPad",
                    "fit_mode": "fit",
                    "auto_switch_rule": "race",
                    "grid_cols": 12,
                    "grid_rows": 8,
                    "widgets": [
                        {"id": "w1", "type": "track-map", "x": 0, "y": 0, "w": 6, "h": 5, "config": {"labels": "around"}},
                        {"id": "w2", "type": "fuel-ers", "x": 6, "y": 0, "w": 6, "h": 5, "config": {}},
                    ],
                },
            )
            self.assertEqual(create_res.status_code, 201)
            ipad_layout = create_res.json()
            self.assertEqual(ipad_layout["slug"], "ipad-race")
            self.assertEqual(ipad_layout["auto_switch_rule"], "race")
            self.assertFalse(ipad_layout["is_builtin"])

            # Verify race-wall's auto_switch_rule was cleared so 'race' stays unique
            after_create = client.get("/api/pitwall/layouts").json()
            rw_after = next(l for l in after_create if l["id"] == race_wall_id)
            self.assertIsNone(rw_after["auto_switch_rule"])

            # 3. Validation guards
            bad_widget = client.post(
                "/api/pitwall/layouts",
                json={"name": "Bad", "widgets": [{"id": "x", "type": "not-real", "x": 0, "y": 0, "w": 2, "h": 2}]},
            )
            self.assertEqual(bad_widget.status_code, 400)

            # 4. Update custom layout & clear auto_switch_rule
            upd = client.put(
                f"/api/pitwall/layouts/{ipad_layout['id']}",
                json={"name": "iPad Race Pro", "fit_mode": "scroll", "clear_auto_switch_rule": True},
            )
            self.assertEqual(upd.status_code, 200)
            self.assertEqual(upd.json()["name"], "iPad Race Pro")
            self.assertEqual(upd.json()["fit_mode"], "scroll")
            self.assertIsNone(upd.json()["auto_switch_rule"])

            # 5. Reorder tabs
            reorder = client.post(
                "/api/pitwall/layouts/reorder",
                json={"layout_ids": [ipad_layout["id"], race_wall_id]},
            )
            self.assertEqual(reorder.status_code, 200)
            self.assertEqual(reorder.json()[0]["id"], ipad_layout["id"])
            self.assertEqual(reorder.json()[1]["id"], race_wall_id)

            # 6. Import layout JSON
            imp = client.post(
                "/api/pitwall/layouts/import",
                json={
                    "overwrite": False,
                    "layouts": [
                        {
                            "name": "Wet Specialist",
                            "slug": "wet-specialist",
                            "fit_mode": "fit",
                            "widgets": [
                                {"id": "wf", "type": "weather-forecast", "x": 0, "y": 0, "w": 12, "h": 4, "config": {}}
                            ],
                        }
                    ],
                },
            )
            self.assertEqual(imp.status_code, 200)
            self.assertEqual(imp.json()["imported_count"], 1)

            # 7. Reset defaults restores race-wall rule without deleting custom pages
            rst = client.post("/api/pitwall/layouts/reset-defaults")
            self.assertEqual(rst.status_code, 200)
            rst_layouts = rst.json()
            self.assertEqual(len(rst_layouts), 6)
            rw_restored = next(l for l in rst_layouts if l["slug"] == "race-wall")
            self.assertEqual(rw_restored["auto_switch_rule"], "race")

            # 8. Delete custom page succeeds; deleting down to last page refuses 400
            del_res = client.delete(f"/api/pitwall/layouts/{ipad_layout['id']}")
            self.assertEqual(del_res.status_code, 200)
            self.assertTrue(del_res.json()["deleted"])
        finally:
            if prev_override is None:
                main_module.app.dependency_overrides.pop(get_db, None)
            else:
                main_module.app.dependency_overrides[get_db] = prev_override
            eng.dispose()

    def test_enriched_live_snapshot_metrics_in_memory(self):
        mem_listener = DirectTelemetryListener(memory_only=True, raw_capture_enabled=False)
        for pkt in _make_enriched_race_packets():
            ok = mem_listener.process_raw_packet(pkt, now=time.time(), record_raw=False)
            self.assertTrue(ok)

        snap = mem_listener.get_live_snapshot()
        self.assertEqual(snap["source"], "ps5")
        self.assertEqual(snap["session"]["track_name"], "Imola")
        self.assertEqual(snap["session"]["session_category"], "race")
        self.assertEqual(snap["session"]["sector_1_end_m"], 1650.0)
        self.assertEqual(snap["session"]["sector_2_end_m"], 3350.0)

        # Weather forecast filtered to Race (4 samples) + wetting crossover at +10 min -> Intermediate
        weather = snap["weather"]
        self.assertEqual(len(weather["forecast"]), 4)
        self.assertEqual(weather["forecast"][0]["time_offset_min"], 0)
        self.assertIsNotNone(weather["crossover_alert"])
        self.assertEqual(weather["crossover_alert"]["direction"], "wetting")
        self.assertEqual(weather["crossover_alert"]["target_tyre"], "Intermediate")
        self.assertEqual(weather["crossover_alert"]["in_minutes"], 10)

        # Track map: 3 cars with X/Z, 3 marshal zones (1 yellow), pit exit ghost with coordinates
        tmap = snap["track_map"]
        self.assertEqual(len(tmap["cars"]), 3)
        self.assertEqual(len(tmap["marshal_zones"]), 3)
        self.assertEqual(tmap["marshal_zones"][1]["flag"], "yellow")
        self.assertIsNotNone(tmap["pit_exit_ghost"])
        self.assertIsNotNone(tmap["pit_exit_ghost"]["x"])
        self.assertIsNotNone(tmap["pit_exit_ghost"]["z"])

        # Fuel & ERS strategy (F1 2026 regs)
        car = snap["car"]
        self.assertEqual(car["fuel_mix_label"], "Standard")
        self.assertAlmostEqual(car["fuel_burn_kg_per_lap"], 1.4, places=2)
        self.assertGreater(car["fuel_laps_in_tank"], 15.0)
        self.assertEqual(car["ers_deploy_mode_label"], "Overtake")
        self.assertEqual(car["ers_harvest_limit_kj"], 7000.0)
        self.assertTrue(car["active_aero_available"])
        self.assertTrue(car["overtake_available"])
        self.assertTrue(car["is_2026_regulations"])
        self.assertEqual(car["front_brake_bias"], 56)

        # Battle & Pace Intelligence: player (80.0s) catching Verstappen (80.5s) at +0.5s/lap;
        # Norris (79.4s, fresh tyres, 1 stop, 1.2s behind) catching player at +0.6s/lap with undercut_threat!
        battle = snap["battle"]
        self.assertEqual(battle["ahead"]["driver_name"], "Max Verstappen")
        self.assertAlmostEqual(battle["ahead"]["closing_rate_s_per_lap"], 0.5, places=2)
        self.assertAlmostEqual(battle["ahead"]["est_laps_to_drs"], 1.8, places=1)
        self.assertEqual(battle["behind"]["driver_name"], "Lando Norris")
        self.assertAlmostEqual(battle["behind"]["closing_rate_s_per_lap"], 0.6, places=2)
        self.assertTrue(battle["behind"]["undercut_threat"])

        # Live PB Delta & Sector Color: at 1000m on Lap 2 (15500ms vs 16000ms on Lap 1 => -500ms)
        lap = snap["lap"]
        self.assertEqual(lap["best_lap_ms"], 80000)
        self.assertEqual(lap["delta_session_best_ms"], -500)
        self.assertEqual(lap["delta_last_lap_ms"], -500)
        self.assertEqual(lap["sector_1_status"], "purple")

    def test_track_outline_and_capture_replay_zero_db_writes(self):
        tmpdir, _db_path, _db_url, eng, TestSessionLocal = self._setup_temp_db()
        cap_dir = os.path.join(tmpdir, "caps")
        os.makedirs(cap_dir, exist_ok=True)

        # Seed a track + 120 telemetry frames so /api/tracks/{id}/outline derives a clean DB outline
        db = TestSessionLocal()
        try:
            track = Track(
                game_track_id=27,
                slug="imola",
                name="Imola",
                length_m=5000.0,
                sector_1_end_m=1650.0,
                sector_2_end_m=3350.0,
            )
            db.add(track)
            db.flush()
            drv = Driver(display_name="Alex", normalized_name="alex", is_ai=False)
            db.add(drv)
            db.flush()
            sess = Session(
                track_id=track.id,
                session_uid="777111222",
                session_type="Race",
                total_laps=20,
                track_length_m=5000.0,
            )
            db.add(sess)
            db.flush()
            sp = SessionParticipant(
                session_id=sess.id,
                driver_id=drv.id,
                car_index=1,
                is_player=True,
                is_ai=False,
            )
            db.add(sp)
            db.flush()
            lap = Lap(
                session_participant_id=sp.id,
                lap_num=1,
                lap_status="completed",
                lap_time_ms=80000,
                is_valid=True,
                frame_count=120,
            )
            db.add(lap)
            db.flush()
            import math
            for i in range(120):
                d = (i / 120.0) * 5000.0
                ang = (d / 5000.0) * 2.0 * math.pi
                db.add(
                    TelemetryFrame(
                        lap_id=lap.id,
                        sample_index=i,
                        frame_id=i + 1,
                        lap_time_ms=int((i / 120.0) * 80000),
                        distance_m=d,
                        speed_kph=220.0,
                        world_x_m=math.cos(ang) * 400.0,
                        world_z_m=math.sin(ang) * 250.0,
                    )
                )
            db.commit()
            track_id = track.id
            sessions_before = db.query(Session).count()
            laps_before = db.query(Lap).count()
            frames_before = db.query(TelemetryFrame).count()
        finally:
            db.close()

        # Write a synthetic .f1udp.gz capture file
        writer = RawCaptureWriter(captures_dir=cap_dir, enabled=True)
        base_ts = 1700000000.0
        for idx, pkt in enumerate(_make_enriched_race_packets(session_uid=777111222)):
            cap_path = writer.write_packet("777111222", pkt, timestamp_sec=base_ts + idx * 0.01)
        writer.close()
        cap_filename = os.path.basename(cap_path)

        def override_get_db():
            s = TestSessionLocal()
            try:
                yield s
            finally:
                s.close()

        prev_override = main_module.app.dependency_overrides.get(get_db)
        prev_cap_ctrl = main_module.capture_replay_controller
        prev_listener_session = listener_module.SessionLocal
        main_module.app.dependency_overrides[get_db] = override_get_db
        main_module.capture_replay_controller = CaptureReplayController(captures_dir=cap_dir)
        listener_module.SessionLocal = TestSessionLocal
        client = _ASGIClient(main_module.app)
        try:
            # 1. Track outline from DB
            out_res = client.get(f"/api/tracks/{track_id}/outline")
            self.assertEqual(out_res.status_code, 200)
            outline = out_res.json()
            self.assertEqual(outline["source"], "db")
            self.assertEqual(outline["point_count"], 120)
            self.assertIsNotNone(outline["bounds"])

            # 2. List replayable captures
            caps_res = client.get("/api/live/replay/captures")
            self.assertEqual(caps_res.status_code, 200)
            caps = caps_res.json()
            self.assertEqual(len(caps), 1)
            self.assertEqual(caps[0]["filename"], cap_filename)
            self.assertEqual(caps[0]["track_name"], "Imola")

            # 3. Start capture replay at 8x and verify live snapshot + pause/speed/stop
            start_res = client.post(
                f"/api/live/replay/capture/start?filename={cap_filename}&speed=8.0&loop=true"
            )
            self.assertEqual(start_res.status_code, 200)
            self.assertTrue(start_res.json()["active"])

            # Wait briefly for packets to stream through memory-only parser
            deadline = time.monotonic() + 1.5
            live_snap = None
            while time.monotonic() < deadline:
                live_snap = client.get("/api/live").json()
                if live_snap.get("source") == "replay" and len(live_snap.get("track_map", {}).get("cars", [])) >= 3:
                    break
                time.sleep(0.03)

            self.assertIsNotNone(live_snap)
            self.assertEqual(live_snap["source"], "replay")
            self.assertEqual(live_snap["replay"]["mode"], "capture")
            self.assertEqual(live_snap["session"]["track_name"], "Imola")
            self.assertEqual(len(live_snap["track_map"]["cars"]), 3)
            self.assertEqual(len(live_snap["weather"]["forecast"]), 4)

            # Live track outline resolves Imola DB outline automatically
            live_out = client.get("/api/live/track-outline").json()
            self.assertEqual(live_out["source"], "db")
            self.assertEqual(live_out["track_name"], "Imola")

            # Pause, speed change, stop
            self.assertTrue(client.post("/api/live/replay/capture/pause?paused=true").json()["paused"])
            self.assertEqual(client.post("/api/live/replay/capture/speed?speed=2.0").json()["speed"], 2.0)
            self.assertFalse(client.post("/api/live/replay/stop").json()["active"])

            # Verify ZERO DB writes occurred during capture replay
            db_check = TestSessionLocal()
            try:
                self.assertEqual(db_check.query(Session).count(), sessions_before)
                self.assertEqual(db_check.query(Lap).count(), laps_before)
                self.assertEqual(db_check.query(TelemetryFrame).count(), frames_before)
            finally:
                db_check.close()
        finally:
            main_module.capture_replay_controller.stop()
            main_module.capture_replay_controller = prev_cap_ctrl
            listener_module.SessionLocal = prev_listener_session
            if prev_override is None:
                main_module.app.dependency_overrides.pop(get_db, None)
            else:
                main_module.app.dependency_overrides[get_db] = prev_override
            eng.dispose()

    def test_real_capture_memory_only_smoke(self):
        """Read-only smoke test against a real PS5 .f1udp.gz capture if present in captures/."""
        cap_files = sorted(glob.glob(os.path.join(os.path.dirname(__file__), "../../captures/*.f1udp.gz")))
        if not cap_files:
            self.skipTest("No real .f1udp.gz capture files present")
        mem = DirectTelemetryListener(memory_only=True, raw_capture_enabled=False)
        processed = 0
        for _ts, payload in iter_raw_capture(cap_files[-1]):
            mem.process_raw_packet(payload, now=time.time(), record_raw=False)
            processed += 1
            if processed >= 2000:
                break
        snap = mem.get_live_snapshot()
        self.assertGreater(processed, 100)
        self.assertEqual(snap["ingestion"]["parse_errors"], 0)
        self.assertIsNotNone(snap["session"]["track_name"])
        self.assertIn("weather", snap)
        self.assertIn("battle", snap)
        self.assertIn("track_map", snap)


if __name__ == "__main__":
    unittest.main()
