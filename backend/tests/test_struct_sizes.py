import ctypes
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from f1.packets import PacketEventData, PacketSessionHistoryData
from backend.app.listener import (
    EXPECTED_PACKET_SIZES,
    EXPECTED_PACKET_SIZES_2026,
    F125CarDamageData,
    F125CarMotionData,
    F125CarSetupData,
    F125CarStatusData,
    F125CarTelemetryData,
    F125LapData,
    F125LiveryColour,
    F125PacketCarDamageData,
    F125PacketCarSetupData,
    F125PacketCarStatusData,
    F125PacketCarTelemetryData,
    F125PacketFinalClassificationData,
    F125PacketHeader,
    F125PacketLapData,
    F125PacketLapPositionsData,
    F125PacketMotionData,
    F125PacketParticipantsData,
    F125ParticipantData,
    F126CarMotionData,
    F126CarStatusData,
    F126CarTelemetry2Data,
    F126CarTelemetryData,
    F126FinalClassificationData,
    F126PacketCarDamageData,
    F126PacketCarSetupData,
    F126PacketCarStatusData,
    F126PacketCarTelemetry2Data,
    F126PacketCarTelemetryData,
    F126PacketFinalClassificationData,
    F126PacketLapData,
    F126PacketLapPositionsData,
    F126PacketMotionData,
    F126PacketParticipantsData,
    F126PacketSessionData,
    F126ParticipantData,
    safe_resolve,
)


class TestF125StructSizes(unittest.TestCase):
    def test_header_size(self):
        self.assertEqual(ctypes.sizeof(F125PacketHeader), 29)

    def test_event_and_history_sizes(self):
        self.assertEqual(ctypes.sizeof(PacketEventData), EXPECTED_PACKET_SIZES[3])
        self.assertEqual(ctypes.sizeof(PacketEventData), 45)
        self.assertEqual(ctypes.sizeof(PacketSessionHistoryData), EXPECTED_PACKET_SIZES[11])
        self.assertEqual(ctypes.sizeof(PacketSessionHistoryData), 1460)

    def test_participants_size(self):
        self.assertEqual(ctypes.sizeof(F125LiveryColour), 3)
        self.assertEqual(ctypes.sizeof(F125ParticipantData), 57)
        self.assertEqual(ctypes.sizeof(F125PacketParticipantsData), EXPECTED_PACKET_SIZES[4])
        self.assertEqual(EXPECTED_PACKET_SIZES[4], 1284)

    def test_motion_size(self):
        self.assertEqual(ctypes.sizeof(F125CarMotionData), 60)
        self.assertEqual(ctypes.sizeof(F125PacketMotionData), EXPECTED_PACKET_SIZES[0])
        self.assertEqual(EXPECTED_PACKET_SIZES[0], 1349)

    def test_setup_size(self):
        self.assertEqual(ctypes.sizeof(F125CarSetupData), 50)
        self.assertEqual(ctypes.sizeof(F125PacketCarSetupData), EXPECTED_PACKET_SIZES[5])
        self.assertEqual(EXPECTED_PACKET_SIZES[5], 1133)

    def test_telemetry_size(self):
        self.assertEqual(ctypes.sizeof(F125CarTelemetryData), 60)
        self.assertEqual(ctypes.sizeof(F125PacketCarTelemetryData), EXPECTED_PACKET_SIZES[6])
        self.assertEqual(EXPECTED_PACKET_SIZES[6], 1352)

    def test_status_size(self):
        self.assertEqual(ctypes.sizeof(F125CarStatusData), 55)
        self.assertEqual(ctypes.sizeof(F125PacketCarStatusData), EXPECTED_PACKET_SIZES[7])
        self.assertEqual(EXPECTED_PACKET_SIZES[7], 1239)

    def test_final_classification_size(self):
        self.assertEqual(ctypes.sizeof(F125PacketFinalClassificationData), EXPECTED_PACKET_SIZES[8])
        self.assertEqual(EXPECTED_PACKET_SIZES[8], 1042)

    def test_damage_size(self):
        self.assertEqual(ctypes.sizeof(F125CarDamageData), 46)
        self.assertEqual(ctypes.sizeof(F125PacketCarDamageData), EXPECTED_PACKET_SIZES[10])
        self.assertEqual(EXPECTED_PACKET_SIZES[10], 1041)

    def test_lap_size(self):
        self.assertEqual(ctypes.sizeof(F125LapData), 57)
        self.assertEqual(ctypes.sizeof(F125PacketLapData), EXPECTED_PACKET_SIZES[2])
        self.assertEqual(EXPECTED_PACKET_SIZES[2], 1285)

    def test_lap_positions_2025_size(self):
        self.assertEqual(ctypes.sizeof(F125PacketLapPositionsData), EXPECTED_PACKET_SIZES[15])
        self.assertEqual(EXPECTED_PACKET_SIZES[15], 1131)


class TestF126StructSizes(unittest.TestCase):
    """Verify every F1 25: 2026 Season Pack (v1.2) packet matches the official EA spec to the byte."""

    def test_motion_2026(self):
        self.assertEqual(ctypes.sizeof(F126CarMotionData), 54)
        self.assertEqual(ctypes.sizeof(F126PacketMotionData), 1325)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[0], 1325)

    def test_session_2026(self):
        self.assertEqual(ctypes.sizeof(F126PacketSessionData), 926)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[1], 926)

    def test_lap_2026(self):
        self.assertEqual(ctypes.sizeof(F126PacketLapData), 1399)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[2], 1399)

    def test_participants_2026(self):
        self.assertEqual(ctypes.sizeof(F126ParticipantData), 60)
        self.assertEqual(ctypes.sizeof(F126PacketParticipantsData), 1470)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[4], 1470)

    def test_setups_2026(self):
        self.assertEqual(ctypes.sizeof(F126PacketCarSetupData), 1233)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[5], 1233)

    def test_telemetry_2026(self):
        self.assertEqual(ctypes.sizeof(F126CarTelemetryData), 59)
        self.assertEqual(ctypes.sizeof(F126PacketCarTelemetryData), 1448)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[6], 1448)

    def test_status_2026(self):
        self.assertEqual(ctypes.sizeof(F126CarStatusData), 59)
        self.assertEqual(ctypes.sizeof(F126PacketCarStatusData), 1445)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[7], 1445)

    def test_final_classification_2026(self):
        self.assertEqual(ctypes.sizeof(F126FinalClassificationData), 46)
        self.assertEqual(ctypes.sizeof(F126PacketFinalClassificationData), 1134)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[8], 1134)

    def test_damage_2026(self):
        self.assertEqual(ctypes.sizeof(F126PacketCarDamageData), 1133)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[10], 1133)

    def test_lap_positions_2026(self):
        self.assertEqual(ctypes.sizeof(F126PacketLapPositionsData), 1231)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[15], 1231)

    def test_telemetry2_2026(self):
        self.assertEqual(ctypes.sizeof(F126CarTelemetry2Data), 10)
        self.assertEqual(ctypes.sizeof(F126PacketCarTelemetry2Data), 269)
        self.assertEqual(EXPECTED_PACKET_SIZES_2026[16], 269)

    def test_auto_detect_2025_vs_2026(self):
        p25 = F125PacketCarTelemetryData()
        p25.header.packet_format = 2025
        p25.header.packet_id = 6
        p25.car_telemetry_data[21].speed = 312
        resolved_25 = safe_resolve(bytes(p25))
        self.assertIsInstance(resolved_25, F125PacketCarTelemetryData)
        self.assertEqual(resolved_25.car_telemetry_data[21].speed, 312)

        p26 = F126PacketCarTelemetryData()
        p26.header.packet_format = 2026
        p26.header.packet_id = 6
        p26.car_telemetry_data[21].speed = 328
        p26.car_telemetry_data[21].gear = 8
        resolved_26 = safe_resolve(bytes(p26))
        self.assertIsInstance(resolved_26, F126PacketCarTelemetryData)
        self.assertEqual(resolved_26.car_telemetry_data[21].speed, 328)
        self.assertEqual(resolved_26.car_telemetry_data[21].gear, 8)

        lp25 = F125PacketLapPositionsData()
        lp25.header.packet_format = 2025
        lp25.header.packet_id = 15
        self.assertIsInstance(safe_resolve(bytes(lp25)), F125PacketLapPositionsData)

        lp26 = F126PacketLapPositionsData()
        lp26.header.packet_format = 2026
        lp26.header.packet_id = 15
        self.assertIsInstance(safe_resolve(bytes(lp26)), F126PacketLapPositionsData)


if __name__ == "__main__":
    unittest.main()
