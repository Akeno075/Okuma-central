import sys
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from mtconnect.parser import make_summary, parse_current, parse_probe
from mtconnect.client import current, probe

PROBE_XML = b'''<?xml version="1.0" encoding="UTF-8"?>
<MTConnectDevices xmlns="urn:mtconnect.org:MTConnectDevices:1.3">
  <Header creationTime="2026-11-18T12:00:00Z" sender="TEST_AGENT" instanceId="17" version="1.3.0.0" />
  <Devices><Device name="OKUMA.P300LA" uuid="machine-001">
    <Description manufacturer="OKUMA" serialNumber="12345">Lathe P300LA</Description>
    <Components><Controller name="controller" id="ctrl">
      <DataItems>
        <DataItem id="avail" name="avail" type="AVAILABILITY" category="EVENT" />
        <DataItem id="est" name="estop" type="EMERGENCY_STOP" category="EVENT" />
        <DataItem id="mode" name="fmode" type="FUNCTIONAL_MODE" category="EVENT" />
        <DataItem id="pmode" name="pmode" type="PROGRAM_MODE" category="EVENT" />
        <DataItem id="speed" name="S1speed" type="ROTARY_VELOCITY" category="SAMPLE" units="REVOLUTION/MINUTE" />
        <DataItem id="alarm" name="alarm_state" type="SYSTEM" category="CONDITION" />
      </DataItems>
    </Controller></Components>
  </Device></Devices>
</MTConnectDevices>'''

CURRENT_XML = b'''<?xml version="1.0" encoding="UTF-8"?>
<MTConnectStreams xmlns="urn:mtconnect.org:MTConnectStreams:1.3">
  <Header creationTime="2026-11-18T12:00:02Z" sender="TEST_AGENT" instanceId="17" version="1.3.0.0" />
  <Streams><DeviceStream name="OKUMA.P300LA" uuid="machine-001">
    <ComponentStream component="Controller" name="controller">
      <Events>
        <Availability dataItemId="avail" timestamp="2026-11-18T12:00:01Z" sequence="1">AVAILABLE</Availability>
        <EmergencyStop dataItemId="est" timestamp="2026-11-18T12:00:01Z" sequence="2">ARMED</EmergencyStop>
        <FunctionalMode dataItemId="mode" timestamp="2026-11-18T12:00:01Z" sequence="3">PRODUCTION</FunctionalMode>
        <ProgramMode dataItemId="pmode" timestamp="2026-11-18T12:00:01Z" sequence="6">AUTOMATIC</ProgramMode>
      </Events>
      <Samples><RotaryVelocity dataItemId="speed" timestamp="2026-11-18T12:00:02Z" sequence="4">1200</RotaryVelocity></Samples>
      <Condition>
        <Fault dataItemId="alarm" timestamp="2026-11-18T12:00:02Z" sequence="5" nativeCode="E123">
          <Code>123</Code><Message>Test alarm</Message>
        </Fault>
      </Condition>
    </ComponentStream>
  </DeviceStream></Streams>
</MTConnectStreams>'''


class ParserTests(unittest.TestCase):
    def test_probe_extracts_device_and_data_items(self):
        result = parse_probe(PROBE_XML)
        self.assertEqual(result["device_name"], "OKUMA.P300LA")
        self.assertEqual(result["manufacturer"], "OKUMA")
        self.assertEqual(result["serial_number"], "12345")
        self.assertEqual(len(result["items"]), 6)

    def test_probe_rejects_unknown_case_sensitive_device(self):
        with self.assertRaisesRegex(RuntimeError, "no aparece"):
            parse_probe(PROBE_XML, requested_device="okuma.p300la")

    def test_current_extracts_only_data_item_observations(self):
        metadata = parse_probe(PROBE_XML)
        result = parse_current(CURRENT_XML, metadata["items"], "OKUMA.P300LA")
        self.assertEqual(len(result["observations"]), 6)
        names = [row["name"] for row in result["observations"]]
        self.assertIn("S1speed", names)
        self.assertNotIn("Message", names)
        condition = next(row for row in result["observations"] if row["id"] == "alarm")
        self.assertIn("Test alarm", condition["details"])
        self.assertIn("Code=123", condition["details"])

    def test_current_rejects_different_device(self):
        metadata = parse_probe(PROBE_XML)
        with self.assertRaisesRegex(RuntimeError, "no devolvió un DeviceStream"):
            parse_current(CURRENT_XML, metadata["items"], "OKUMA.P500")

    def test_summary_uses_data_item_names(self):
        metadata = parse_probe(PROBE_XML)
        result = parse_current(CURRENT_XML, metadata["items"], "OKUMA.P300LA")
        summary = dict(make_summary(result["observations"]))
        self.assertEqual(summary["Disponibilidad"], "AVAILABLE")
        self.assertEqual(summary["Modo de operación"], "PRODUCTION")
        self.assertEqual(summary["Modo CNC"], "AUTOMATIC")
        self.assertEqual(summary["Velocidad husillo 1"], "1200 REVOLUTION/MINUTE")

    def test_wrong_root_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Se esperaba MTConnectDevices"):
            parse_probe(b"<HTML><body>not MTConnect</body></HTML>")

    def test_malformed_xml_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "XML válido"):
            parse_probe(b"<MTConnectDevices>")


class ClientIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path in ("/probe", "/OKUMA.P300LA/probe"):
                    body = PROBE_XML
                elif self.path in ("/current", "/OKUMA.P300LA/current"):
                    body = CURRENT_XML
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def test_probe_and_current_over_http(self):
        metadata = probe(self.base_url)
        self.assertEqual(metadata["device_name"], "OKUMA.P300LA")
        # Sin pasar metadata: current() debe consultar /probe primero para
        # recuperar nombres, unidades y categorías de los DataItems.
        data = current(self.base_url)
        self.assertEqual(data["device_name"], "OKUMA.P300LA")
        self.assertEqual(len(data["observations"]), 6)
        speed = next(row for row in data["observations"] if row["id"] == "speed")
        self.assertEqual(speed["units"], "REVOLUTION/MINUTE")


if __name__ == "__main__":
    unittest.main(verbosity=2)
