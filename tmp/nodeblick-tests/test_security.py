"""Regression tests for the private-LAN HTTP, RPC and update boundaries.

Run with python3 nodeblick-tests/test_security.py from tmp/ in the repository.
All requests target ephemeral loopback sockets. No real Nodeblick service,
RPC credentials, database or system files are used.
"""
import base64
import fcntl
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "nodeblick"
sys.path.insert(0, str(APP))

import dashboard
from dashboard import Core, DashboardServer, Handler, State
from extra import RPCError, load_json, number, read_limited
from historydb import HistoryDB


class HttpSecurityTests(unittest.TestCase):
    def setUp(self):
        self.server = DashboardServer(
            ("127.0.0.1", 0), Handler, allowed_hosts=("bc2.local",)
        )
        self.server.index = (APP / "index.html").read_bytes()
        self.server.state = State(None)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, headers=None, method="GET"):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=3
        )
        try:
            connection.request(method, path, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_hash_csp_and_alias(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        script = re.search(rb"<script>(.*?)</script>", body, re.DOTALL).group(1)
        digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
        csp = headers["Content-Security-Policy"]
        script_src = next(part for part in csp.split(";") if "script-src" in part)
        self.assertIn(f"'sha256-{digest}'", script_src)
        self.assertNotIn("unsafe-inline", script_src)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertNotIn("Python", headers["Server"])
        self.assertEqual(self.request("/", {"Host": "bc2.local"})[0], 200)

    def test_browser_origin_and_host(self):
        self.assertEqual(self.request("/api/status", {"Host": "foreign.invalid"})[0], 403)
        self.assertEqual(self.request("/api/status", {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.request("/api/status", {"Sec-Fetch-Site": "same-origin"})[0], 200)
        self.assertEqual(self.request("/", {"Sec-Fetch-Site": "cross-site"})[0], 200)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        try:
            connection.putrequest("GET", "/api/status", skip_host=True)
            connection.putheader("Host", "127.0.0.1")
            connection.putheader("Host", "foreign.invalid")
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 403)
        finally:
            connection.close()

    def test_invalid_queries_and_read_only_api(self):
        for query in (
            "range=1y&range=24h", "range=", "unknown=x",
            "metric=transactions%3BDELETE%20FROM%20samples",
            "session=9999999999999999999999999", "smooth=1",
            "&".join(f"a{i}=1" for i in range(10)),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.request("/api/history?" + query)[0], 400)
        self.assertEqual(self.request("/api/history?range=24h&metric=transactions")[0], 200)
        self.assertEqual(self.request("/" + "x" * 2048)[0], 414)
        self.assertEqual(self.request("/../../etc/nodeblick.env")[0], 404)
        self.assertGreaterEqual(self.request("/api/status", method="POST")[0], 400)

    def test_history_overload_does_not_block_status(self):
        for _ in range(dashboard.MAX_HISTORY_WORKERS):
            self.assertTrue(self.server.history_workers.acquire(blocking=False))
        try:
            self.assertEqual(self.request("/api/history")[0], 503)
            self.assertEqual(self.request("/api/status")[0], 200)
        finally:
            for _ in range(dashboard.MAX_HISTORY_WORKERS):
                self.server.history_workers.release()


class WorkerLimitTests(unittest.TestCase):
    def test_idle_client_times_out_and_slot_is_released(self):
        with patch("dashboard.HTTP_TIMEOUT", 0.6):
            server = DashboardServer(("127.0.0.1", 0), Handler, max_workers=1)
            server.state = State(None)
            server.index = b"test"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            idle = socket.create_connection(server.server_address, timeout=2)
            try:
                # The connection deliberately sends no request headers.
                deadline = time.monotonic() + 0.4
                while time.monotonic() < deadline:
                    if not server.workers.acquire(blocking=False):
                        break
                    server.workers.release()
                    time.sleep(0.01)
                else:
                    self.fail("idle connection did not occupy a worker")
                connection = http.client.HTTPConnection(*server.server_address, timeout=2)
                try:
                    connection.request("GET", "/")
                    self.assertEqual(connection.getresponse().status, 503)
                finally:
                    connection.close()
                self.assertEqual(idle.recv(1), b"")
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if server.workers.acquire(blocking=False):
                        server.workers.release()
                        break
                    time.sleep(0.01)
                else:
                    self.fail("timed-out connection did not release its worker")
                connection = http.client.HTTPConnection(*server.server_address, timeout=2)
                try:
                    connection.request("GET", "/")
                    self.assertEqual(connection.getresponse().status, 200)
                finally:
                    connection.close()
            finally:
                idle.close()
                server.shutdown()
                server.server_close()


class UpstreamAndDatabaseTests(unittest.TestCase):
    def test_strict_json_and_size_limits(self):
        for payload in (b"NaN", b"Infinity", b"1e9999", b'{"value": -Infinity}', b'{"id": 1, "id": 2}'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                load_json(payload)
        self.assertIsNone(number(10**1000))
        with self.assertRaises(RPCError):
            read_limited(io.BytesIO(b"x" * 11), 10)

    def test_malformed_rpc_snapshot_recovers(self):
        core = Core("127.0.0.1", 8332, "test", "synthetic-secret")
        state = State(core)
        methods = list(dashboard.METHODS) + [f"fee{target}" for target in dashboard.TARGETS]
        valid = [
            {"id": method, "result": {"blocks": 42, "initialblockdownload": False}
             if method == "getblockchaininfo" else {}}
            for method in methods
        ]

        def poll(response_data):
            response = io.BytesIO(response_data)
            response.status = 200
            with patch("dashboard.http.client.HTTPConnection") as constructor:
                constructor.return_value.getresponse.return_value = response
                state.poll()

        poll(json.dumps(valid).encode())
        self.assertTrue(state.connected())
        for data in ([None], valid + [valid[0]], {"id": "invalid"}):
            poll(json.dumps(data).encode())
            self.assertFalse(state.connected())
            self.assertEqual(state.response()["snapshot"]["chain"]["height"], 42)
            self.assertNotIn("synthetic-secret", json.dumps(state.response()))
        poll(json.dumps(valid).encode())
        self.assertTrue(state.connected())
        state.last_success -= dashboard.STATUS_STALE_AFTER + 1
        self.assertFalse(state.connected())

    def test_read_only_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as directory:
            database = HistoryDB(Path(directory) / "history.sqlite3")
            now = int(time.time())
            for index in range(5):
                database.write({"ts": now-index*15, "transactions": index})
            database.write({"ts": now-90, "transactions": "invalid", "difficulty": float("inf")})
            database.write({"ts": now-105, "transactions": 10**80})
            self.assertIsNone(database.error)
            with patch("historydb.READ_BATCH", 2):
                result = database.query("1h", "transactions")
                self.assertEqual([point["value"] for point in result["points"]], [4, 3, 2, 1, 0])
            with database.connect() as connection, self.assertRaises(sqlite3.OperationalError):
                connection.execute("DELETE FROM samples")


@unittest.skipUnless(shutil.which("flock"), "requires util-linux flock")
class UpdateRollbackTests(unittest.TestCase):
    def test_failed_restart_restores_files(self):
        # Adapt production paths/root guard ONLY in this isolated test copy.
        # The real script never accepts alternate production paths.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app, source, data, bin_dir = [root / name for name in ("app", "source", "data", "bin")]
            for path in (app, source, data, bin_dir):
                path.mkdir()
            env_file = root / "nodeblick.env"
            env_file.write_text("test-only\n")
            db = data / "history.sqlite3"
            db.write_bytes(b"untouched database")
            names = ("dashboard.py", "historydb.py", "extra.py", "index.html")
            for name in names:
                if name.endswith(".py"):
                    (app / name).write_text("# previous\n")
                    (source / name).write_text("# updated\n")
                else:
                    (app / name).write_text('<div id="chart">old</div>')
                    (source / name).write_text('<div id="chart">new</div>')
            before = {name: (app / name).read_bytes() for name in names}
            script = (APP / "update.sh").read_text()
            script = script.replace("$EUID -ne 0", f"$EUID -ne {os.geteuid()}")
            script = script.replace('!= 0 ]];', f'!= {os.geteuid()} ]];')
            script = script.replace("/opt/nodeblick", str(app)).replace("/etc/nodeblick.env", str(env_file))
            script = script.replace("/var/lib/nodeblick", str(data))
            script = script.replace("install -d -o nodeblick -g nodeblick", "install -d")
            script = script.replace("sleep 2", "sleep 0")
            (source / "update.sh").write_text(script)
            systemctl = bin_dir / "systemctl"
            systemctl.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = restart ] && [ ! -e "$RESTART_MARKER" ]; then\n'
                '  touch "$RESTART_MARKER"; exit 1\n'
                'fi\nexit 0\n'
            )
            systemctl.chmod(0o755)
            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", RESTART_MARKER=str(root/"restart"))
            run = subprocess.run(
                ["bash", str(source / "update.sh")], env=env,
                capture_output=True, text=True, timeout=15
            )
            self.assertNotEqual(run.returncode, 0, run.stdout)
            self.assertEqual({name: (app / name).read_bytes() for name in names}, before)
            self.assertEqual(env_file.read_text(), "test-only\n")
            self.assertEqual(db.read_bytes(), b"untouched database")
            self.assertFalse(list(app.glob(".stage.*")))
            self.assertIn("wiederhergestellt", run.stderr)
            # Second run has a successful service restart.
            run = subprocess.run(
                ["bash", str(source / "update.sh")], env=env,
                capture_output=True, text=True, timeout=15
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual({name: (app/name).read_bytes() for name in names},
                             {name: (source/name).read_bytes() for name in names})
            updated = {name: (app/name).read_bytes() for name in names}
            # A second updater cannot replace files while the lock is held.
            with (app / ".update.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                run = subprocess.run(
                    ["bash", str(source / "update.sh")], env=env,
                    capture_output=True, text=True, timeout=15
                )
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("anderes Nodeblick-Update", run.stderr)
            # Interrupt immediately after the first real move. All four files
            # must be restored to the last successfully deployed revision.
            (source / "dashboard.py").write_text("# interrupted revision\n")
            real_mv = shutil.which("mv")
            mv = bin_dir / "mv"
            mv.write_text(
                '#!/bin/sh\n'
                f'"{real_mv}" "$@" || exit $?\n'
                'kill -TERM "$PPID"\n'
            )
            mv.chmod(0o755)
            run = subprocess.run(
                ["bash", str(source / "update.sh")], env=env,
                capture_output=True, text=True, timeout=15
            )
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("wiederhergestellt", run.stderr)
            self.assertEqual({name: (app/name).read_bytes() for name in names}, updated)
            self.assertEqual(db.read_bytes(), b"untouched database")
            self.assertEqual(env_file.read_text(), "test-only\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
