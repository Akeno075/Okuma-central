import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from thinc.http_client import ThincBridgeClient, ThincBridgeError


class ThincClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = []
        cls.write_enabled = False
        cls.last_authorization = None

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code, payload):
                data = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                ThincClientTests.requests.append(("GET", self.path))
                ThincClientTests.last_authorization = self.headers.get("Authorization")
                if self.path == "/health":
                    self._send(200, {
                        "ok": True,
                        "read_only": not ThincClientTests.write_enabled,
                        "write_enabled": ThincClientTests.write_enabled,
                        "common_variable_count": 1000,
                    })
                elif self.path.startswith("/api/common-variable?"):
                    self._send(200, {"ok": True, "index": 500, "value": 1.25})
                elif self.path == "/api/common-variables":
                    self._send(200, {
                        "ok": True, "count": 2, "start_index": 1, "end_index": 2,
                        "variables": [{"index": 1, "value": 4}, {"index": 5, "value": 0}],
                    })
                else:
                    self._send(404, {"ok": False, "error": "No encontrado"})

            def do_POST(self):
                ThincClientTests.requests.append(("POST", self.path))
                ThincClientTests.last_authorization = self.headers.get("Authorization")
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                ThincClientTests.last_write_body = body
                self._send(200, {"ok": True, "verified": True, "verified_value": body["value"]})

            def log_message(self, *_args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.client = ThincBridgeClient("127.0.0.1", cls.server.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.requests.clear()
        type(self).write_enabled = False

    def test_individual_variable_read(self):
        result = self.client.read_variable(500)
        self.assertEqual(result["index"], 500)
        self.assertEqual(result["value"], 1.25)

    def test_write_is_blocked_when_bridge_reports_read_only(self):
        with self.assertRaises(ThincBridgeError) as caught:
            self.client.write_variable(5, 1, expected_old_value=0)
        self.assertIn("escritura sigue deshabilitada", str(caught.exception).lower())
        self.assertEqual([r[0] for r in self.requests], ["GET"])
        self.assertFalse(any(method == "POST" for method, _ in self.requests))

    def test_write_sends_compare_and_set_payload(self):
        type(self).write_enabled = True
        result = self.client.write_variable(500, 3.5, expected_old_value=1.25)
        self.assertTrue(result["verified"])
        self.assertEqual(type(self).last_write_body, {
            "index": 500,
            "value": 3.5,
            "expected_old_value": 1.25,
            "confirm": True,
        })

    def test_index_range_is_validated(self):
        with self.assertRaises(ValueError):
            self.client.read_variable(1001)

    def test_non_finite_expected_value_is_rejected(self):
        type(self).write_enabled = True
        with self.assertRaises(ValueError):
            self.client.write_variable(5, 2, expected_old_value=float("nan"))

    def test_api_token_is_sent_as_bearer_authorization(self):
        client = ThincBridgeClient("127.0.0.1", self.server.server_port, api_token="test-secret-token")
        client.health()
        self.assertEqual(type(self).last_authorization, "Bearer test-secret-token")


if __name__ == "__main__":
    unittest.main()
