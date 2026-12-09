# F1® 25 UDP Telemetry: Data Structures & Ingestion Specification

## 1. Executive Summary

This document specifies the binary packet data structures and recommended ingestion architecture for **F1® 25 UDP Telemetry Output**. 

The F1 25 game streams real-time telemetry over UDP to local applications and hardware devices (e.g., motion platforms, dashboards, LED devices). Data is packed without alignment padding, encoded in **Little-Endian** format, and split across 16 specialized packet types.

---

## 2. Technical Transmission Specifications

* **Protocol:** UDP (User Datagram Protocol), supporting Unicast IP and Subnet Broadcast.
* **Default Port:** `20777` (configurable in-game or via `hardware_settings_config.xml`).
* **Byte Ordering:** Little-Endian (`<` in Python `struct` format strings).
* **Memory Packing:** All structs are strictly packed (no padding bytes inserted).
* **Maximum Array Size:** Up to 22 cars (`cs_maxNumCarsInUDPData = 22`).
* **Max Datagram Size:** ~1,460 bytes.

---

## 3. Core Header Structure (`PacketHeader`)

Every packet begins with the exact same **29-byte Header**. This allows the ingestion listener to inspect the packet format, version, type (`m_packetId`), frame ID, session timestamp, and player car index before processing the payload.

```cpp
struct PacketHeader
{
    uint16 m_packetFormat;             // 2025
    uint8  m_gameYear;                 // Game year - last two digits (25)
    uint8  m_gameMajorVersion;         // Game major version - "X.00"
    uint8  m_gameMinorVersion;         // Game minor version - "1.XX"
    uint8  m_packetVersion;            // Packet type version (starts from 1)
    uint8  m_packetId;                 // Identifier for packet type (0 to 15)
    uint64 m_sessionUID;               // Unique identifier for the session
    float  m_sessionTime;              // Session timestamp in seconds
    uint32 m_frameIdentifier;          // Frame identifier (resets on flashback)
    uint32 m_overallFrameIdentifier;   // Frame identifier (persists across flashbacks)
    uint8  m_playerCarIndex;           // Index of primary player's car in car array (0-21)
    uint8  m_secondaryPlayerCarIndex;  // Index of secondary player's car in splitscreen (255 if none)
};
```

---

## 4. Packet Type Registry

| Packet ID | Packet Name | Update Frequency | Size (Bytes) | Description |
| :---: | :--- | :--- | :---: | :--- |
| **0** | **Motion** | Menu rate (up to 60Hz) | 1,349 | Physics data (world pos, velocity, vectors, G-forces, pitch/roll/yaw) for all cars. |
| **1** | **Session** | 2 per second | 753 | Session info, track ID, weather, temps, AI difficulty, safety car status, forecast samples. |
| **2** | **Lap Data** | Menu rate (up to 60Hz) | 1,285 | Sector times, current/last lap time, deltas, positions, pit status, warnings/penalties. |
| **3** | **Event** | Event-triggered | 45 | Session events (session start/end, fastest lap, penalties, safety car, collisions). |
| **4** | **Participants** | Every 5 seconds | 1,284 | Driver names, team IDs, driver IDs, nationalities, network platform, car livery colors. |
| **5** | **Car Setups** | 2 per second | 1,133 | Aerodynamics, differential, suspension geometry, anti-roll bars, brake bias, tire pressures. |
| **6** | **Car Telemetry** | Menu rate (up to 60Hz) | 1,352 | Speed (km/h), throttle, brake, steer, gear, engine RPM, DRS, temperatures, tire pressures. |
| **7** | **Car Status** | Menu rate (up to 60Hz) | 1,239 | TCS/ABS settings, fuel mix, fuel in tank, max/idle RPM, DRS status, ERS energy/deployment. |
| **8** | **Final Classification** | Once at race end | 1,042 | Finishing positions, total race time, points scored, penalties time/count, stint details. |
| **9** | **Lobby Info** | 2 per second (lobby) | 954 | Multiplayer lobby players, ready status, car numbers, telemetry privacy flags. |
| **10** | **Car Damage** | 10 per second | 1,041 | Tire wear %, tire damage %, wing/floor/diffuser damage, engine component wear. |
| **11** | **Session History** | 20 per second (cycled) | 1,460 | Historical lap times, sector times, lap validity flags, tire stint histories per vehicle. |
| **12** | **Tyre Sets** | 20 per second (cycled) | 231 | 20 tire sets data (wear, life span, recommendations, fitted status). |
| **13** | **Motion Ex** | Menu rate (up to 60Hz) | 273 | Extended motion physics for local player car (suspension, slip ratio, wheel forces). |
| **14** | **Time Trial** | 1 per second | 101 | Time trial specific personal best, session best, and rival data. |
| **15** | **Lap Positions** | 1 per second | 1,131 | Car positions at the start of each lap (up to 50 laps per packet). |

---

## 5. Primary Ingestion Data Structures

### 5.1 Car Telemetry Packet (ID 6)
```cpp
struct CarTelemetryData
{
    uint16 m_speed;                      // Speed of car in kilometres per hour
    float  m_throttle;                   // Amount of throttle applied (0.0 to 1.0)
    float  m_steer;                      // Steering (-1.0 full left to 1.0 full right)
    float  m_brake;                      // Amount of brake applied (0.0 to 1.0)
    uint8  m_clutch;                     // Amount of clutch applied (0 to 100)
    int8   m_gear;                       // Gear selected (1-8, N=0, R=-1)
    uint16 m_engineRPM;                  // Engine RPM
    uint8  m_drs;                        // 0 = off, 1 = on
    uint8  m_revLightsPercent;           // Rev lights indicator (percentage)
    uint16 m_revLightsBitValue;          // Rev lights bitmask (bit 0 = leftmost, bit 14 = rightmost)
    uint16 m_brakesTemperature[4];       // Brakes temperature (celsius) [RL, RR, FL, FR]
    uint8  m_tyresSurfaceTemperature[4]; // Tyres surface temperature (celsius)
    uint8  m_tyresInnerTemperature[4];   // Tyres inner temperature (celsius)
    uint16 m_engineTemperature;          // Engine temperature (celsius)
    float  m_tyresPressure[4];           // Tyres pressure (PSI)
    uint8  m_surfaceType[4];             // Driving surface type ID
};

struct PacketCarTelemetryData
{
    PacketHeader     m_header;
    CarTelemetryData m_carTelemetryData[22];
    uint8            m_mfdPanelIndex;                  // Open MFD panel index (255 = closed)
    uint8            m_mfdPanelIndexSecondaryPlayer;
    int8             m_suggestedGear;                  // Suggested gear (1-8, 0 if none)
};
```

### 5.2 Lap Data Packet (ID 2)
```cpp
struct LapData
{
    uint32 m_lastLapTimeInMS;             // Last lap time in milliseconds
    uint32 m_currentLapTimeInMS;          // Current time around lap in milliseconds
    uint16 m_sector1TimeMSPart;           // Sector 1 time MS part
    uint8  m_sector1TimeMinutesPart;      // Sector 1 whole minutes part
    uint16 m_sector2TimeMSPart;           // Sector 2 time MS part
    uint8  m_sector2TimeMinutesPart;      // Sector 2 whole minutes part
    uint16 m_deltaToCarInFrontMSPart;     // Time delta to car in front MS part
    uint8  m_deltaToCarInFrontMinutesPart;// Time delta to car in front whole minutes part
    uint16 m_deltaToRaceLeaderMSPart;     // Time delta to leader MS part
    uint8  m_deltaToRaceLeaderMinutesPart;// Time delta to leader whole minutes part
    float  m_lapDistance;                 // Distance around current lap in metres
    float  m_totalDistance;               // Total distance travelled in session metres
    float  m_safetyCarDelta;              // Delta in seconds for safety car
    uint8  m_carPosition;                 // Car race position
    uint8  m_currentLapNum;               // Current lap number
    uint8  m_pitStatus;                   // 0 = none, 1 = pitting, 2 = in pit area
    uint8  m_numPitStops;                 // Number of pit stops taken
    uint8  m_sector;                      // 0 = sector1, 1 = sector2, 2 = sector3
    uint8  m_currentLapInvalid;           // 0 = valid, 1 = invalid
    uint8  m_penalties;                   // Accumulated time penalties in seconds
    uint8  m_totalWarnings;               // Accumulated warnings
    uint8  m_cornerCuttingWarnings;       // Accumulated corner cutting warnings
    uint8  m_numUnservedDriveThroughPens; // Drive throughs left to serve
    uint8  m_numUnservedStopGoPens;       // Stop-gos left to serve
    uint8  m_gridPosition;                // Grid start position
    uint8  m_driverStatus;                // 0=in garage, 1=flying lap, 2=in lap, 3=out lap, 4=on track
    uint8  m_resultStatus;                // 0=invalid, 1=inactive, 2=active, 3=finished, etc.
    uint8  m_pitLaneTimerActive;          // 0 = inactive, 1 = active
    uint16 m_pitLaneTimeInLaneInMS;       // Time spent in pit lane in ms
    uint16 m_pitStopTimerInMS;            // Time spent in pit stop in ms
    uint8  m_pitStopShouldServePen;      // Penalty serve indicator
    float  m_speedTrapFastestSpeed;      // Speed trap top speed in kmph
    uint8  m_speedTrapFastestLap;        // Lap number of speed trap top speed
};
```

### 5.3 Car Damage Packet (ID 10)
```cpp
struct CarDamageData
{
    float m_tyresWear[4];              // Tyre wear percentage [RL, RR, FL, FR]
    uint8 m_tyresDamage[4];            // Tyre damage percentage
    uint8 m_brakesDamage[4];           // Brakes damage percentage
    uint8 m_tyreBlisters[4];           // Tyre blisters value percentage
    uint8 m_frontLeftWingDamage;       // Front left wing damage %
    uint8 m_frontRightWingDamage;      // Front right wing damage %
    uint8 m_rearWingDamage;            // Rear wing damage %
    uint8 m_floorDamage;               // Floor damage %
    uint8 m_diffuserDamage;            // Diffuser damage %
    uint8 m_sidepodDamage;             // Sidepod damage %
    uint8 m_drsFault;                  // 0 = OK, 1 = fault
    uint8 m_ersFault;                  // 0 = OK, 1 = fault
    uint8 m_gearBoxDamage;             // Gearbox damage %
    uint8 m_engineDamage;              // Engine damage %
    uint8 m_engineMGUHWear;            // MGU-H wear %
    uint8 m_engineESWear;              // ES wear %
    uint8 m_engineCEWear;              // CE wear %
    uint8 m_engineICEWear;             // ICE wear %
    uint8 m_engineMGUKWear;            // MGU-K wear %
    uint8 m_engineTCWear;              // Turbocharger wear %
    uint8 m_engineBlown;               // 0 = OK, 1 = fault
    uint8 m_engineSeized;              // 0 = OK, 1 = fault
};
```

---

## 6. Recommended Ingestion Architecture

### Pipeline Diagram
```
┌────────────────────────┐
│ F1 25 Game / Console   │ (UDP Datagrams on port 20777)
└───────────┬────────────┘
            │
            ▼
┌────────────────────────┐
│ Async UDP Listener     │ (Python socket server / asyncio)
└───────────┬────────────┘
            │
            ▼
┌────────────────────────┐
│ Packet Header Parser   │ (Extract Packet ID, Frame ID, Player Index)
└───────────┬────────────┘
            │
            ▼
┌────────────────────────┐
│ Frame Synchronizer     │ (Group Telemetry, Lap, Damage packets by frame_id)
└───────────┬────────────┘
            │
      ┌─────┴─────────────────────┐
      ▼                           ▼
┌───────────┴────────────┐  ┌─────┴────────────────────┐
│ SQLite / TimescaleDB   │  │ WebSocket Broadcast Hub  │
│ (Persistent Storage)   │  │ (Real-time Web Frontend) │
└────────────────────────┘  └──────────────────────────┘
```

### Ingestion Implementation (Python Pattern)

```python
import socket
import struct
import sqlite3
from datetime import datetime

HEADER_FORMAT = "<HBBBBBQfIIBB"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)

CAR_TELEMETRY_FORMAT = "<HffffbBHBB4H4HBH4f4B"
CAR_TELEMETRY_SIZE = struct.calcsize(CAR_TELEMETRY_FORMAT)

LAP_DATA_FORMAT = "<IIHBHBHHHHfffBBBBBBBBBBBBHHBfB"
LAP_DATA_SIZE = struct.calcsize(LAP_DATA_FORMAT)

CAR_DAMAGE_FORMAT = "<4f4B4B4BBBBBBBBBBBBBBBB"
CAR_DAMAGE_SIZE = struct.calcsize(CAR_DAMAGE_FORMAT)

class F1TelemetryIngestor:
    def __init__(self, host="0.0.0.0", port=20777):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.frame_buffer = {}

    def parse_header(self, data):
        unpacked = struct.unpack(HEADER_FORMAT, data[:HEADER_SIZE])
        return {
            "packet_format": unpacked[0],
            "game_year": unpacked[1],
            "packet_id": unpacked[5],
            "session_uid": unpacked[6],
            "session_time": unpacked[7],
            "frame_id": unpacked[8],
            "player_car_idx": unpacked[10]
        }

    def start(self):
        print("🏎️ Ingestor active. Listening for F1 25 telemetry...")
        while True:
            data, _ = self.sock.recvfrom(2048)
            header = self.parse_header(data)
            frame_id = header["frame_id"]
            p_idx = header["player_car_idx"]
            packet_id = header["packet_id"]

            if frame_id not in self.frame_buffer:
                self.frame_buffer[frame_id] = {
                    "timestamp": datetime.utcnow().isoformat(),
                    "speed": None, "gear": None, "throttle": None, "brake": None, "steer": None,
                    "lap_time": None, "lap_distance": None,
                    "tyre_wear": None
                }

            payload = data[HEADER_SIZE:]

            # Packet ID 6: Car Telemetry
            if packet_id == 6:
                offset = p_idx * CAR_TELEMETRY_SIZE
                car_telemetry = struct.unpack(CAR_TELEMETRY_FORMAT, payload[offset:offset + CAR_TELEMETRY_SIZE])
                self.frame_buffer[frame_id].update({
                    "speed": car_telemetry[0],
                    "throttle": car_telemetry[1],
                    "steer": car_telemetry[2],
                    "brake": car_telemetry[3],
                    "gear": car_telemetry[5]
                })

            # Packet ID 2: Lap Data
            elif packet_id == 2:
                offset = p_idx * LAP_DATA_SIZE
                lap = struct.unpack(LAP_DATA_FORMAT, payload[offset:offset + LAP_DATA_SIZE])
                self.frame_buffer[frame_id].update({
                    "lap_time": lap[1],
                    "lap_distance": lap[10]
                })

            # Packet ID 10: Car Damage
            elif packet_id == 10:
                offset = p_idx * CAR_DAMAGE_SIZE
                damage = struct.unpack(CAR_DAMAGE_FORMAT, payload[offset:offset + CAR_DAMAGE_SIZE])
                self.frame_buffer[frame_id].update({
                    "tyre_wear": [damage[0], damage[1], damage[2], damage[3]]
                })

            # Evaluate frame completion & flush
            frame = self.frame_buffer[frame_id]
            if frame["speed"] is not None and frame["lap_time"] is not None:
                self.flush_frame(frame_id, frame)
                del self.frame_buffer[frame_id]

            # Prune stale frames
            if len(self.frame_buffer) > 300:
                oldest = min(self.frame_buffer.keys())
                del self.frame_buffer[oldest]

    def flush_frame(self, frame_id, frame):
        # Process, persist to database, or stream via WebSockets
        pass
```

---

## 7. Critical Implementation Guidelines

1. **Dynamic Player Indexing:** Always dereference car data using `header.m_playerCarIndex`. Do not assume car 0 is the local player.
2. **Buffer Pruning & Memory Safety:** Maintain a frame counter threshold (e.g. 300 frames) to prune incomplete frame buffers caused by UDP packet loss.
3. **Async / Non-Blocking Networking:** Ingest packets on a background thread or async I/O loop (`asyncio` datagram protocol) to ensure socket buffers do not overflow.
4. **Telemetry Privacy Handling:** In multiplayer matches where players use `Restricted` privacy settings, sensitive telemetry fields (fuel, wear, ERS) will return `0`. Your app should handle zero values gracefully without crashing or throwing errors.
