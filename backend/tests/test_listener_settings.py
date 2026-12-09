"""Tests for persisted UDP listener settings, Alembic migration 003, rollback & sender filtering."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import unittest
from urllib.parse import urlsplit

from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from backend.app import main as main_module
from backend.app.database import create_db_engine, get_db
from backend.app.init_db import ALEMBIC_INI_PATH, bootstrap_db
from backend.app.listener import DirectTelemetryListener, normalize_ipv4
from backend.app.models import ListenerSettings


def _pick_free_udp_port(host: str = "127.0.0.1") -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((host, 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


class _ASGIResponse:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self._body = body

    def json(self):
        return json.loads(self._body.decode("utf-8"))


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


class TestListenerSettings(unittest.TestCase):
    def _setup_temp_db(self):
        tmpdir = tempfile.mkdtemp(prefix="f1_listener_settings_")
        db_path = os.path.join(tmpdir, "test.db")
        db_url = f"sqlite:///{db_path}"
        bootstrap_db(db_url=db_url)
        eng = create_db_engine(db_url)
        sm = sessionmaker(autocommit=False, autoflush=False, bind=eng)
        return tmpdir, db_path, db_url, eng, sm

    def test_alembic_003_upgrade_downgrade_and_constraints(self):
        tmpdir, db_path, db_url, eng, sm = self._setup_temp_db()
        try:
            db = sm()
            try:
                # Singleton constraint blocks id != 1
                db.add(ListenerSettings(id=2, udp_host="0.0.0.0", udp_port=20777))
                with self.assertRaises(IntegrityError):
                    db.commit()
                db.rollback()

                # Port range constraint blocks invalid ports
                db.add(ListenerSettings(id=1, udp_host="0.0.0.0", udp_port=70000))
                with self.assertRaises(IntegrityError):
                    db.commit()
                db.rollback()

                db.add(ListenerSettings(id=1, udp_host="127.0.0.1", udp_port=20888, raw_capture_enabled=False))
                db.commit()
                saved = db.query(ListenerSettings).filter_by(id=1).first()
                self.assertIsNotNone(saved)
                self.assertEqual(saved.udp_port, 20888)
            finally:
                db.close()

            eng.dispose()
            cfg = Config(ALEMBIC_INI_PATH)
            cfg.set_main_option("sqlalchemy.url", db_url)
            command.downgrade(cfg, "002")
            conn = sqlite3.connect(db_path)
            tables_down = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            conn.close()
            self.assertNotIn("listener_settings", tables_down)

            command.upgrade(cfg, "head")
            conn = sqlite3.connect(db_path)
            tables_up = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            conn.close()
            self.assertIn("listener_settings", tables_up)
        finally:
            eng.dispose()
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_normalize_ipv4_and_sender_filter(self):
        self.assertEqual(normalize_ipv4(" 0.0.0.0 "), "0.0.0.0")
        self.assertIsNone(normalize_ipv4("   ", allow_empty=True))
        with self.assertRaises(ValueError):
            normalize_ipv4("999.1.1.1")
        with self.assertRaises(ValueError):
            normalize_ipv4("localhost")

        lst = DirectTelemetryListener(host="127.0.0.1", port=20777, memory_only=True)
        self.assertTrue(lst.should_accept_sender("198.51.100.10"))
        self.assertEqual(lst.last_sender_ip, "198.51.100.10")
        self.assertEqual(lst.filtered_packets, 0)

        ok, err = lst.reconfigure(
            host="127.0.0.1",
            port=20777,
            allowed_sender_ip="198.51.100.20",
            validate_bind_when_stopped=False,
        )
        self.assertTrue(ok, err)
        self.assertFalse(lst.should_accept_sender("198.51.100.10"))
        self.assertEqual(lst.filtered_packets, 1)
        self.assertTrue(lst.should_accept_sender("198.51.100.20"))
        self.assertEqual(lst.filtered_packets, 1)

        # Updating sender filter resets filtered counter
        ok2, err2 = lst.reconfigure(
            host="127.0.0.1",
            port=20777,
            allowed_sender_ip=None,
            validate_bind_when_stopped=False,
        )
        self.assertTrue(ok2, err2)
        self.assertEqual(lst.filtered_packets, 0)

    def test_live_reconfigure_rollback_on_port_conflict_and_foreign_ip(self):
        port_a = _pick_free_udp_port()
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(("127.0.0.1", 0))
        port_busy = int(blocker.getsockname()[1])
        port_c = _pick_free_udp_port()
        while port_c in (port_a, port_busy):
            port_c = _pick_free_udp_port()

        lst = DirectTelemetryListener(host="127.0.0.1", port=port_a, memory_only=True)
        try:
            self.assertTrue(lst.start())
            self.assertTrue(lst.running)
            self.assertIsNone(lst.bind_error)

            # 1. Conflict with already-bound socket -> fails cleanly & rolls back to port_a
            ok_busy, err_busy = lst.reconfigure(host="127.0.0.1", port=port_busy)
            self.assertFalse(ok_busy)
            self.assertIn("already in use", (err_busy or "").lower())
            self.assertTrue(lst.running)
            self.assertEqual(lst.port, port_a)

            # 2. Foreign IP not assigned to this host -> friendly hint & rolls back to port_a
            ok_foreign, err_foreign = lst.reconfigure(host="198.51.100.250", port=port_a)
            self.assertFalse(ok_foreign)
            self.assertIn("allowed sender ip", (err_foreign or "").lower())
            self.assertTrue(lst.running)
            self.assertEqual((lst.host, lst.port), ("127.0.0.1", port_a))

            # 3. Valid free port -> succeeds and keeps running
            ok_move, err_move = lst.reconfigure(
                host="127.0.0.1",
                port=port_c,
                allowed_sender_ip="127.0.0.1",
            )
            self.assertTrue(ok_move, err_move)
            self.assertTrue(lst.running)
            self.assertEqual(lst.port, port_c)
            self.assertEqual(lst.allowed_sender_ip, "127.0.0.1")
        finally:
            lst.stop()
            blocker.close()

    def test_api_crud_persistence_validation_and_demo_mode(self):
        tmpdir, _db_path, _db_url, eng, sm = self._setup_temp_db()
        prev_override = main_module.app.dependency_overrides.get(get_db)
        prev_listener = main_module.listener
        prev_demo = os.environ.get("F1_DEMO_MODE")
        prev_disabled = os.environ.get("F1_DISABLE_LISTENER")

        isolated_listener = DirectTelemetryListener(host="127.0.0.1", port=_pick_free_udp_port(), memory_only=False, captures_dir=os.path.join(tmpdir, "caps"))

        def _override_db():
            db = sm()
            try:
                yield db
            finally:
                db.close()

        main_module.app.dependency_overrides[get_db] = _override_db
        main_module.listener = isolated_listener
        os.environ.pop("F1_DEMO_MODE", None)
        os.environ.pop("F1_DISABLE_LISTENER", None)

        client = _ASGIClient(main_module.app)
        try:
            # Default response (no row yet)
            r_get = client.request("GET", "/api/listener/settings")
            self.assertEqual(r_get.status_code, 200)
            body = r_get.json()
            self.assertEqual(body["source"], "default")
            self.assertFalse(body["demo_mode"])

            # Invalid IPv4 rejected with 422
            r_bad = client.request(
                "PUT",
                "/api/listener/settings",
                {"udp_host": "not-an-ip", "udp_port": 20777, "raw_capture_enabled": True},
            )
            self.assertEqual(r_bad.status_code, 422)

            # Foreign bind IP rejected with 409 and NOT persisted
            r_foreign = client.request(
                "PUT",
                "/api/listener/settings",
                {"udp_host": "198.51.100.250", "udp_port": 20777, "raw_capture_enabled": True},
            )
            self.assertEqual(r_foreign.status_code, 409)
            db = sm()
            try:
                self.assertIsNone(db.query(ListenerSettings).filter_by(id=1).first())
            finally:
                db.close()

            # Valid save + start listener
            new_port = _pick_free_udp_port()
            r_put = client.request(
                "PUT",
                "/api/listener/settings",
                {
                    "udp_host": "127.0.0.1",
                    "udp_port": new_port,
                    "allowed_sender_ip": "127.0.0.1",
                    "display_host_ip": "198.51.100.5",
                    "raw_capture_enabled": False,
                    "start_listener": True,
                },
            )
            self.assertEqual(r_put.status_code, 200)
            saved = r_put.json()
            self.assertEqual(saved["source"], "database")
            self.assertEqual(saved["udp_host"], "127.0.0.1")
            self.assertEqual(saved["udp_port"], new_port)
            self.assertEqual(saved["allowed_sender_ip"], "127.0.0.1")
            self.assertEqual(saved["recommended_game_ip"], "198.51.100.5")
            self.assertFalse(saved["raw_capture_enabled"])
            self.assertTrue(saved["listener_running"])

            # Simulate server restart into a fresh listener instance
            restarted = DirectTelemetryListener(host="0.0.0.0", port=20777, raw_capture_enabled=True)
            db = sm()
            try:
                main_module.apply_persisted_listener_settings(db, target_listener=restarted)
            finally:
                db.close()
            self.assertEqual(restarted.host, "127.0.0.1")
            self.assertEqual(restarted.port, new_port)
            self.assertEqual(restarted.allowed_sender_ip, "127.0.0.1")
            self.assertFalse(restarted.raw_writer.enabled)

            # Demo mode masks IPs and blocks writes
            os.environ["F1_DEMO_MODE"] = "1"
            r_demo = client.request("GET", "/api/listener/settings")
            self.assertEqual(r_demo.status_code, 200)
            demo_body = r_demo.json()
            self.assertTrue(demo_body["demo_mode"])
            self.assertIsNone(demo_body["detected_lan_ip"])
            self.assertEqual(demo_body["local_ips"], [])
            self.assertIsNone(demo_body["recommended_game_ip"])
            self.assertEqual(
                client.request(
                    "PUT",
                    "/api/listener/settings",
                    {"udp_host": "127.0.0.1", "udp_port": new_port, "raw_capture_enabled": True},
                ).status_code,
                403,
            )
            os.environ.pop("F1_DEMO_MODE", None)

            # Stop listener and reset back to env defaults (using isolated F1_UDP_PORT to avoid host port collision)
            isolated_listener.stop()
            default_port = _pick_free_udp_port()
            prev_udp_host = os.environ.get("F1_UDP_HOST")
            prev_udp_port = os.environ.get("F1_UDP_PORT")
            os.environ["F1_UDP_HOST"] = "127.0.0.1"
            os.environ["F1_UDP_PORT"] = str(default_port)
            try:
                r_reset = client.request("POST", "/api/listener/settings/reset")
                self.assertEqual(r_reset.status_code, 200)
                reset_body = r_reset.json()
                self.assertEqual(reset_body["source"], "default")
                self.assertEqual(reset_body["udp_port"], default_port)
                self.assertIsNone(reset_body["allowed_sender_ip"])
                self.assertIsNone(reset_body["display_host_ip"])
            finally:
                if prev_udp_host is None:
                    os.environ.pop("F1_UDP_HOST", None)
                else:
                    os.environ["F1_UDP_HOST"] = prev_udp_host
                if prev_udp_port is None:
                    os.environ.pop("F1_UDP_PORT", None)
                else:
                    os.environ["F1_UDP_PORT"] = prev_udp_port
        finally:
            isolated_listener.stop()
            main_module.listener = prev_listener
            if prev_override is None:
                main_module.app.dependency_overrides.pop(get_db, None)
            else:
                main_module.app.dependency_overrides[get_db] = prev_override
            if prev_demo is None:
                os.environ.pop("F1_DEMO_MODE", None)
            else:
                os.environ["F1_DEMO_MODE"] = prev_demo
            if prev_disabled is None:
                os.environ.pop("F1_DISABLE_LISTENER", None)
            else:
                os.environ["F1_DISABLE_LISTENER"] = prev_disabled
            eng.dispose()
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
