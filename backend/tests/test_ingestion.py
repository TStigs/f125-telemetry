import os
import sys
import unittest
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from backend.app.database import create_db_engine
from backend.app.init_db import init_in_memory_db
from backend.app.listener import (
    DirectTelemetryListener,
    F126PacketCarDamageData,
    F126PacketCarSetupData,
    F126PacketCarStatusData,
    F126PacketCarTelemetry2Data,
    F126PacketCarTelemetryData,
    F126PacketLapData,
    F126PacketMotionData,
    F126PacketParticipantsData,
    F126PacketSessionData,
)
from backend.app.models import CarSetup, CarStateSample, Lap, TelemetryFrame, TyreStint


class TestF126IngestionPipeline(unittest.TestCase):
    def setUp(self):
        self.engine = create_db_engine("sqlite:///:memory:")
        init_in_memory_db(self.engine)
        self.SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def tearDown(self):
        self.engine.dispose()

    def _make_listener(self):
        lst = DirectTelemetryListener(raw_capture_enabled=False)
        lst._get_db = lambda: self.SessionMaker()
        return lst

    def _send_session_and_participants(self, lst, session_uid=999888777):
        p_sess = F126PacketSessionData()
        p_sess.header.packet_format = 2026
        p_sess.header.game_year = 25
        p_sess.header.packet_version = 1
        p_sess.header.packet_id = 1
        p_sess.header.session_uid = session_uid
        p_sess.header.player_car_index = 21
        p_sess.weather = 0
        p_sess.track_temperature = 31
        p_sess.air_temperature = 22
        p_sess.total_laps = 15
        p_sess.track_length = 5278
        p_sess.session_type = 1
        p_sess.track_id = 0  # Melbourne
        p_sess.game_mode = 31
        p_sess.season_link_identifier = 1001
        p_sess.weekend_link_identifier = 2001
        p_sess.session_link_identifier = 3001
        p_sess.ai_difficulty = 92
        lst._handle_session_packet(p_sess, str(session_uid), session_time_ms=1000)

        p_part = F126PacketParticipantsData()
        p_part.header.packet_format = 2026
        p_part.header.packet_id = 4
        p_part.header.session_uid = session_uid
        p_part.header.player_car_index = 21
        p_part.num_active_cars = 22
        p_part.participants[21].ai_controlled = 0
        p_part.participants[21].driver_id = 62
        p_part.participants[21].team_id = 479
        p_part.participants[21].race_number = 23
        p_part.participants[21].name = b"ALBON"
        p_part.participants[21].show_online_names = 1
        lst._handle_participants_packet(p_part, 21)

    def test_car_setup_dedup_change_detection_and_full_fields(self):
        lst = self._make_listener()
        self._send_session_and_participants(lst)

        p_setup = F126PacketCarSetupData()
        p_setup.header.packet_format = 2026
        p_setup.header.packet_id = 5
        p_setup.header.player_car_index = 21
        s = p_setup.car_setups[21]
        s.front_wing = 24
        s.rear_wing = 20
        s.on_throttle = 55
        s.off_throttle = 50
        s.front_camber = -3.5
        s.rear_camber = -1.5
        s.front_toe = 0.05
        s.rear_toe = 0.20
        s.front_suspension = 35
        s.rear_suspension = 12
        s.front_anti_roll_bar = 14
        s.rear_anti_roll_bar = 6
        s.front_suspension_height = 22
        s.rear_suspension_height = 48
        s.brake_pressure = 100
        s.brake_bias = 56
        s.engine_braking = 60
        s.front_left_tyre_pressure = 23.0
        s.front_right_tyre_pressure = 23.0
        s.rear_left_tyre_pressure = 20.5
        s.rear_right_tyre_pressure = 20.5
        s.ballast = 2
        s.fuel_load = 42.5

        lst._handle_car_setup_packet(p_setup, 21, 1000)
        lst._handle_car_setup_packet(p_setup, 21, 1500)

        db = self.SessionMaker()
        self.assertEqual(db.query(CarSetup).count(), 1)
        saved = db.query(CarSetup).first()
        self.assertEqual(saved.front_wing, 24)
        self.assertEqual(saved.rear_wing, 20)
        self.assertEqual(saved.engine_braking, 60)
        self.assertEqual(saved.ballast, 2)
        self.assertAlmostEqual(saved.fuel_load, 42.5, places=1)
        self.assertIsNotNone(saved.setup_hash)

        s.front_wing = 26
        lst._handle_car_setup_packet(p_setup, 21, 5000)
        self.assertEqual(db.query(CarSetup).count(), 2)
        db.close()

    def test_split_telemetry_car_state_resume_and_completed_lap_protection(self):
        lst = self._make_listener()
        self._send_session_and_participants(lst)

        p_lap = F126PacketLapData()
        p_lap.lap_data[21].current_lap_num = 1
        p_lap.lap_data[21].current_lap_time_in_ms = 28500
        p_lap.lap_data[21].sector1_time_ms_part = 28100
        p_lap.lap_data[21].sector2_time_ms_part = 18900
        p_lap.lap_data[21].lap_distance = 1200.0
        p_lap.lap_data[21].car_position = 3
        lst._handle_lap_packet(p_lap, 21, 100, session_time_ms=100000)

        p_stat = F126PacketCarStatusData()
        p_stat.car_status_data[21].visual_tyre_compound = 18  # Hard
        p_stat.car_status_data[21].actual_tyre_compound = 19  # C2
        p_stat.car_status_data[21].tyre_age_laps = 0
        p_stat.car_status_data[21].fuel_in_tank = 12.5
        p_stat.car_status_data[21].fuel_remaining_laps = 7.4
        p_stat.car_status_data[21].ers_store_energy = 2000000.0
        p_stat.car_status_data[21].ers_deployed_this_lap = 500000.0
        lst._handle_status_packet(p_stat, 21, 100)

        p_dmg = F126PacketCarDamageData()
        p_dmg.car_damage_data[21].tyres_wear[2] = 4.5
        p_dmg.car_damage_data[21].front_left_wing_damage = 10
        lst._handle_damage_packet(p_dmg, 21, 100)

        p_t2 = F126PacketCarTelemetry2Data()
        p_t2.car_telemetry2_data[21].active_aero_mode = 1
        p_t2.car_telemetry2_data[21].overtake_active = 1
        p_t2.car_telemetry2_data[21].is_2026_regulations = 1
        lst._handle_telemetry2_packet(p_t2, 21)

        p_mot = F126PacketMotionData()
        p_mot.header.packet_format = 2026
        p_mot.car_motion_data[21].world_position_x = 123.4
        p_mot.car_motion_data[21].world_position_y = 12.0
        p_mot.car_motion_data[21].world_position_z = -45.6
        p_mot.car_motion_data[21].g_force_lateral = 3250   # 3.25 G
        p_mot.car_motion_data[21].g_force_longitudinal = -4100  # -4.1 G
        lst._handle_motion_packet(p_mot, 21, 100)

        for idx_f, fid in enumerate((100, 101, 102)):
            p_tel = F126PacketCarTelemetryData()
            p_tel.car_telemetry_data[21].speed = 310 + idx_f
            p_tel.car_telemetry_data[21].engine_rpm = 11500 + idx_f * 100
            p_tel.car_telemetry_data[21].gear = 8
            p_tel.car_telemetry_data[21].throttle = 1.0
            p_tel.car_telemetry_data[21].tyres_surface_temperature[2] = 98
            p_tel.car_telemetry_data[21].tyres_inner_temperature[2] = 103
            p_tel.car_telemetry_data[21].brakes_temperature[2] = 610
            p_tel.car_telemetry_data[21].tyres_pressure[2] = 23.4
            lst._handle_telemetry_packet(p_tel, 21, fid)
            # 100 @ 100000ms, 101 @ 100050ms (same second), 102 @ 101200ms (next second -> 2nd car_state)
            st_ms = 100000 if idx_f == 0 else (100050 if idx_f == 1 else 101200)
            lst._check_and_commit_frame(fid, fid, session_time_ms=st_ms)

        lst._flush_pending_batches(force=True)

        # Complete Lap 1 by moving to Lap 2
        p_lap2 = F126PacketLapData()
        p_lap2.lap_data[21].current_lap_num = 2
        p_lap2.lap_data[21].current_lap_time_in_ms = 500
        p_lap2.lap_data[21].last_lap_time_in_ms = 81500
        lst._handle_lap_packet(p_lap2, 21, 200, session_time_ms=153000)

        # Simulate server restart
        lst2 = self._make_listener()
        self._send_session_and_participants(lst2)

        p_lap1_again = F126PacketLapData()
        p_lap1_again.lap_data[21].current_lap_num = 1
        p_lap1_again.lap_data[21].current_lap_time_in_ms = 667
        lst2._handle_lap_packet(p_lap1_again, 21, 300, session_time_ms=160000)

        p_tel_resume = F126PacketCarTelemetryData()
        p_tel_resume.car_telemetry_data[21].speed = 299
        p_tel_resume.car_telemetry_data[21].gear = 7
        lst2._handle_telemetry_packet(p_tel_resume, 21, 300)
        lst2._check_and_commit_frame(300, 300, session_time_ms=160000)
        lst2._flush_pending_batches(force=True)

        db = self.SessionMaker()
        lap1 = db.query(Lap).filter_by(lap_num=1).first()
        self.assertEqual(lap1.lap_status, "completed")
        self.assertEqual(lap1.lap_time_ms, 81500)
        self.assertEqual(lap1.sector_3_ms, 81500 - (28100 + 18900))
        self.assertEqual(lap1.tyre_compound, "Hard")
        self.assertEqual(lap1.tyre_actual_compound, "C2")
        self.assertEqual(lap1.frame_count, 4)
        self.assertAlmostEqual(lap1.top_speed_kph, 312.0, places=1)
        self.assertAlmostEqual(lap1.fuel_end_kg, 12.5, places=1)
        self.assertAlmostEqual(lap1.max_tyre_wear_pct, 4.5, places=1)

        frames = db.query(TelemetryFrame).filter_by(lap_id=lap1.id).order_by(TelemetryFrame.sample_index).all()
        self.assertEqual([f.sample_index for f in frames], [0, 1, 2, 3])
        self.assertEqual(frames[0].session_time_ms, 100000)
        self.assertEqual(frames[0].lap_time_ms, 28500)
        self.assertEqual(frames[0].engine_rpm, 11500)
        self.assertAlmostEqual(frames[0].g_force_lat, 3.25, places=2)
        self.assertAlmostEqual(frames[0].g_force_lon, -4.10, places=2)
        self.assertEqual(frames[0].active_aero_mode, 1)
        self.assertTrue(frames[0].overtake_active)

        states = db.query(CarStateSample).filter_by(lap_id=lap1.id).order_by(CarStateSample.sample_index).all()
        self.assertEqual(len(states), 3)  # 2 from lst (1s apart) + 1 after restart
        self.assertAlmostEqual(states[0].ers_store_pct, 50.0, places=1)
        self.assertAlmostEqual(states[0].fuel_remaining_kg, 12.5, places=1)
        self.assertEqual(states[0].tyre_surface_temp_fl_c, 98)
        self.assertEqual(states[0].tyre_inner_temp_fl_c, 103)
        self.assertEqual(states[0].brake_temp_fl_c, 610)
        self.assertEqual(states[0].front_left_wing_damage, 10)

        stints = db.query(TyreStint).all()
        self.assertEqual(len(stints), 1)
        self.assertEqual(stints[0].compound, "C2")
        self.assertEqual(stints[0].visual_compound, "Hard")
        db.close()

    def test_udp_env_defaults_and_snapshot_basename(self):
        prev_host = os.environ.get("F1_UDP_HOST")
        prev_port = os.environ.get("F1_UDP_PORT")
        try:
            os.environ["F1_UDP_HOST"] = "127.0.0.1"
            os.environ["F1_UDP_PORT"] = "20888"
            lst = DirectTelemetryListener(raw_capture_enabled=False, memory_only=True)
            self.assertEqual(lst.host, "127.0.0.1")
            self.assertEqual(lst.port, 20888)

            lst._current_raw_capture_path = "/tmp/private_dir/20261201T000000Z_12345.f1udp.gz"
            snap = lst.get_live_snapshot()
            self.assertEqual(snap["ingestion"]["udp_host"], "127.0.0.1")
            self.assertEqual(snap["ingestion"]["udp_port"], 20888)
            self.assertEqual(snap["ingestion"]["raw_capture_path"], "20261201T000000Z_12345.f1udp.gz")

            os.environ["F1_UDP_PORT"] = "not-a-port"
            lst_fallback = DirectTelemetryListener(raw_capture_enabled=False, memory_only=True)
            self.assertEqual(lst_fallback.port, 20777)
        finally:
            if prev_host is None:
                os.environ.pop("F1_UDP_HOST", None)
            else:
                os.environ["F1_UDP_HOST"] = prev_host
            if prev_port is None:
                os.environ.pop("F1_UDP_PORT", None)
            else:
                os.environ["F1_UDP_PORT"] = prev_port


if __name__ == "__main__":
    unittest.main()
