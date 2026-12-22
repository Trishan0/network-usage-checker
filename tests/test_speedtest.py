import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from netusage import db as database, speedtest


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    status = 200
    moved = []  # one entry per request; appending is safe across threads

    def log_message(self, *args):
        pass

    def reply(self, body):
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        size = int(self.path.split("=")[1])
        self.moved.append(size)
        self.reply(bytes(size))

    def do_POST(self):
        self.moved.append(len(self.rfile.read(int(self.headers["Content-Length"]))))
        self.reply(b"")


class SpeedtestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "t.db"
        self.db = database.connect(self.path)
        self.handler = type("H", (Fake,), {"moved": []})
        server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.test = speedtest.Speedtest(f"http://127.0.0.1:{server.server_address[1]}")
        self.test.down_cap, self.test.down_request = 3_000_000, 1_000_000
        self.test.up_cap, self.test.up_request = 1_000_000, 250_000

    def finish(self):
        for _ in range(200):
            if not self.test.running:
                return speedtest.results(self.db)
            time.sleep(0.02)
        self.fail("the test never finished")

    def test_stays_within_the_byte_caps_and_saves_a_result(self):
        self.test.start(self.path, lambda: "a")
        [result] = self.finish()
        self.assertEqual((result["used"], sum(self.handler.moved)), (4_000_000, 4_000_000))
        self.assertGreater(result["down"], 0)
        self.assertGreater(result["up"], 0)

    def test_server_error_is_reported(self):
        self.handler.status = 429
        with self.assertLogs(level="WARNING"):
            self.test.start(self.path, lambda: "a")
            self.assertEqual(self.finish(), [])
        self.assertIn("429", self.test.error)

    def test_refuses_a_second_run_and_no_network(self):
        with self.assertRaises(ValueError):
            self.test.start(self.path, lambda: None)
        self.test.running = True
        with self.assertRaises(ValueError):
            self.test.start(self.path, lambda: "a")

    def test_result_is_discarded_if_the_network_changes(self):
        seen = iter(["a", "b"])
        with self.assertLogs(level="WARNING"):
            self.test.start(self.path, lambda: next(seen))
            self.assertEqual(self.finish(), [])
        self.assertIn("changed", self.test.error)
