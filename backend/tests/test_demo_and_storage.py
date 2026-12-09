"""Unit tests for Phase 4 opt-in .f1udp.gz storage manager and Phase 5 F1_DEMO_MODE lockdown."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from sqlalchemy.orm import sessionmaker

from backend.app import main as main_mod
from backend.app.capture_replay import CaptureReplayController
from backend.app.database import create_db_engine
from backend.app.init_db import bootstrap_db
from backend.app.models import (
    Driver,
    Lap,
    Session as TelemetrySession,
    SessionParticipant,
    Track,
)
from backend.app.raw_capture import FORMAT_VERSION, HEADER_STRUCT, MAGIC, is_raw_capture_enabled


def _valid_capture_bytes() -> bytes:
    return gzip.compress(HEADER_STRUCT.pack(MAGIC, FORMAT_VERSION, 0) + b"")


class _ASGIResponse:
    def __init__(self, status_code: int, body: bytes, headers: dict[str, str], method: str, url: str):
        self.status_code = status_code
        self.body = body
        self.headers = headers
        self.method = method
        self.url = url

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class _ASGIClient:
    def __init__(self, asgi_app):
        self.app = asgi_app

    def request(
        self,
        method: str,
        url: str,
        *,
        json_body=None,
        content: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> _ASGIResponse:
        parts = urlsplit(url)
        if json_body is not None:
            raw_body = json.dumps(json_body).encode("utf-8")
        elif content is not None:
            raw_body = content
        else:
            raw_body = b""

        headers: list[tuple[bytes, bytes]] = [(b"host", b"testserver")]
        if json_body is not None:
            headers.append((b"content-type", b"application/json"))
        elif content is not None:
            headers.append((b"content-type", b"application/octet-stream"))
        if raw_body:
            headers.append((b"content-length", str(len(raw_body)).encode("ascii")))
        for k, v in (extra_headers or {}).items():
            headers.append((k.lower().encode("ascii"), v.encode("utf-8")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": parts.path,
            "raw_path": parts.path.encode("utf-8"),
            "query_string": parts.query.encode("utf-8"),
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        sent = False
        status_holder = [500]
        resp_headers: dict[str, str] = {}
        chunks: list[bytes] = []

        async def _receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        async def _send(message):
            if message["type"] == "http.response.start":
                status_holder[0] = int(message["status"])
                for hk, hv in message.get("headers") or []:
                    resp_headers[hk.decode("latin-1").lower()] = hv.decode("latin-1")
            elif message["type"] == "http.response.body":
                b = message.get("body") or b""
                if b:
                    chunks.append(b)

        asyncio.run(self.app(scope, _receive, _send))
        return _ASGIResponse(status_holder[0], b"".join(chunks), resp_headers, method.upper(), url)


class TestDemoAndCaptureStorage(unittest.TestCase):
    def test_raw_capture_defaults_off(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("F1_RAW_CAPTURE_ENABLED", None)
            self.assertFalse(is_raw_capture_enabled())
        with patch.dict(os.environ, {"F1_RAW_CAPTURE_ENABLED": "1"}):
            self.assertTrue(is_raw_capture_enabled())

    def test_storage_manager_lifecycle_spa_root_and_demo_lockdown(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "app.db")
            cap_dir = os.path.join(td, "captures")
            os.makedirs(cap_dir, exist_ok=True)
            db_url = f"sqlite:///{db_path}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=eng)

            linked_name = "20261208T100000Z_111.f1udp.gz"
            orphan_name = "20261208T100500Z_999.f1udp.gz"
            for fn in (linked_name, orphan_name):
                with open(os.path.join(cap_dir, fn), "wb") as fh:
                    fh.write(_valid_capture_bytes())

            db = TestingSessionLocal()
            track = Track(slug="monza-t", name="Monza", length_m=5793.0)
            drv = Driver(display_name="Tester", normalized_name="tester", is_ai=False)
            db.add_all([track, drv])
            db.flush()
            sess = TelemetrySession(
                track_id=track.id,
                session_uid="111",
                session_type="Race",
                total_laps=5,
                raw_capture_path=linked_name,
            )
            db.add(sess)
            db.flush()
            sp = SessionParticipant(session_id=sess.id, driver_id=drv.id, car_index=0, is_player=True)
            db.add(sp)
            db.flush()
            for ln in (1, 2, 3):
                db.add(Lap(
                    session_participant_id=sp.id,
                    lap_num=ln,
                    lap_status="completed",
                    lap_time_ms=82000 + ln * 150,
                    tyre_compound="Soft",
                    max_tyre_wear_pct=ln * 5.0,
                ))
            db.commit()
            sess_id = sess.id
            lap_id = db.query(Lap.id).first()[0]
            db.close()

            def _override_db():
                s = TestingSessionLocal()
                try:
                    yield s
                finally:
                    s.close()

            test_ctrl = CaptureReplayController(captures_dir=cap_dir)
            prev_override = main_mod.app.dependency_overrides.get(main_mod.get_db)
            main_mod.app.dependency_overrides[main_mod.get_db] = _override_db
            try:
                with patch.object(main_mod, "capture_replay_controller", test_ctrl):
                    client = _ASGIClient(main_mod.app)

                    # Content-negotiated root: JSON for API clients, HTML for browser when frontend/dist exists
                    r_json = client.request("GET", "/", extra_headers={"Accept": "application/json"})
                    self.assertEqual(r_json.status_code, 200)
                    self.assertEqual(r_json.json()["schema_version"], "v3")
                    if os.path.isfile(main_mod._FRONTEND_INDEX):
                        r_html = client.request("GET", "/", extra_headers={"Accept": "text/html"})
                        self.assertEqual(r_html.status_code, 200)
                        self.assertIn("text/html", r_html.headers.get("content-type", ""))

                    # 1. Verify full read-only lockdown in F1_DEMO_MODE=1
                    with patch.dict(os.environ, {"F1_DEMO_MODE": "1", "F1_ALLOW_DB_RESET": "1"}):
                        st = client.request("GET", "/api/status").json()
                        self.assertTrue(st["demo_mode"])
                        self.assertIsNone(st["udp_host"])
                        self.assertEqual(st["demo_featured_session_id"], sess_id)

                        cap_info = client.request("GET", "/api/captures").json()
                        self.assertTrue(cap_info["demo_mode"])
                        self.assertIsNone(cap_info["captures_dir_display"])

                        # Stateless What-If simulator MUST stay allowed (200)
                        sim_res = client.request(
                            "POST",
                            f"/api/sessions/{sess_id}/strategy/simulate",
                            json_body={"stops": [{"lap": 2, "compound": "Medium"}]},
                        )
                        self.assertEqual(sim_res.status_code, 200)

                        # Every mutating endpoint + capture download MUST return 403
                        locked_calls = [
                            client.request("POST", "/api/database/reset"),
                            client.request("POST", "/api/listener/start"),
                            client.request("POST", "/api/listener/stop"),
                            client.request("PUT", "/api/listener/settings", json_body={"udp_host": "0.0.0.0", "udp_port": 20777}),
                            client.request("POST", "/api/listener/settings/reset"),
                            client.request("POST", "/api/live/replay/start"),
                            client.request("POST", "/api/live/replay/stop"),
                            client.request("POST", f"/api/live/replay/capture/start?filename={linked_name}"),
                            client.request("POST", "/api/live/replay/capture/pause"),
                            client.request("POST", "/api/live/replay/capture/speed?speed=2"),
                            client.request("POST", "/api/pitwall/layouts", json_body={"name": "Hack"}),
                            client.request("PUT", "/api/pitwall/layouts/1", json_body={"name": "Hack"}),
                            client.request("DELETE", "/api/pitwall/layouts/1"),
                            client.request("POST", "/api/pitwall/layouts/reorder", json_body={"layout_ids": [1]}),
                            client.request("POST", "/api/pitwall/layouts/import", json_body={"layouts": [{"name": "Hack"}]}),
                            client.request("POST", "/api/pitwall/layouts/reset-defaults"),
                            client.request("PATCH", "/api/seasons/1", json_body={"custom_name": "Hack"}),
                            client.request("PATCH", f"/api/sessions/{sess_id}", json_body={"custom_name": "Hack"}),
                            client.request("DELETE", f"/api/sessions/{sess_id}"),
                            client.request("PATCH", "/api/setups/1", json_body={"name": "Hack"}),
                            client.request("PATCH", f"/api/laps/{lap_id}", json_body={"is_bookmarked": True}),
                            client.request("GET", f"/api/captures/{linked_name}/download"),
                            client.request("DELETE", f"/api/captures/{orphan_name}"),
                            client.request("POST", "/api/captures/prune-orphans"),
                            client.request("POST", "/api/captures/upload?filename=x.f1udp.gz", content=_valid_capture_bytes()),
                        ]
                        for resp in locked_calls:
                            self.assertEqual(
                                resp.status_code,
                                403,
                                f"Expected 403 in demo mode for {resp.method} {resp.url}, got {resp.status_code}",
                            )

                    # 2. Verify self-hosted storage manager operations (F1_DEMO_MODE=0)
                    with patch.dict(os.environ, {"F1_DEMO_MODE": "0", "F1_DISPLAY_HOST_IP": "192.168.1.42"}):
                        ls_body = client.request("GET", "/api/listener/settings").json()
                        self.assertEqual(ls_body["display_host_ip"], "192.168.1.42")
                        self.assertEqual(ls_body["recommended_game_ip"], "192.168.1.42")

                        listing = client.request("GET", "/api/captures").json()
                        self.assertEqual(listing["captures_count"], 2)
                        self.assertEqual(listing["orphan_count"], 1)
                        self.assertIsNotNone(listing["captures_dir_display"])

                        # Reject path traversal on delete/download
                        self.assertIn(
                            client.request("DELETE", "/api/captures/..%2Fevil.f1udp.gz").status_code,
                            (400, 404),
                        )

                        # Reject invalid extension & bad gzip / magic header
                        self.assertEqual(
                            client.request("POST", "/api/captures/upload?filename=bad.txt", content=b"hello").status_code,
                            400,
                        )
                        self.assertEqual(
                            client.request("POST", "/api/captures/upload?filename=bad.f1udp.gz", content=b"not-gzip-at-all-123456").status_code,
                            400,
                        )
                        bad_magic = gzip.compress(b"NOTF1UDP12345678")
                        self.assertEqual(
                            client.request("POST", "/api/captures/upload?filename=badmagic.f1udp.gz", content=bad_magic).status_code,
                            400,
                        )

                        # Valid upload succeeds
                        up = client.request(
                            "POST",
                            "/api/captures/upload?filename=shared_race.f1udp.gz",
                            content=_valid_capture_bytes(),
                        )
                        self.assertEqual(up.status_code, 201)
                        self.assertTrue(os.path.isfile(os.path.join(cap_dir, "shared_race.f1udp.gz")))

                        # Download succeeds
                        dl = client.request("GET", "/api/captures/shared_race.f1udp.gz/download")
                        self.assertEqual(dl.status_code, 200)
                        self.assertEqual(dl.body, _valid_capture_bytes())

                        # Prune orphans removes orphan_name & shared_race, keeps linked_name
                        pruned = client.request("POST", "/api/captures/prune-orphans").json()
                        self.assertEqual(pruned["deleted_count"], 2)
                        self.assertTrue(os.path.isfile(os.path.join(cap_dir, linked_name)))
                        self.assertFalse(os.path.isfile(os.path.join(cap_dir, orphan_name)))

                        # Deleting session with delete_capture=true deletes linked .f1udp.gz
                        del_res = client.request("DELETE", f"/api/sessions/{sess_id}?delete_capture=true").json()
                        self.assertTrue(del_res["deleted"])
                        self.assertTrue(del_res["capture_deleted"])
                        self.assertFalse(os.path.isfile(os.path.join(cap_dir, linked_name)))
            finally:
                if prev_override is not None:
                    main_mod.app.dependency_overrides[main_mod.get_db] = prev_override
                else:
                    main_mod.app.dependency_overrides.pop(main_mod.get_db, None)
                eng.dispose()


if __name__ == "__main__":
    unittest.main()
