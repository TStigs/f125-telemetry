"""Comprehensive v3 schema, Alembic migration, UDP Packets 3/11/15, flashback, raw capture, and API tests."""

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from f1.packets import PacketEventData, PacketSessionHistoryData
from backend.app.database import create_db_engine, get_db
from backend.app.init_db import bootstrap_db, init_in_memory_db, seed_reference_data
from backend.app.listener import (
    DirectTelemetryListener,
    F126PacketCarDamageData,
    F126PacketCarStatusData,
    F126PacketCarTelemetryData,
    F126PacketFinalClassificationData,
    F126PacketLapData,
    F126PacketLapPositionsData,
    F126PacketMotionData,
    F126PacketParticipantsData,
    F126PacketSessionData,
)
from backend.app.main import app
from backend.app.models import (
    CarStateSample,
    Driver,
    Event,
    Lap,
    Penalty,
    PitStop,
    RaceEvent,
    Season,
    Session,
    SessionCondition,
    SessionParticipant,
    Team,
    Track,
    SessionResult,
    TelemetryFrame,
    TyreStint,
)
from backend.app.reingest import reingest_capture_file


class _ASGIResponse:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self.content = body
        self.text = body.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)


class _ASGIClient:
    """Zero-dependency ASGI test client exercising FastAPI routing, DI, Pydantic, and responses."""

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

    def patch(self, url: str, json=None) -> _ASGIResponse:
        return self.request("PATCH", url, json_body=json)


def _build_full_race_packets(session_uid: int = 555000111, season_link: int = 7001, weekend_link: int = 8001) -> list[bytes]:
    """Synthesize a realistic multi-car F1 2026 race sequence including Packets 0,1,2,3,4,6,7,8,10,11,15."""
    pkts: list[bytes] = []

    # 1. Packet 1: Session (Career Race at Suzuka, AI 95)
    ps = F126PacketSessionData()
    ps.header.packet_format = 2026
    ps.header.game_year = 26
    ps.header.packet_version = 1
    ps.header.packet_id = 1
    ps.header.session_uid = session_uid
    ps.header.session_time = 10.0
    ps.header.player_car_index = 0
    ps.weather = 0
    ps.track_temperature = 34
    ps.air_temperature = 24
    ps.total_laps = 5
    ps.track_length = 5807
    ps.session_type = 15  # Race
    ps.track_id = 13      # Suzuka
    ps.ai_difficulty = 95
    ps.game_mode = 31     # Driver Career '26
    ps.rule_set = 1       # Race
    ps.season_link_identifier = season_link
    ps.weekend_link_identifier = weekend_link
    ps.session_link_identifier = 9001
    pkts.append(bytes(ps))

    # 2. Packet 4: Participants (Player + Verstappen AI + 2 anonymous online humans)
    pp = F126PacketParticipantsData()
    pp.header.packet_format = 2026
    pp.header.packet_id = 4
    pp.header.session_uid = session_uid
    pp.header.session_time = 10.1
    pp.header.player_car_index = 0
    pp.num_active_cars = 4

    pp.participants[0].ai_controlled = 0
    pp.participants[0].driver_id = 65535
    pp.participants[0].team_id = 484  # McLaren '26
    pp.participants[0].race_number = 88
    pp.participants[0].name = b"Alex"
    pp.participants[0].show_online_names = 1
    pp.participants[0].platform = 3  # PS5

    pp.participants[1].ai_controlled = 1
    pp.participants[1].driver_id = 9  # Max Verstappen
    pp.participants[1].team_id = 478  # Red Bull '26
    pp.participants[1].race_number = 1
    pp.participants[1].name = b"VERSTAPPEN"
    pp.participants[1].show_online_names = 1

    # Two anonymous online opponents with show_online_names = 0
    for anon_idx in (2, 3):
        pp.participants[anon_idx].ai_controlled = 0
        pp.participants[anon_idx].driver_id = 65535
        pp.participants[anon_idx].team_id = 477
        pp.participants[anon_idx].name = b"Player"
        pp.participants[anon_idx].show_online_names = 0
    pkts.append(bytes(pp))

    # 3. Player Lap 1 frames (frames 100..104) + flashback at frame 102 + re-driven frames 102..103
    for fid, stime, ltime, dist, spd in [
        (100, 12.0, 2000, 100.0, 220),
        (101, 12.5, 2500, 140.0, 240),
        (102, 13.0, 3000, 180.0, 260),
        (103, 13.5, 3500, 220.0, 280),
        (104, 14.0, 4000, 260.0, 100),  # crash!
    ]:
        pl = F126PacketLapData()
        pl.header.packet_format = 2026
        pl.header.packet_id = 2
        pl.header.session_uid = session_uid
        pl.header.session_time = stime
        pl.header.frame_identifier = fid
        pl.header.overall_frame_identifier = fid
        pl.header.player_car_index = 0
        pl.lap_data[0].current_lap_num = 1
        pl.lap_data[0].current_lap_time_in_ms = ltime
        pl.lap_data[0].lap_distance = dist
        pl.lap_data[0].car_position = 2
        pkts.append(bytes(pl))

        pt = F126PacketCarTelemetryData()
        pt.header.packet_format = 2026
        pt.header.packet_id = 6
        pt.header.session_uid = session_uid
        pt.header.session_time = stime
        pt.header.frame_identifier = fid
        pt.header.overall_frame_identifier = fid
        pt.header.player_car_index = 0
        pt.car_telemetry_data[0].speed = spd
        pt.car_telemetry_data[0].gear = 5
        pt.car_telemetry_data[0].engine_rpm = 11200
        pt.car_telemetry_data[0].throttle = 0.9
        pkts.append(bytes(pt))

    # Packet 3: FLBK back to frame 102!
    pe_fb = PacketEventData()
    pe_fb.header.packet_format = 2026
    pe_fb.header.packet_id = 3
    pe_fb.header.session_uid = session_uid
    pe_fb.header.session_time = 13.0
    pe_fb.header.player_car_index = 0
    for i, ch in enumerate(b"FLBK"):
        pe_fb.event_string_code[i] = ch
    pe_fb.event_details.flashback.flashback_frame_identifier = 102
    pe_fb.event_details.flashback.flashback_session_time = 13.0
    pkts.append(bytes(pe_fb))

    # Re-drive cleanly from frame 102..103 with higher speed & overall_frame_id continuing
    for fid, ofid, stime, ltime, dist, spd in [
        (102, 105, 13.0, 3000, 185.0, 275),
        (103, 106, 14.2, 4200, 250.0, 295),
    ]:
        pl = F126PacketLapData()
        pl.header.packet_format = 2026
        pl.header.packet_id = 2
        pl.header.session_uid = session_uid
        pl.header.session_time = stime
        pl.header.frame_identifier = fid
        pl.header.overall_frame_identifier = ofid
        pl.header.player_car_index = 0
        pl.lap_data[0].current_lap_num = 1
        pl.lap_data[0].current_lap_time_in_ms = ltime
        pl.lap_data[0].lap_distance = dist
        pl.lap_data[0].car_position = 1
        pkts.append(bytes(pl))

        pt = F126PacketCarTelemetryData()
        pt.header.packet_format = 2026
        pt.header.packet_id = 6
        pt.header.session_uid = session_uid
        pt.header.session_time = stime
        pt.header.frame_identifier = fid
        pt.header.overall_frame_identifier = ofid
        pt.header.player_car_index = 0
        pt.car_telemetry_data[0].speed = spd
        pt.car_telemetry_data[0].gear = 6
        pt.car_telemetry_data[0].engine_rpm = 11800
        pt.car_telemetry_data[0].throttle = 1.0
        pkts.append(bytes(pt))

    # 4. Pit stop for car 1 (Verstappen) on Lap 2 via Packet 2 transitions
    for pit_status, lane_ms, stop_ms, stime, lap_n in [
        (1, 5000, 0, 180.0, 2),
        (2, 12000, 2400, 187.0, 2),
        (0, 21500, 2400, 201.5, 3),
    ]:
        pl = F126PacketLapData()
        pl.header.packet_format = 2026
        pl.header.packet_id = 2
        pl.header.session_uid = session_uid
        pl.header.session_time = stime
        pl.header.frame_identifier = 500 + int(stime)
        pl.header.overall_frame_identifier = 500 + int(stime)
        pl.header.player_car_index = 0
        pl.lap_data[0].current_lap_num = lap_n
        pl.lap_data[0].car_position = 1
        pl.lap_data[1].current_lap_num = lap_n
        pl.lap_data[1].car_position = 2
        pl.lap_data[1].pit_status = pit_status
        pl.lap_data[1].pit_lane_time_in_lane_in_ms = lane_ms
        pl.lap_data[1].pit_stop_timer_in_ms = stop_ms
        pkts.append(bytes(pl))

    # 5. Packet 3: Safety Car & Penalty for Verstappen
    pe_sc = PacketEventData()
    pe_sc.header.packet_format = 2026
    pe_sc.header.packet_id = 3
    pe_sc.header.session_uid = session_uid
    pe_sc.header.session_time = 210.0
    for i, ch in enumerate(b"SCAR"):
        pe_sc.event_string_code[i] = ch
    pe_sc.event_details.safety_car.safety_car_type = 1
    pe_sc.event_details.safety_car.event_type = 0
    pkts.append(bytes(pe_sc))

    pe_pen = PacketEventData()
    pe_pen.header.packet_format = 2026
    pe_pen.header.packet_id = 3
    pe_pen.header.session_uid = session_uid
    pe_pen.header.session_time = 220.0
    for i, ch in enumerate(b"PENA"):
        pe_pen.event_string_code[i] = ch
    pe_pen.event_details.penalty.penalty_type = 4       # time_penalty
    pe_pen.event_details.penalty.infringement_type = 7  # corner_cutting_gained_time
    pe_pen.event_details.penalty.vehicle_idx = 1
    pe_pen.event_details.penalty.other_vehicle_idx = 255
    pe_pen.event_details.penalty.time = 5
    pe_pen.event_details.penalty.lap_num = 3
    pe_pen.event_details.penalty.places_gained = 255
    pkts.append(bytes(pe_pen))

    # 6. Packet 11: Session History for BOTH Player (0) and Verstappen (1)
    for c_idx, lap_times, stint_spec in [
        (0, [(91200, 30100, 39100, 22000, 0x0F), (90500, 29900, 38800, 21800, 0x0F)], [(255, 17, 17)]),
        (1, [(91500, 30200, 39200, 22100, 0x0F), (98000, 30300, 39500, 28200, 0x0E), (89900, 29700, 38500, 21700, 0x0F)], [(1, 16, 16), (255, 18, 18)]),
    ]:
        psh = PacketSessionHistoryData()
        psh.header.packet_format = 2026
        psh.header.packet_id = 11
        psh.header.session_uid = session_uid
        psh.header.session_time = 300.0
        psh.car_idx = c_idx
        psh.num_laps = len(lap_times)
        psh.num_tyre_stints = len(stint_spec)
        for i, (lt, s1, s2, s3, flg) in enumerate(lap_times):
            psh.lap_history_data[i].lap_time_in_ms = lt
            psh.lap_history_data[i].sector1_time_ms_part = s1
            psh.lap_history_data[i].sector2_time_ms_part = s2
            psh.lap_history_data[i].sector3_time_ms_part = s3
            psh.lap_history_data[i].lap_valid_bit_flags = flg
        for i, (end_l, act_c, vis_c) in enumerate(stint_spec):
            psh.tyre_stints_history_data[i].end_lap = end_l
            psh.tyre_stints_history_data[i].tyre_actual_compound = act_c
            psh.tyre_stints_history_data[i].tyre_visual_compound = vis_c
        pkts.append(bytes(psh))

    # 7. Packet 15: Lap Positions (24-car stride in 2026)
    plp = F126PacketLapPositionsData()
    plp.header.packet_format = 2026
    plp.header.packet_id = 15
    plp.header.session_uid = session_uid
    plp.header.session_time = 305.0
    plp.num_laps = 3
    plp.lap_start = 0
    # Lap 1: Car0=P2, Car1=P1; Lap 2: Car0=P1, Car1=P2; Lap 3: Car0=P1, Car1=P2
    plp.position_for_vehicle_idx[0 * 24 + 0] = 2
    plp.position_for_vehicle_idx[0 * 24 + 1] = 1
    plp.position_for_vehicle_idx[1 * 24 + 0] = 1
    plp.position_for_vehicle_idx[1 * 24 + 1] = 2
    plp.position_for_vehicle_idx[2 * 24 + 0] = 1
    plp.position_for_vehicle_idx[2 * 24 + 1] = 2
    pkts.append(bytes(plp))

    # 8. Packet 8: Final Classification
    pfc = F126PacketFinalClassificationData()
    pfc.header.packet_format = 2026
    pfc.header.packet_id = 8
    pfc.header.session_uid = session_uid
    pfc.header.session_time = 450.0
    pfc.num_cars = 2
    pfc.classification_data[0].position = 1
    pfc.classification_data[0].grid_position = 2
    pfc.classification_data[0].num_laps = 5
    pfc.classification_data[0].points = 25
    pfc.classification_data[0].num_pit_stops = 1
    pfc.classification_data[0].result_status = 3  # finished
    pfc.classification_data[0].best_lap_time_in_ms = 90500
    pfc.classification_data[0].total_race_time = 455.2

    pfc.classification_data[1].position = 2
    pfc.classification_data[1].grid_position = 1
    pfc.classification_data[1].num_laps = 5
    pfc.classification_data[1].points = 18
    pfc.classification_data[1].num_pit_stops = 1
    pfc.classification_data[1].result_status = 3
    pfc.classification_data[1].best_lap_time_in_ms = 89900  # overall fastest!
    pfc.classification_data[1].total_race_time = 457.8
    pfc.classification_data[1].penalties_time = 5
    pfc.classification_data[1].num_penalties = 1
    pkts.append(bytes(pfc))

    return pkts


class TestV3SchemaAndPipeline(unittest.TestCase):
    def test_alembic_migration_constraints_and_indexes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test_v3.db")
            db_url = f"sqlite:///{db_path}"
            bootstrap_db(db_url=db_url)

            # Verify lean indexes on telemetry_frames and views exist
            conn = sqlite3.connect(db_path)
            tf_indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='telemetry_frames'"
                ).fetchall()
            }
            self.assertEqual(tf_indexes, {"sqlite_autoindex_telemetry_frames_1", "ix_tf_lap_distance"})

            views = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
            }
            self.assertEqual(views, {"v_player_laps", "v_race_stints", "v_season_standings"})
            conn.close()

            # Verify PRAGMA foreign_keys = ON and CHECK constraints are enforced
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)
            db = SM()
            try:
                fk_val = db.execute(text("PRAGMA foreign_keys")).scalar()
                self.assertEqual(fk_val, 1)

                # Orphan TelemetryFrame must fail FK check
                db.add(TelemetryFrame(lap_id=999999, sample_index=0, speed_kph=100.0))
                with self.assertRaises(IntegrityError):
                    db.commit()
                db.rollback()

                # Invalid throttle > 1.0 must fail CHECK constraint
                s = Session(session_uid="ck_test")
                db.add(s)
                db.flush()
                sp = SessionParticipant(session_id=s.id, car_index=0, is_player=True)
                db.add(sp)
                db.flush()
                lap = Lap(session_participant_id=sp.id, lap_num=1)
                db.add(lap)
                db.flush()
                db.add(TelemetryFrame(lap_id=lap.id, sample_index=0, speed_kph=100.0, throttle=1.5))
                with self.assertRaises(IntegrityError):
                    db.commit()
                db.rollback()
            finally:
                db.close()
                eng.dispose()

    def test_full_grid_flashback_raw_capture_reingest_and_views(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cap_dir = os.path.join(tmpdir, "captures")
            db1_url = f"sqlite:///{os.path.join(tmpdir, 'live.db')}"
            db2_url = f"sqlite:///{os.path.join(tmpdir, 'reingested.db')}"
            bootstrap_db(db_url=db1_url)

            eng1 = create_db_engine(db1_url)
            SM1 = sessionmaker(autocommit=False, autoflush=False, bind=eng1)
            lst = DirectTelemetryListener(raw_capture_enabled=True, captures_dir=cap_dir)
            lst._get_db = lambda: SM1()

            pkts = _build_full_race_packets()
            for idx, raw in enumerate(pkts):
                lst.process_raw_packet(raw, now=1700000000.0 + idx * 0.05, record_raw=True)
            lst._flush_pending_batches(force=True)
            cap_path = lst._current_raw_capture_path
            lst.raw_writer.close()
            self.assertIsNotNone(cap_path)
            self.assertTrue(os.path.exists(cap_path))

            # Replay raw capture into brand-new DB #2!
            reingest_summary = reingest_capture_file(cap_path, db_url=db2_url)
            self.assertEqual(reingest_summary["parse_errors"], 0)
            self.assertEqual(reingest_summary["packets_read"], len(pkts))

            eng2 = create_db_engine(db2_url)
            SM2 = sessionmaker(autocommit=False, autoflush=False, bind=eng2)

            for label, SM in (("live_db", SM1), ("reingested_db", SM2)):
                db = SM()
                try:
                    # 1. Auto-grouped Season -> Event -> Session
                    self.assertEqual(db.query(Season).count(), 1, label)
                    self.assertEqual(db.query(Event).count(), 1, label)
                    sess = db.query(Session).first()
                    self.assertEqual(sess.packet_format, 2026, label)
                    self.assertEqual(sess.ai_difficulty, 95, label)
                    self.assertEqual(sess.capture_status, "completed", label)
                    self.assertIsNotNone(sess.event_id, label)
                    self.assertEqual(sess.raw_capture_path, os.path.basename(cap_path), label)
                    self.assertNotIn(os.sep, sess.raw_capture_path or "", label)

                    # 2. Anonymous online players did NOT merge into Driver table
                    self.assertEqual(db.query(SessionParticipant).count(), 4, label)
                    self.assertEqual(db.query(Driver).count(), 2, label)  # Only Alex + Max Verstappen!

                    # 3. Flashback truncated crashed frames 102..104 -> remaining frames are [100, 101, 102, 103] with re-driven speeds!
                    player_sp = db.query(SessionParticipant).filter_by(is_player=True).first()
                    lap1 = db.query(Lap).filter_by(session_participant_id=player_sp.id, lap_num=1).first()
                    self.assertEqual(lap1.flashback_count, 1, label)
                    frames = (
                        db.query(TelemetryFrame)
                        .filter_by(lap_id=lap1.id)
                        .order_by(TelemetryFrame.sample_index.asc())
                        .all()
                    )
                    self.assertEqual([f.frame_id for f in frames], [100, 101, 102, 103], label)
                    self.assertEqual([f.speed_kph for f in frames], [220.0, 240.0, 275.0, 295.0], label)
                    self.assertEqual(lap1.frame_count, 4, label)

                    # 4. Full-grid laps, stints, pit stops, penalties, positions, events, results
                    ver_sp = db.query(SessionParticipant).filter_by(car_index=1).first()
                    ver_laps = db.query(Lap).filter_by(session_participant_id=ver_sp.id).order_by(Lap.lap_num).all()
                    self.assertEqual(len(ver_laps), 3, label)
                    self.assertFalse(ver_laps[1].is_valid, label)  # 0x0E => lap invalid, sectors valid
                    self.assertTrue(ver_laps[1].sector_1_valid, label)
                    self.assertEqual(ver_laps[0].start_position, 1, label)
                    self.assertEqual(ver_laps[1].start_position, 2, label)

                    self.assertEqual(db.query(TyreStint).filter_by(session_participant_id=ver_sp.id).count(), 2, label)
                    self.assertEqual(db.query(PitStop).filter_by(session_participant_id=ver_sp.id).count(), 1, label)
                    self.assertEqual(db.query(Penalty).filter_by(session_participant_id=ver_sp.id).count(), 1, label)
                    self.assertGreaterEqual(db.query(RaceEvent).count(), 3, label)  # FLBK + SCAR + PENA

                    ver_res = db.query(SessionResult).filter_by(session_participant_id=ver_sp.id).first()
                    self.assertTrue(ver_res.is_fastest_lap, label)
                    self.assertEqual(ver_res.result_status, "finished", label)

                    # 5. Analytical views work cleanly
                    pl_rows = db.execute(text("SELECT * FROM v_player_laps")).fetchall()
                    stint_rows = db.execute(text("SELECT * FROM v_race_stints")).fetchall()
                    standings_rows = db.execute(text("SELECT * FROM v_season_standings ORDER BY total_points DESC")).mappings().all()
                    self.assertGreaterEqual(len(pl_rows), 2, label)
                    self.assertEqual(len(stint_rows), 3, label)
                    self.assertEqual(standings_rows[0]["driver_name"], "Alex", label)
                    self.assertEqual(standings_rows[0]["total_points"], 25.0, label)
                    self.assertEqual(standings_rows[1]["driver_name"], "Max Verstappen", label)
                    self.assertEqual(standings_rows[1]["total_points"], 18.0, label)
                finally:
                    db.close()

            eng1.dispose()
            eng2.dispose()

    def test_standalone_time_trial_and_api_curation_and_exports(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'api_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            lst = DirectTelemetryListener(raw_capture_enabled=False)
            lst._get_db = lambda: SM()

            # Ingest both a Career Race (auto-grouped) and a standalone Time Trial (event_id=None)
            for raw in _build_full_race_packets():
                lst.process_raw_packet(raw, record_raw=False)

            tt = F126PacketSessionData()
            tt.header.packet_format = 2026
            tt.header.packet_id = 1
            tt.header.session_uid = 777666555
            tt.session_type = 18  # Time Trial
            tt.game_mode = 5      # Time Trial
            tt.track_id = 10      # Spa
            tt.weekend_link_identifier = 0
            lst.process_raw_packet(bytes(tt), record_raw=False)
            lst._flush_pending_batches(force=True)

            def override_get_db():
                db = SM()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[get_db] = override_get_db
            try:
                client = _ASGIClient(app)

                # Reset endpoint must be blocked without F1_ALLOW_DB_RESET=1
                self.assertEqual(client.post("/api/database/reset").status_code, 403)

                # Sessions list contains both Race (linked) and Time Trial (standalone event_id=None)
                sessions = client.get("/api/sessions").json()
                self.assertEqual(len(sessions), 2)
                tt_sess = next(s for s in sessions if s["session_type"] == "Time Trial")
                race_sess = next(s for s in sessions if s["session_type"] == "Race")
                self.assertIsNone(tt_sess["event_id"])
                self.assertIsNotNone(race_sess["event_id"])
                self.assertIsNotNone(race_sess["season_id"])

                # User curation: rename, note, archive Time Trial -> hidden from default /api/sessions
                patch_res = client.patch(
                    f"/api/sessions/{tt_sess['id']}",
                    json={"custom_name": "Spa Hotlap Test", "notes": "Rear wing felt loose", "is_archived": True},
                )
                self.assertEqual(patch_res.status_code, 200)
                self.assertEqual(len(client.get("/api/sessions").json()), 1)
                self.assertEqual(len(client.get("/api/sessions?include_archived=true").json()), 2)

                # Strategy, Events, Results, Seasons endpoints
                stints_resp = client.get(f"/api/sessions/{race_sess['id']}/stints").json()
                self.assertEqual(len(stints_resp["stints"]), 3)
                self.assertEqual(len(stints_resp["pit_stops"]), 1)

                events_resp = client.get(f"/api/sessions/{race_sess['id']}/events").json()
                self.assertGreaterEqual(len(events_resp["race_events"]), 3)
                self.assertTrue(any(p["driver_name"] for p in events_resp["penalties"]))

                pos_resp = client.get(f"/api/sessions/{race_sess['id']}/positions").json()
                self.assertGreaterEqual(len(pos_resp["drivers"]), 2)
                self.assertTrue(any(d["is_player"] for d in pos_resp["drivers"]))

                res_resp = client.get(f"/api/sessions/{race_sess['id']}/results").json()
                self.assertGreaterEqual(len(res_resp), 2)
                self.assertIn("positions_gained", res_resp[0])
                self.assertEqual(len(events_resp["penalties"]), 1)

                results_resp = client.get(f"/api/sessions/{race_sess['id']}/results").json()
                self.assertEqual(len(results_resp), 2)

                seasons_resp = client.get("/api/seasons").json()
                self.assertEqual(len(seasons_resp), 1)
                self.assertEqual(seasons_resp[0]["standings"][0]["driver_name"], "Alex")

                # Laps & Telemetry & CSV Export
                laps_resp = client.get(f"/api/sessions/{race_sess['id']}/laps").json()
                player_lap1 = next(l for l in laps_resp if l["is_player"] and l["lap_num"] == 1)
                self.assertEqual(player_lap1["flashback_count"], 1)

                lap_patch = client.patch(
                    f"/api/laps/{player_lap1['id']}",
                    json={"is_bookmarked": True, "notes": "Great sector 2"},
                )
                self.assertEqual(lap_patch.status_code, 200)
                self.assertTrue(lap_patch.json()["is_bookmarked"])

                csv_lap = client.get(f"/api/laps/{player_lap1['id']}/export?format=csv")
                self.assertEqual(csv_lap.status_code, 200)
                self.assertIn("engine_rpm", csv_lap.text)
                self.assertIn("g_force_lat", csv_lap.text)

                csv_sess = client.get(f"/api/sessions/{race_sess['id']}/export?format=csv")
                self.assertEqual(csv_sess.status_code, 200)
                self.assertIn("Max Verstappen", csv_sess.text)

                # Replay controller starts cleanly on v3 schema with real engine_rpm
                rep = client.post(f"/api/live/replay/start?lap_id={player_lap1['id']}&speed=1.0")
                self.assertEqual(rep.status_code, 200)
                self.assertTrue(rep.json()["active"])
                self.assertEqual(rep.json()["frame_count"], 4)
                client.post("/api/live/replay/stop")
            finally:
                app.dependency_overrides.clear()
                eng.dispose()

    def test_flashback_truncates_already_flushed_sqlite_frames(self):
        eng = create_db_engine("sqlite:///:memory:")
        init_in_memory_db(eng)
        SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)
        lst = DirectTelemetryListener(raw_capture_enabled=False)
        lst._get_db = lambda: SM()

        ps = F126PacketSessionData()
        ps.header.packet_format = 2026
        ps.header.packet_id = 1
        ps.header.session_uid = 424242
        ps.track_id = 7
        ps.session_type = 18
        lst.process_raw_packet(bytes(ps), record_raw=False)

        for fid, stime, spd in [(10, 1.0, 200), (11, 2.1, 220), (12, 3.2, 240), (13, 4.3, 90)]:
            pl = F126PacketLapData()
            pl.header.packet_format = 2026
            pl.header.packet_id = 2
            pl.header.session_uid = 424242
            pl.header.session_time = stime
            pl.header.frame_identifier = fid
            pl.header.overall_frame_identifier = fid
            pl.lap_data[0].current_lap_num = 1
            pl.lap_data[0].lap_distance = fid * 20.0
            lst.process_raw_packet(bytes(pl), record_raw=False)

            pt = F126PacketCarTelemetryData()
            pt.header.packet_format = 2026
            pt.header.packet_id = 6
            pt.header.session_uid = 424242
            pt.header.session_time = stime
            pt.header.frame_identifier = fid
            pt.header.overall_frame_identifier = fid
            pt.car_telemetry_data[0].speed = spd
            lst.process_raw_packet(bytes(pt), record_raw=False)

        # Force flush into SQLite BEFORE flashback happens
        lst._flush_pending_batches(force=True)
        db = SM()
        self.assertEqual(db.query(TelemetryFrame).count(), 4)
        self.assertEqual(db.query(CarStateSample).count(), 4)
        db.close()

        # Implicit flashback (even if FLBK event packet dropped!) -> frame_id jumps back to 11
        pt_rew = F126PacketCarTelemetryData()
        pt_rew.header.packet_format = 2026
        pt_rew.header.packet_id = 6
        pt_rew.header.session_uid = 424242
        pt_rew.header.session_time = 2.1
        pt_rew.header.frame_identifier = 11
        pt_rew.header.overall_frame_identifier = 14
        pt_rew.car_telemetry_data[0].speed = 265
        lst.process_raw_packet(bytes(pt_rew), record_raw=False)
        lst._flush_pending_batches(force=True)

        db = SM()
        frames = db.query(TelemetryFrame).order_by(TelemetryFrame.sample_index.asc()).all()
        states = db.query(CarStateSample).order_by(CarStateSample.sample_index.asc()).all()
        lap = db.query(Lap).first()
        self.assertEqual([f.frame_id for f in frames], [10, 11])
        self.assertEqual([f.speed_kph for f in frames], [200.0, 265.0])
        self.assertEqual(len(states), 2)
        self.assertEqual(lap.frame_count, 2)
        self.assertEqual(lap.flashback_count, 1)
        db.close()
        eng.dispose()

    def test_no_phantom_session_when_lap_packet_arrives_before_session_packet(self):
        eng = create_db_engine("sqlite:///:memory:")
        init_in_memory_db(eng)
        SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)
        lst = DirectTelemetryListener(raw_capture_enabled=False)
        lst._get_db = lambda: SM()

        uid = 987654321012345
        # Packet 2 & Packet 6 arrive BEFORE Packet 1 (common right at server startup)
        pl = F126PacketLapData()
        pl.header.packet_format = 2026
        pl.header.packet_id = 2
        pl.header.session_uid = uid
        pl.header.session_time = 5.0
        pl.header.frame_identifier = 10
        pl.header.overall_frame_identifier = 10
        pl.lap_data[0].current_lap_num = 1
        pl.lap_data[0].current_lap_time_in_ms = 500
        pl.lap_data[0].driver_status = 3  # out lap
        lst.process_raw_packet(bytes(pl), record_raw=False)

        pt = F126PacketCarTelemetryData()
        pt.header.packet_format = 2026
        pt.header.packet_id = 6
        pt.header.session_uid = uid
        pt.header.session_time = 5.0
        pt.header.frame_identifier = 10
        pt.header.overall_frame_identifier = 10
        pt.car_telemetry_data[0].speed = 120
        lst.process_raw_packet(bytes(pt), record_raw=False)

        # Now Packet 1 arrives 50ms later for the SAME session_uid
        ps = F126PacketSessionData()
        ps.header.packet_format = 2026
        ps.header.packet_id = 1
        ps.header.session_uid = uid
        ps.header.session_time = 5.05
        ps.track_id = 0
        ps.session_type = 1
        ps.ai_difficulty = 100
        lst.process_raw_packet(bytes(ps), record_raw=False)
        lst._flush_pending_batches(force=True)

        db = SM()
        sessions = db.query(Session).all()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].session_uid, str(uid))
        self.assertEqual(sessions[0].session_type, "Practice 1")
        self.assertEqual(sessions[0].ai_difficulty, 100)
        self.assertEqual(db.query(TelemetryFrame).count(), 1)
        db.close()
        eng.dispose()

    def test_idle_garage_and_paused_frames_not_persisted(self):
        eng = create_db_engine("sqlite:///:memory:")
        init_in_memory_db(eng)
        SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)
        lst = DirectTelemetryListener(raw_capture_enabled=False)
        lst._get_db = lambda: SM()

        uid = 1122334455
        ps = F126PacketSessionData()
        ps.header.packet_format = 2026
        ps.header.packet_id = 1
        ps.header.session_uid = uid
        ps.track_id = 0
        ps.session_type = 1
        ps.game_paused = 0
        lst.process_raw_packet(bytes(ps), record_raw=False)

        # Sitting stationary in garage (driver_status=0, speed=0, lap_time_ms=0)
        for fid in (1, 2, 3):
            pl = F126PacketLapData()
            pl.header.packet_format = 2026
            pl.header.packet_id = 2
            pl.header.session_uid = uid
            pl.header.session_time = float(fid)
            pl.header.frame_identifier = fid
            pl.header.overall_frame_identifier = fid
            pl.lap_data[0].current_lap_num = 1
            pl.lap_data[0].current_lap_time_in_ms = 0
            pl.lap_data[0].driver_status = 0
            lst.process_raw_packet(bytes(pl), record_raw=False)

            pt = F126PacketCarTelemetryData()
            pt.header.packet_format = 2026
            pt.header.packet_id = 6
            pt.header.session_uid = uid
            pt.header.session_time = float(fid)
            pt.header.frame_identifier = fid
            pt.header.overall_frame_identifier = fid
            pt.car_telemetry_data[0].speed = 0
            pt.car_telemetry_data[0].engine_rpm = 3920
            lst.process_raw_packet(bytes(pt), record_raw=False)

        lst._flush_pending_batches(force=True)
        db = SM()
        self.assertEqual(db.query(Lap).count(), 0)
        self.assertEqual(db.query(TelemetryFrame).count(), 0)
        self.assertEqual(db.query(CarStateSample).count(), 0)
        # Live HUD still reflects idle RPM
        self.assertEqual(lst.live_state["car"]["engine_rpm"], 3920)
        db.close()

        # Now leave garage (driver_status=3 out lap, speed=80) -> frames SHOULD persist!
        pl_out = F126PacketLapData()
        pl_out.header.packet_format = 2026
        pl_out.header.packet_id = 2
        pl_out.header.session_uid = uid
        pl_out.header.session_time = 10.0
        pl_out.header.frame_identifier = 10
        pl_out.header.overall_frame_identifier = 10
        pl_out.lap_data[0].current_lap_num = 1
        pl_out.lap_data[0].current_lap_time_in_ms = 100
        pl_out.lap_data[0].driver_status = 3
        lst.process_raw_packet(bytes(pl_out), record_raw=False)

        pt_out = F126PacketCarTelemetryData()
        pt_out.header.packet_format = 2026
        pt_out.header.packet_id = 6
        pt_out.header.session_uid = uid
        pt_out.header.session_time = 10.0
        pt_out.header.frame_identifier = 10
        pt_out.header.overall_frame_identifier = 10
        pt_out.car_telemetry_data[0].speed = 80
        lst.process_raw_packet(bytes(pt_out), record_raw=False)

        # Pause game -> subsequent frame should NOT persist
        ps.game_paused = 1
        lst.process_raw_packet(bytes(ps), record_raw=False)
        pt_paused = F126PacketCarTelemetryData()
        pt_paused.header.packet_format = 2026
        pt_paused.header.packet_id = 6
        pt_paused.header.session_uid = uid
        pt_paused.header.session_time = 11.0
        pt_paused.header.frame_identifier = 11
        pt_paused.header.overall_frame_identifier = 11
        pt_paused.car_telemetry_data[0].speed = 80
        lst.process_raw_packet(bytes(pt_paused), record_raw=False)
        lst._flush_pending_batches(force=True)

        db = SM()
        self.assertEqual(db.query(Lap).count(), 1)
        self.assertEqual(db.query(TelemetryFrame).count(), 1)
        self.assertEqual(db.query(CarStateSample).count(), 1)
        db.close()
        eng.dispose()

    def test_live_pitwall_personal_tyre_stints(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'pitwall_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            def override_get_db():
                db = SM()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[get_db] = override_get_db
            try:
                client = _ASGIClient(app)

                # Empty DB returns clean empty payload
                empty_res = client.get("/api/live/pitwall")
                self.assertEqual(empty_res.status_code, 200)
                self.assertIsNone(empty_res.json()["session_id"])
                self.assertEqual(empty_res.json()["stints"], [])

                # Seed a player session with 3 laps on Softs + CarStateSamples
                db = SM()
                try:
                    track = Track(slug="melbourne", name="Melbourne", country="Australia")
                    driver = Driver(display_name="Alex Albon", normalized_name="alex albon")
                    team = Team(name="Williams")
                    db.add_all([track, driver, team])
                    db.flush()

                    sess = Session(
                        session_uid="pitwall_test_01",
                        track_id=track.id,
                        session_type="Race",
                        total_laps=58,
                    )
                    db.add(sess)
                    db.flush()

                    sp = SessionParticipant(
                        session_id=sess.id,
                        driver_id=driver.id,
                        team_id=team.id,
                        car_index=0,
                        is_player=True,
                        is_ai=False,
                    )
                    db.add(sp)
                    db.flush()

                    stint1 = TyreStint(
                        session_participant_id=sp.id,
                        stint_number=1,
                        compound="C5",
                        visual_compound="Soft",
                        start_lap=1,
                        end_lap=3,
                        starting_wear_pct=0.0,
                        ending_wear_pct=8.8,
                        is_new_tyre=True,
                    )
                    db.add(stint1)

                    lap_specs = [
                        (1, 83200, 4.8, 3.8, 4.0, 3.4),
                        (2, 81100, 6.8, 5.4, 5.6, 4.9),
                        (3, 80900, 8.8, 7.0, 7.2, 6.4),
                    ]
                    for lap_num, ms, fl, fr, rl, rr in lap_specs:
                        lap = Lap(
                            session_participant_id=sp.id,
                            lap_num=lap_num,
                            lap_status="completed",
                            lap_time_ms=ms,
                            is_valid=True,
                            tyre_compound="Soft",
                            tyre_actual_compound="C5",
                            max_tyre_wear_pct=fl,
                        )
                        db.add(lap)
                        db.flush()
                        db.add(
                            CarStateSample(
                                lap_id=lap.id,
                                sample_index=1,
                                frame_id=lap_num * 100,
                                session_time_ms=lap_num * 80000,
                                lap_time_ms=ms,
                                distance_m=5200.0,
                                tyre_wear_fl_pct=fl,
                                tyre_wear_fr_pct=fr,
                                tyre_wear_rl_pct=rl,
                                tyre_wear_rr_pct=rr,
                                fuel_remaining_kg=100.0 - lap_num * 1.8,
                            )
                        )
                    db.commit()
                    sess_id = sess.id
                finally:
                    db.close()

                res = client.get(f"/api/live/pitwall?session_id={sess_id}")
                self.assertEqual(res.status_code, 200)
                body = res.json()
                self.assertEqual(body["session_id"], sess_id)
                self.assertEqual(body["driver_name"], "Alex Albon")
                self.assertEqual(len(body["stints"]), 1)

                st = body["stints"][0]
                self.assertEqual(st["visual_compound"], "Soft")
                self.assertEqual(st["actual_compound"], "C5")
                self.assertEqual(st["laps_count"], 3)
                self.assertEqual(st["ending_wear_pct"], 8.8)
                # Lap-to-lap deltas: (6.8-4.8)=2.0, (8.8-6.8)=2.0 -> 2.0 %/lap
                self.assertEqual(st["avg_wear_per_lap_pct"], 2.0)
                self.assertEqual(st["limiting_corner"], "FL")
                self.assertEqual(st["best_lap_ms"], 80900)
                self.assertEqual(len(st["laps"]), 3)
                self.assertEqual(st["laps"][2]["wear_delta_pct"], 2.0)
            finally:
                app.dependency_overrides.clear()
                eng.dispose()

    def test_session_power_fuel_and_ers_carryover_sanitization(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'power_fuel_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            def override_get_db():
                db = SM()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[get_db] = override_get_db
            try:
                client = _ASGIClient(app)
                db = SM()
                try:
                    track = Track(slug="melbourne", name="Melbourne", country="Australia")
                    driver = Driver(display_name="Alex Albon", normalized_name="alex albon")
                    team = Team(name="Williams")
                    db.add_all([track, driver, team])
                    db.flush()

                    sess = Session(
                        session_uid="power_fuel_test_01",
                        track_id=track.id,
                        session_type="Practice 1",
                    )
                    db.add(sess)
                    db.flush()

                    sp = SessionParticipant(
                        session_id=sess.id,
                        driver_id=driver.id,
                        team_id=team.id,
                        car_index=0,
                        is_player=True,
                        is_ai=False,
                    )
                    db.add(sp)
                    db.flush()

                    lap = Lap(
                        session_participant_id=sp.id,
                        lap_num=2,
                        lap_status="completed",
                        lap_time_ms=81255,
                        is_valid=True,
                    )
                    db.add(lap)
                    db.flush()

                    # Sample 0 carries over 6362 kJ / 4447 kJ from Lap 1 right at 2.5m before resetting at 91.7m
                    raw_samples = [
                        (0, 2.5, 35.8, 6362.9, 4447.6, 0, 7.36, 5.59, 1),
                        (1, 91.7, 31.8, 151.4, 0.0, 1, 7.34, 5.57, 1),
                        (2, 2500.0, 58.0, 2100.0, 2400.0, 2, 6.70, 5.10, 1),
                        (3, 5192.1, 47.7, 4376.9, 4862.6, 3, 6.06, 4.59, 1),
                    ]
                    for idx, dist, soc, dep, harv, mode, fuel, flabs, mix in raw_samples:
                        db.add(
                            CarStateSample(
                                lap_id=lap.id,
                                sample_index=idx,
                                frame_id=idx + 1,
                                session_time_ms=(idx + 1) * 1000,
                                lap_time_ms=(idx + 1) * 1000,
                                distance_m=dist,
                                ers_store_pct=soc,
                                ers_deployed_kj=dep,
                                ers_harvested_mguk_kj=harv,
                                ers_deploy_mode=mode,
                                fuel_remaining_kg=fuel,
                                fuel_remaining_laps=flabs,
                                fuel_mix=mix,
                            )
                        )
                    db.commit()
                    sess_id, lap_id = sess.id, lap.id
                finally:
                    db.close()

                # 1. Per-lap /car-state should sanitize the sample 0 carryover spike to 0.0
                cs_res = client.get(f"/api/laps/{lap_id}/car-state")
                self.assertEqual(cs_res.status_code, 200)
                cs_rows = cs_res.json()
                self.assertEqual(cs_rows[0]["ers_deployed_kj"], 0.0)
                self.assertEqual(cs_rows[0]["ers_harvested_mguk_kj"], 0.0)
                self.assertEqual(cs_rows[-1]["ers_deployed_kj"], 4376.9)
                self.assertEqual(cs_rows[-1]["ers_deploy_mode_label"], "Overtake")
                self.assertEqual(cs_rows[-1]["fuel_mix_label"], "Standard")

                # 2. Session /power-fuel summary should compute true lap deployed/harvested/net & fuel burn
                pf_res = client.get(f"/api/sessions/{sess_id}/power-fuel")
                self.assertEqual(pf_res.status_code, 200)
                pf = pf_res.json()
                self.assertEqual(pf["summary"]["avg_fuel_burn_kg_per_lap"], 1.3)
                self.assertEqual(pf["summary"]["avg_ers_deployed_kj"], 4376.9)
                self.assertEqual(pf["summary"]["avg_ers_harvested_kj"], 4862.6)
                self.assertEqual(pf["summary"]["avg_ers_net_kj"], 485.7)
                lap_summary = pf["laps"][0]
                self.assertEqual(lap_summary["ers_delta_pct"], 11.9)
                self.assertEqual(lap_summary["fuel_used_kg"], 1.3)
                self.assertEqual(lap_summary["deploy_mode_pct"]["Overtake"], 25.0)
            finally:
                app.dependency_overrides.clear()
                eng.dispose()

    def test_session_lifecycle_finalization_replay_laps_and_delete_cascade(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'lifecycle_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            lst = DirectTelemetryListener(raw_capture_enabled=False)
            lst._get_db = lambda: SM()

            def override_get_db():
                db = SM()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[get_db] = override_get_db
            try:
                client = _ASGIClient(app)
                db = SM()
                try:
                    track = Track(slug="monza", name="Monza", country="Italy")
                    driver = Driver(display_name="Test Driver", normalized_name="test driver")
                    team = Team(name="Ferrari")
                    db.add_all([track, driver, team])
                    db.flush()

                    sess = Session(
                        session_uid="stale_active_01",
                        track_id=track.id,
                        session_type="Practice 1",
                        capture_status="active",
                    )
                    db.add(sess)
                    db.flush()
                    sp = SessionParticipant(
                        session_id=sess.id,
                        driver_id=driver.id,
                        team_id=team.id,
                        car_index=0,
                        is_player=True,
                        is_ai=False,
                    )
                    db.add(sp)
                    db.flush()
                    lap = Lap(
                        session_participant_id=sp.id,
                        lap_num=1,
                        lap_status="completed",
                        lap_time_ms=80500,
                        is_valid=True,
                        frame_count=2,
                    )
                    db.add(lap)
                    db.flush()
                    db.add(
                        TelemetryFrame(
                            lap_id=lap.id,
                            sample_index=0,
                            frame_id=1,
                            distance_m=10.0,
                            speed_kph=250.0,
                            gear=6,
                            throttle=1.0,
                            brake=0.0,
                            steer=0.0,
                        )
                    )
                    db.commit()
                    sess_id, lap_id = sess.id, lap.id
                finally:
                    db.close()

                # Startup stale-session finalization marks stranded active session as ended
                finalized_count = lst.finalize_stale_sessions()
                self.assertEqual(finalized_count, 1)

                sessions_list = client.get("/api/sessions").json()
                self.assertEqual(len(sessions_list), 1)
                self.assertEqual(sessions_list[0]["capture_status"], "ended")
                self.assertFalse(sessions_list[0]["is_live_now"])

                # Replayable laps list returns our lap with frame_count > 0
                rep_laps = client.get("/api/live/replay/laps").json()
                self.assertEqual(len(rep_laps), 1)
                self.assertEqual(rep_laps[0]["lap_id"], lap_id)

                # Deleting the session cascades cleanly to laps & frames
                del_res = client.request("DELETE", f"/api/sessions/{sess_id}")
                self.assertEqual(del_res.status_code, 200)
                self.assertTrue(del_res.json()["deleted"])
                self.assertEqual(client.get("/api/sessions").json(), [])

                db_check = SM()
                try:
                    self.assertEqual(db_check.query(Lap).count(), 0)
                    self.assertEqual(db_check.query(TelemetryFrame).count(), 0)
                finally:
                    db_check.close()
            finally:
                app.dependency_overrides.clear()
                eng.dispose()

    def test_two_lap_distance_interpolated_comparison(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'compare_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            def override_get_db():
                db = SM()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[get_db] = override_get_db
            try:
                client = _ASGIClient(app)
                db = SM()
                try:
                    track = Track(slug="spa", name="Spa", country="Belgium")
                    driver = Driver(display_name="Alex Albon", normalized_name="alex albon")
                    team = Team(name="Williams")
                    db.add_all([track, driver, team])
                    db.flush()

                    sess = Session(session_uid="cmp_test_01", track_id=track.id, session_type="Race")
                    db.add(sess)
                    db.flush()
                    sp = SessionParticipant(
                        session_id=sess.id, driver_id=driver.id, team_id=team.id,
                        car_index=0, is_player=True, is_ai=False,
                    )
                    db.add(sp)
                    db.flush()

                    lap_a = Lap(
                        session_participant_id=sp.id, lap_num=1, lap_status="completed",
                        lap_time_ms=100000, sector_1_ms=30000, sector_2_ms=40000, sector_3_ms=30000,
                        is_valid=True, tyre_compound="Soft", frame_count=11,
                    )
                    lap_b = Lap(
                        session_participant_id=sp.id, lap_num=2, lap_status="completed",
                        lap_time_ms=99000, sector_1_ms=29500, sector_2_ms=39800, sector_3_ms=29700,
                        is_valid=True, tyre_compound="Soft", frame_count=11,
                    )
                    db.add_all([lap_a, lap_b])
                    db.flush()

                    # Lap A: 0..1000m in 10,000ms (10ms/m), 250 kph; Lap B: 0..1000m in 9,500ms (9.5ms/m), 265 kph
                    for idx in range(11):
                        d = float(idx * 100)
                        db.add(TelemetryFrame(
                            lap_id=lap_a.id, sample_index=idx, frame_id=idx + 1,
                            distance_m=d, lap_time_ms=int(d * 10),
                            speed_kph=250.0, gear=7, throttle=1.0, brake=0.0, steer=0.0,
                            world_x_m=d, world_z_m=0.0,
                        ))
                        db.add(TelemetryFrame(
                            lap_id=lap_b.id, sample_index=idx, frame_id=idx + 100,
                            distance_m=d, lap_time_ms=int(d * 9.5),
                            speed_kph=265.0, gear=7, throttle=1.0, brake=0.0, steer=0.0,
                            world_x_m=d, world_z_m=5.0,
                        ))
                        db.add(CarStateSample(
                            lap_id=lap_a.id, sample_index=idx, frame_id=idx + 1,
                            distance_m=d, lap_time_ms=int(d * 10),
                            ers_store_pct=80.0 - idx * 2.0,
                            ers_deployed_kj=idx * 300.0,
                            ers_harvested_mguk_kj=idx * 250.0,
                            ers_deploy_mode=1,
                            fuel_remaining_kg=10.0 - idx * 0.1,
                        ))
                        db.add(CarStateSample(
                            lap_id=lap_b.id, sample_index=idx, frame_id=idx + 100,
                            distance_m=d, lap_time_ms=int(d * 9.5),
                            ers_store_pct=90.0 - idx * 4.0,
                            ers_deployed_kj=idx * 450.0,
                            ers_harvested_mguk_kj=idx * 280.0,
                            ers_deploy_mode=3,
                            fuel_remaining_kg=8.8 - idx * 0.1,
                        ))
                    db.commit()
                    id_a, id_b = lap_a.id, lap_b.id
                finally:
                    db.close()

                res = client.get(f"/api/laps/compare?lap_a={id_a}&lap_b={id_b}&step_m=50&include_car_state=true")
                self.assertEqual(res.status_code, 200)
                body = res.json()
                self.assertEqual(body["lap_a"]["lap_id"], id_a)
                self.assertEqual(body["lap_b"]["lap_id"], id_b)
                self.assertEqual(body["summary"]["final_delta_ms"], -500)
                self.assertEqual(body["summary"]["sector_deltas_ms"]["s1"], -500)
                self.assertEqual(body["summary"]["top_speed_delta"], 15.0)
                self.assertEqual(body["summary"]["ers"]["ers_deployed_a_kj"], 3000.0)
                self.assertEqual(body["summary"]["ers"]["ers_deployed_b_kj"], 4500.0)
                self.assertEqual(body["summary"]["ers"]["ers_deployed_delta_kj"], 1500.0)
                # At 500m, Lap B should be 250ms faster than Lap A with Overtake ERS mode
                mid_pt = next(p for p in body["points"] if abs(p["distance"] - 500.0) < 0.1)
                self.assertEqual(mid_pt["delta_ms"], -250)
                self.assertEqual(mid_pt["speed_a"], 250.0)
                self.assertEqual(mid_pt["speed_b"], 265.0)
                self.assertEqual(mid_pt["ers_mode_a"], "Medium")
                self.assertEqual(mid_pt["ers_mode_b"], "Overtake")
                self.assertEqual(mid_pt["ers_soc_a"], 70.0)
                self.assertEqual(mid_pt["ers_soc_b"], 70.0)
            finally:
                app.dependency_overrides.clear()
                eng.dispose()

    def test_live_snapshot_race_gaps_safety_car_and_pit_window(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'live_race_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            lst = DirectTelemetryListener(raw_capture_enabled=False)
            lst._get_db = lambda: SM()
            try:
                uid = 888777666
                # 1. Packet 1: Session at Miami with VSC, 1 yellow zone, pit window L8-L12, rejoin P6
                ps = F126PacketSessionData()
                ps.header.packet_format = 2026
                ps.header.game_year = 26
                ps.header.packet_version = 1
                ps.header.packet_id = 1
                ps.header.session_uid = uid
                ps.header.session_time = 450.0
                ps.header.player_car_index = 1
                ps.weather = 1
                ps.track_temperature = 38
                ps.air_temperature = 28
                ps.total_laps = 29
                ps.track_length = 5412
                ps.session_type = 15  # Race
                ps.track_id = 30      # Miami
                ps.pit_speed_limit = 80
                ps.safety_car_status = 2  # VSC
                ps.num_marshal_zones = 3
                ps.marshal_zones[1].zone_flag = 3  # Yellow
                ps.num_weather_forecast_samples = 1
                ps.weather_forecast_samples[0].rain_percentage = 15
                ps.pit_stop_window_ideal_lap = 8
                ps.pit_stop_window_latest_lap = 12
                ps.pit_stop_rejoin_position = 4
                ps.num_virtual_safety_car_periods = 1
                lst.process_raw_packet(bytes(ps), record_raw=False)

                # 2. Packet 4: 4 Drivers (Player is car_index 1)
                pp = F126PacketParticipantsData()
                pp.header.packet_format = 2026
                pp.header.packet_id = 4
                pp.header.session_uid = uid
                pp.header.player_car_index = 1
                pp.num_active_cars = 4
                specs = [
                    (0, 1, 9, 1, b"VERSTAPPEN", 1),
                    (1, 0, 255, 3, b"Alex", 23),
                    (2, 1, 2, 2, b"LECLERC", 16),
                    (3, 1, 54, 4, b"NORRIS", 4),
                ]
                for idx, ai, did, tid, nm, rnum in specs:
                    pp.participants[idx].ai_controlled = ai
                    pp.participants[idx].driver_id = did
                    pp.participants[idx].team_id = tid
                    pp.participants[idx].race_number = rnum
                    pp.participants[idx].name = nm
                lst.process_raw_packet(bytes(pp), record_raw=False)

                # 3. Packet 7: Car Status (tyre compounds + ages)
                pst = F126PacketCarStatusData()
                pst.header.packet_format = 2026
                pst.header.packet_id = 7
                pst.header.session_uid = uid
                pst.header.player_car_index = 1
                tyre_specs = [(0, 17, 17, 7), (1, 16, 16, 7), (2, 18, 18, 4), (3, 17, 17, 7)]
                for idx, vc, ac, age in tyre_specs:
                    pst.car_status_data[idx].visual_tyre_compound = vc
                    pst.car_status_data[idx].actual_tyre_compound = ac
                    pst.car_status_data[idx].tyre_age_laps = age
                lst.process_raw_packet(bytes(pst), record_raw=False)

                # 4. Packet 2: Lap Data (P1 Verstappen 0s, P2 Player +1.85s, P3 Leclerc +3.10s, P4 Norris +26.50s)
                pl = F126PacketLapData()
                pl.header.packet_format = 2026
                pl.header.packet_id = 2
                pl.header.session_uid = uid
                pl.header.session_time = 455.0
                pl.header.frame_identifier = 100
                pl.header.player_car_index = 1
                lap_specs = [
                    # (idx, pos, lap, front_ms, leader_ms, last_lap_ms, pit_status, stops, pen_s, serve_pen, sc_delta)
                    (0, 1, 8, 0, 0, 89500, 0, 0, 0, 0, 0.0),
                    (1, 2, 8, 1850, 1850, 89900, 0, 0, 5, 1, 0.42),
                    (2, 3, 8, 1250, 3100, 90100, 0, 0, 0, 0, 0.0),
                    (3, 4, 8, 23400, 26500, 90400, 1, 1, 0, 0, 0.0),
                ]
                for idx, pos, lnum, fms, lms, lastms, pstat, stops, pens, serve, scd in lap_specs:
                    ld = pl.lap_data[idx]
                    ld.car_position = pos
                    ld.current_lap_num = lnum
                    ld.delta_to_car_in_front_ms_part = fms
                    ld.delta_to_race_leader_ms_part = lms
                    ld.last_lap_time_in_ms = lastms
                    ld.current_lap_time_in_ms = 42000
                    ld.lap_distance = 2200.0
                    ld.pit_status = pstat
                    ld.num_pit_stops = stops
                    ld.penalties = pens
                    ld.pit_stop_should_serve_pen = serve
                    ld.safety_car_delta = scd
                    ld.result_status = 2
                    ld.driver_status = 4
                lst.process_raw_packet(bytes(pl), record_raw=False)

                snap = lst.get_live_snapshot()
                race = snap["race"]
                self.assertEqual(race["safety_car_status"], 2)
                self.assertEqual(race["safety_car_type"], "vsc")
                self.assertEqual(race["safety_car_label"], "Virtual Safety Car")
                self.assertAlmostEqual(race["safety_car_delta_s"], 0.42, places=2)
                self.assertEqual(race["yellow_flag_zones"], 1)
                self.assertEqual(race["rain_percentage"], 15.0)
                self.assertEqual(race["default_pit_loss_s"], 21.0)  # Miami
                self.assertEqual(race["pit_window_ideal_lap"], 8)
                self.assertEqual(race["pit_window_latest_lap"], 12)
                self.assertEqual(race["game_pit_rejoin_position"], 4)
                self.assertEqual(race["player_penalties_s"], 5)
                self.assertTrue(race["pit_stop_should_serve_pen"])
                self.assertEqual(race["player_position"], 2)
                self.assertEqual(race["grid_size"], 4)
                self.assertEqual(race["gap_ahead_ms"], 1850)
                self.assertEqual(race["gap_behind_ms"], 1250)
                self.assertEqual(race["gap_leader_ms"], 1850)
                self.assertEqual(race["car_ahead"]["driver_name"], "Max Verstappen")
                self.assertEqual(race["car_ahead"]["compound"], "Medium")
                self.assertEqual(race["car_behind"]["driver_name"], "Charles Leclerc")
                self.assertEqual(race["car_behind"]["compound"], "Hard")
                self.assertEqual(len(race["standings"]), 4)
                self.assertTrue(race["standings"][1]["is_player"])
                self.assertEqual(race["standings"][3]["pit_status"], 1)
            finally:
                eng.dispose()

    def test_track_aggregation_and_trend_analytics(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'track_agg_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            def override_get_db():
                db = SM()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[get_db] = override_get_db
            try:
                client = _ASGIClient(app)
                db = SM()
                try:
                    losail = Track(slug="losail", name="Losail", country="Qatar", length_m=5419.0)
                    spa = Track(slug="spa", name="Spa", country="Belgium", length_m=7004.0)
                    driver = Driver(display_name="Alex", normalized_name="alex")
                    team = Team(name="Williams")
                    db.add_all([losail, spa, driver, team])
                    db.flush()

                    # Session 1: Losail Qualifying (P5, best 85.5s)
                    s_quali = Session(session_uid="los_q1", track_id=losail.id, session_type="Short Qualifying")
                    # Session 2: Losail Race 1 (P4 from P6, Soft stint 5.5%/lap + Medium stint 4.0%/lap)
                    s_race1 = Session(session_uid="los_r1", track_id=losail.id, session_type="Race")
                    # Session 3: Losail Race 2 (P2 from P5, faster pace 86.0s)
                    s_race2 = Session(session_uid="los_r2", track_id=losail.id, session_type="Race")
                    # Session 4: Spa Race (P9 from P12)
                    s_spa = Session(session_uid="spa_r1", track_id=spa.id, session_type="Race")
                    db.add_all([s_quali, s_race1, s_race2, s_spa])
                    db.flush()

                    sp_q = SessionParticipant(session_id=s_quali.id, driver_id=driver.id, team_id=team.id, car_index=0, is_player=True, is_ai=False)
                    sp_r1 = SessionParticipant(session_id=s_race1.id, driver_id=driver.id, team_id=team.id, car_index=0, is_player=True, is_ai=False)
                    sp_r2 = SessionParticipant(session_id=s_race2.id, driver_id=driver.id, team_id=team.id, car_index=0, is_player=True, is_ai=False)
                    sp_spa = SessionParticipant(session_id=s_spa.id, driver_id=driver.id, team_id=team.id, car_index=0, is_player=True, is_ai=False)
                    db.add_all([sp_q, sp_r1, sp_r2, sp_spa])
                    db.flush()

                    db.add_all([
                        SessionResult(session_participant_id=sp_q.id, finish_position=5, best_lap_time_ms=85500, result_status="finished"),
                        SessionResult(session_participant_id=sp_r1.id, grid_position=6, finish_position=4, points_awarded=12.0, num_pit_stops=1, best_lap_time_ms=87000, result_status="finished"),
                        SessionResult(session_participant_id=sp_r2.id, grid_position=5, finish_position=2, points_awarded=18.0, num_pit_stops=1, best_lap_time_ms=86000, result_status="finished"),
                        SessionResult(session_participant_id=sp_spa.id, grid_position=12, finish_position=9, points_awarded=2.0, num_pit_stops=0, best_lap_time_ms=107800, result_status="finished"),
                    ])

                    # Quali lap (best overall at Losail, fastest S1)
                    db.add(Lap(
                        session_participant_id=sp_q.id, lap_num=1, lap_status="completed", is_valid=True,
                        lap_time_ms=85500, sector_1_ms=31500, sector_2_ms=28200, sector_3_ms=25800,
                        tyre_compound="Soft", max_tyre_wear_pct=5.5, tyre_wear_fl_end_pct=5.5,
                        tyre_wear_fr_end_pct=2.8, tyre_wear_rl_end_pct=2.5, tyre_wear_rr_end_pct=1.9,
                        top_speed_kph=328.0,
                    ))

                    # Race 1: 2 Soft laps (+5.5%/lap on FL), 1 pit-in lap, 2 Medium laps (+4.0%/lap on FL)
                    db.add_all([
                        Lap(
                            session_participant_id=sp_r1.id, lap_num=1, lap_status="completed", is_valid=True,
                            lap_time_ms=87500, sector_1_ms=32200, sector_2_ms=29000, sector_3_ms=26300,
                            tyre_compound="Soft", max_tyre_wear_pct=6.0, tyre_wear_fl_end_pct=6.0,
                            tyre_wear_fr_end_pct=3.0, tyre_wear_rl_end_pct=2.5, tyre_wear_rr_end_pct=2.0,
                            fuel_start_kg=18.0, fuel_end_kg=16.6, top_speed_kph=322.0,
                        ),
                        Lap(
                            session_participant_id=sp_r1.id, lap_num=2, lap_status="completed", is_valid=True,
                            lap_time_ms=87000, sector_1_ms=32000, sector_2_ms=28800, sector_3_ms=26200,
                            tyre_compound="Soft", max_tyre_wear_pct=11.5, tyre_wear_fl_end_pct=11.5,
                            tyre_wear_fr_end_pct=5.6, tyre_wear_rl_end_pct=4.8, tyre_wear_rr_end_pct=3.8,
                            fuel_start_kg=16.6, fuel_end_kg=15.2, top_speed_kph=324.0,
                        ),
                        Lap(
                            session_participant_id=sp_r1.id, lap_num=3, lap_status="completed", is_valid=True,
                            is_pit_in_lap=True, lap_time_ms=105000,
                            tyre_compound="Soft", max_tyre_wear_pct=17.0, tyre_wear_fl_end_pct=17.0,
                            tyre_wear_fr_end_pct=8.2, tyre_wear_rl_end_pct=7.1, tyre_wear_rr_end_pct=5.6,
                            fuel_start_kg=15.2, fuel_end_kg=13.8,
                        ),
                        Lap(
                            session_participant_id=sp_r1.id, lap_num=4, lap_status="completed", is_valid=True,
                            is_pit_out_lap=True, lap_time_ms=104000,
                            tyre_compound="Medium", max_tyre_wear_pct=4.0, tyre_wear_fl_end_pct=4.0,
                            tyre_wear_fr_end_pct=2.0, tyre_wear_rl_end_pct=1.8, tyre_wear_rr_end_pct=1.4,
                            fuel_start_kg=13.8, fuel_end_kg=12.4,
                        ),
                        Lap(
                            session_participant_id=sp_r1.id, lap_num=5, lap_status="completed", is_valid=True,
                            lap_time_ms=87200, sector_1_ms=32100, sector_2_ms=28900, sector_3_ms=26200,
                            tyre_compound="Medium", max_tyre_wear_pct=8.0, tyre_wear_fl_end_pct=8.0,
                            tyre_wear_fr_end_pct=4.0, tyre_wear_rl_end_pct=3.6, tyre_wear_rr_end_pct=2.8,
                            fuel_start_kg=12.4, fuel_end_kg=11.0,
                        ),
                    ])

                    # Race 2: faster S3 (25400ms), P2 finish
                    db.add_all([
                        Lap(
                            session_participant_id=sp_r2.id, lap_num=1, lap_status="completed", is_valid=True,
                            lap_time_ms=86000, sector_1_ms=32000, sector_2_ms=28600, sector_3_ms=25400,
                            tyre_compound="Medium", max_tyre_wear_pct=4.2, tyre_wear_fl_end_pct=4.2,
                            tyre_wear_fr_end_pct=2.1, tyre_wear_rl_end_pct=1.9, tyre_wear_rr_end_pct=1.4,
                            fuel_start_kg=18.0, fuel_end_kg=16.7, top_speed_kph=331.5,
                        ),
                        Lap(
                            session_participant_id=sp_r2.id, lap_num=2, lap_status="completed", is_valid=True,
                            lap_time_ms=86400, sector_1_ms=32100, sector_2_ms=28700, sector_3_ms=25600,
                            tyre_compound="Medium", max_tyre_wear_pct=8.2, tyre_wear_fl_end_pct=8.2,
                            tyre_wear_fr_end_pct=4.1, tyre_wear_rl_end_pct=3.7, tyre_wear_rr_end_pct=2.8,
                            fuel_start_kg=16.7, fuel_end_kg=15.4,
                        ),
                    ])

                    # Spa lap
                    db.add(Lap(
                        session_participant_id=sp_spa.id, lap_num=1, lap_status="completed", is_valid=True,
                        lap_time_ms=107800, tyre_compound="Soft", max_tyre_wear_pct=5.2,
                    ))
                    db.commit()
                    losail_id = losail.id
                finally:
                    db.close()

                # 1. GET /api/tracks directory summary
                tracks_res = client.get("/api/tracks")
                self.assertEqual(tracks_res.status_code, 200)
                tracks = tracks_res.json()
                self.assertEqual(len(tracks), 2)
                los_row = next(t for t in tracks if t["id"] == losail_id)
                self.assertEqual(los_row["session_count"], 3)
                self.assertEqual(los_row["race_count"], 2)
                self.assertEqual(los_row["quali_count"], 1)
                self.assertEqual(los_row["best_lap_ms"], 85500)
                # Theoretical best: S1 31500 + S2 28200 + S3 25400 = 85100
                self.assertEqual(los_row["theoretical_best_ms"], 85100)
                # Race-only average finish: (4 + 2) / 2 = 3.0 (Quali P5 excluded!)
                self.assertEqual(los_row["avg_finish_position"], 3.0)
                self.assertEqual(los_row["best_finish_position"], 2)
                self.assertEqual(los_row["podiums"], 1)
                self.assertEqual(los_row["total_points"], 30.0)
                self.assertEqual(los_row["limiting_corner"], "FL")
                self.assertAlmostEqual(los_row["avg_wear_by_compound"]["Soft"], 5.5, places=1)
                self.assertAlmostEqual(los_row["avg_wear_by_compound"]["Medium"], 4.0, places=1)

                # 2. GET /api/tracks/{id}?category=Race filters cleanly to Race-only trends
                detail_res = client.get(f"/api/tracks/{losail_id}?category=Race")
                self.assertEqual(detail_res.status_code, 200)
                detail = detail_res.json()
                self.assertEqual(detail["categories_available"], ["Race", "Qualifying"])
                self.assertEqual(detail["summary"]["session_count"], 2)
                self.assertEqual(detail["summary"]["best_lap_ms"], 86000)
                # Pace improved from 87000 (Race 1) to 86000 (Race 2) => -1000ms trend
                self.assertEqual(detail["summary"]["pace_trend_delta_ms"], -1000)
                self.assertEqual(len(detail["session_trends"]), 2)
                self.assertEqual(detail["session_trends"][0]["avg_lap_ms"], 87233)  # Pit in/out excluded!
                self.assertEqual(detail["compound_breakdown"][0]["compound"], "Soft")
                self.assertEqual(detail["compound_breakdown"][1]["compound"], "Medium")
                self.assertAlmostEqual(detail["compound_breakdown"][1]["estimated_laps_to_70_pct"], 17.5, places=1)
                self.assertEqual(detail["top_laps"][0]["lap_time_ms"], 86000)
            finally:
                app.dependency_overrides.clear()
                eng.dispose()

    def test_race_performance_metrics_and_track_rollups(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_url = f"sqlite:///{os.path.join(tmpdir, 'metrics_test.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            SM = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            def override_get_db():
                db = SM()
                try:
                    yield db
                finally:
                    db.close()

            app.dependency_overrides[get_db] = override_get_db
            try:
                client = _ASGIClient(app)
                db = SM()
                try:
                    track = Track(slug="losail", name="Losail", country="Qatar", length_m=5419.0)
                    p_drv = Driver(display_name="Alex", normalized_name="alex")
                    w_drv = Driver(display_name="Winner AI", normalized_name="winner ai", is_ai=True)
                    team = Team(name="Williams")
                    db.add_all([track, p_drv, w_drv, team])
                    db.flush()

                    sess = Session(session_uid="met_race_1", track_id=track.id, session_type="Race")
                    db.add(sess)
                    db.flush()

                    sp_p = SessionParticipant(session_id=sess.id, driver_id=p_drv.id, team_id=team.id, car_index=0, is_player=True, is_ai=False)
                    sp_w = SessionParticipant(session_id=sess.id, driver_id=w_drv.id, team_id=team.id, car_index=1, is_player=False, is_ai=True)
                    db.add_all([sp_p, sp_w])
                    db.flush()

                    # Player: Grid P5 -> L1 P3 (+2 launch) -> Finish P2 (+3 net), 0 penalties
                    db.add_all([
                        SessionResult(session_participant_id=sp_p.id, grid_position=5, finish_position=2, penalty_time_ms=0, points_awarded=18.0, result_status="finished"),
                        SessionResult(session_participant_id=sp_w.id, grid_position=1, finish_position=1, penalty_time_ms=0, points_awarded=25.0, result_status="finished"),
                    ])

                    # Player laps: L1 standing start (excluded from consistency), L2-L6 super steady Softs (~86.0s)
                    p_lap_specs = [
                        (1, 89500, 34000, 29000, 26500, "Soft", 6.0, 5, 3),
                        (2, 86000, 32000, 28500, 25500, "Soft", 11.0, 3, 2),
                        (3, 86100, 32050, 28550, 25500, "Soft", 16.0, 2, 2),
                        (4, 86200, 32100, 28500, 25600, "Soft", 21.0, 2, 2),
                        (5, 86300, 32150, 28550, 25600, "Soft", 26.0, 2, 2),
                        (6, 86400, 32200, 28600, 25600, "Soft", 31.0, 2, 2),
                    ]
                    for lnum, ms, s1, s2, s3, comp, wear, spos, epos in p_lap_specs:
                        lp = Lap(
                            session_participant_id=sp_p.id, lap_num=lnum, lap_status="completed", is_valid=True,
                            lap_time_ms=ms, sector_1_ms=s1, sector_2_ms=s2, sector_3_ms=s3,
                            tyre_compound=comp, max_tyre_wear_pct=wear,
                            tyre_wear_fl_end_pct=wear, tyre_wear_fr_end_pct=wear * 0.5,
                            tyre_wear_rl_end_pct=wear * 0.4, tyre_wear_rr_end_pct=wear * 0.3,
                            start_position=spos, end_position=epos,
                        )
                        db.add(lp)
                        db.flush()
                        if lnum == 2:
                            db.add(CarStateSample(lap_id=lp.id, sample_index=0, front_left_wing_damage=10))

                    # Winner laps: ~85.3s (~0.94% faster than player median 86.2s)
                    for lnum in range(1, 7):
                        db.add(Lap(
                            session_participant_id=sp_w.id, lap_num=lnum, lap_status="completed", is_valid=True,
                            lap_time_ms=88000 if lnum == 1 else 85300,
                        ))

                    # 1 corner-cutting warning + 3 overtakes made / 1 suffered
                    db.add(Penalty(session_participant_id=sp_p.id, lap_num=3, penalty_type="warning", infringement_type="corner_cutting_ran_wide_gained_time_minor"))
                    for _ in range(3):
                        db.add(RaceEvent(session_id=sess.id, event_code="OVERTAKE", participant_id=sp_p.id, other_participant_id=sp_w.id))
                    db.add(RaceEvent(session_id=sess.id, event_code="OVERTAKE", participant_id=sp_w.id, other_participant_id=sp_p.id))
                    db.commit()
                    sess_id, track_id = sess.id, track.id
                finally:
                    db.close()

                res = client.get(f"/api/sessions/{sess_id}/metrics")
                self.assertEqual(res.status_code, 200)
                m = res.json()
                self.assertTrue(m["is_race"])
                # Consistency: 5 clean laps (86000..86400), std=141ms, CV=0.16% -> score 99 or 100, low_sample=False
                self.assertEqual(m["consistency"]["clean_laps_count"], 5)
                self.assertFalse(m["consistency"]["low_sample"])
                self.assertGreaterEqual(m["consistency"]["score"], 98)
                # Pace vs winner: 86200 vs 85300 = +1.06% -> score ~79, rank 2/2
                self.assertEqual(m["pace_vs_field"]["pace_rank"], 2)
                self.assertEqual(m["pace_vs_field"]["ranked_cars"], 2)
                self.assertAlmostEqual(m["pace_vs_field"]["gap_to_winner_pct"], 1.06, places=1)
                self.assertEqual(m["pace_vs_field"]["score"], 79)
                # Clean driving: 100 - 3 (1 warning) - 4 (10% wing dmg * 0.4) = 93
                self.assertEqual(m["clean_driving"]["score"], 93)
                self.assertEqual(m["clean_driving"]["peak_damage_pct"], 10.0)
                # Optimal execution: best 86000 == theoretical 32000+28500+25500 = 86000 -> 100
                self.assertEqual(m["optimal_execution"]["score"], 100)
                # Overall weighted rating present & high (~91)
                self.assertTrue(m["overall_rating"]["is_full_rating"])
                self.assertGreaterEqual(m["overall_rating"]["score"], 90)
                # Tyre Management raw: +100ms/lap slope, 5.0%/lap wear, limiting FL
                self.assertEqual(m["tyre_management"]["avg_pace_slope_ms_per_lap"], 100)
                self.assertAlmostEqual(m["tyre_management"]["avg_wear_per_lap_pct"], 5.0, places=1)
                self.assertEqual(m["tyre_management"]["limiting_corner"], "FL")
                # Racecraft raw: L1 gain +2, net +3, 3 made / 1 suffered
                self.assertEqual(m["racecraft"]["lap_1_gain"], 2)
                self.assertEqual(m["racecraft"]["net_positions_gained"], 3)
                self.assertEqual(m["racecraft"]["overtakes_made"], 3)
                self.assertEqual(m["racecraft"]["overtakes_suffered"], 1)

                # Track rollup should surface the rolled-up averages & per-session ratings
                tr = client.get(f"/api/tracks/{track_id}").json()
                self.assertEqual(tr["summary"]["avg_overall_rating"], float(m["overall_rating"]["score"]))
                self.assertEqual(tr["summary"]["avg_consistency_score"], float(m["consistency"]["score"]))
                self.assertEqual(tr["summary"]["avg_lap_1_gain"], 2.0)
                self.assertEqual(tr["session_trends"][0]["overall_rating"], m["overall_rating"]["score"])
            finally:
                app.dependency_overrides.clear()
                eng.dispose()


if __name__ == "__main__":
    unittest.main()
