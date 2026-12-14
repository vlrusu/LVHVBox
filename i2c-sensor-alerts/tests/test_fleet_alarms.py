"""Run the real environmental alert loop against in-memory sensor and PSU replies."""

import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / 'i2c-sensor-alerts' / 'i2c-sensor-alerts.py'
TARGETS = [(f'mu2e-trk-psu{index}.fnal.gov', 12000) for index in range(18)]


def reading(sequence, **overrides):
    values = {'temperature_c': 27.0, 'humidity_rh': 40.0, 'dew_point_c': 12.0}
    values.update(overrides)
    return {'hostname': 'mu2e-trk-psu13', 'sensor_type': 'bme680', 'status': 'ok',
            'last_sample': {'timestamp_utc': f'synthetic-{sequence}', 'values': values}}


class FakeSocket(io.BytesIO):
    def __init__(self, reply):
        super().__init__(reply)
        self.sent = []

    def sendall(self, payload):
        self.sent.append(payload)

    def settimeout(self, timeout):
        pass

    recv = io.BytesIO.read


class FleetAlarmTests(unittest.TestCase):
    def run_polls(self, polls, *, dry_run=False, failure=None):
        notifier = SimpleNamespace(post=Mock())
        with patch.dict(os.environ, {
            'I2C_SENSOR_ALERTS_PUSHOVER_USER_KEY': 'fake-recipient',
            'I2C_SENSOR_ALERTS_PUSHOVER_API_TOKEN': 'fake-token',
            'I2C_SENSOR_ALERTS_LVHV_COMMANDS_PATH': str(ROOT / 'commands.h'),
        }, clear=True), patch.dict(sys.modules, requests=notifier):
            spec = importlib.util.spec_from_file_location('synthetic_alerts', SERVICE)
            alerts = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(alerts)

        poll = 0
        attempts = [[] for _ in polls]
        sockets = []
        magic = ('C', tuple(bytes((byte,)) for byte in alerts.protocol.MAGIC))

        def fetch(url, timeout):
            self.assertEqual(url, 'http://127.0.0.1:12003/health')
            sample = polls[poll]
            if isinstance(sample, Exception):
                raise sample
            return io.BytesIO(json.dumps(sample).encode())

        def connect(address, timeout):
            attempts[poll].append(address)
            error_or_status = failure(poll, address) if failure else 0
            if isinstance(error_or_status, Exception):
                raise error_or_status
            reply = alerts.protocol.encode_message([magic, ('I', (error_or_status,))])
            connection = FakeSocket(reply)
            sockets.append(connection)
            return connection

        def sleep(seconds):
            nonlocal poll
            self.assertEqual(seconds, 30)
            poll += 1
            alerts.running = poll < len(polls)

        alerts.urlopen = fetch
        alerts.time = SimpleNamespace(time=lambda: 100_000 + 30 * poll, sleep=sleep)
        alerts.parse_args = lambda: SimpleNamespace(dry_run=dry_run)
        alerts.configure_logging = Mock()
        alerts.signal = SimpleNamespace(SIGINT=2, SIGTERM=15, signal=Mock())
        unexpected_socket = Mock(side_effect=AssertionError('Real sockets are forbidden'))
        with patch.object(socket, 'create_connection', side_effect=connect), \
                patch.object(socket, 'socket', unexpected_socket), self.assertLogs(level='INFO') as logs:
            self.assertEqual(alerts.main(), 0)
        unexpected_socket.assert_not_called()
        self.assertEqual(poll, len(polls))
        self.assertNotIn('unexpected alert loop error', '\n'.join(logs.output))

        codes = alerts.FleetPowerOffClient(ROOT / 'commands.h').command_codes
        request = alerts.protocol.encode_request(codes['COMMAND_powerOff'], codes['TYPE_lv'], 6)
        for connection in sockets:
            self.assertEqual(connection.sent, [request])
            self.assertTrue(connection.closed)
        return attempts, notifier.post.call_args_list, '\n'.join(logs.output)

    def test_psu13_temperature_trip_reaches_the_whole_fleet_with_no_suffix_setting(self):
        temperatures = [28.0, 28.11, 28.32, 28.38, 28.43, 27.9, 28.1]
        attempts, notices, logs = self.run_polls([
            reading(index, temperature_c=value) for index, value in enumerate(temperatures)
        ])
        self.assertEqual(attempts, [[], [], [], TARGETS, TARGETS, [], []])
        self.assertEqual(len(notices), 1)
        self.assertIn('TEMP HIGH', notices[0].kwargs['data']['title'])
        self.assertIn('cleared shutdown latch key=temp_high', logs)

    def test_humidity_and_dew_point_boundaries_recovery_and_rearming(self):
        cases = (
            ('humidity_rh', 60.0, 60.1, 'humid_high', 'HUMIDITY HIGH'),
            ('dew_point_c', 12.99, 13.0, 'dew_approach', 'DEW POINT APPROACHING LIMIT'),
        )
        for field, safe, unsafe, key, title in cases:
            with self.subTest(alarm=key):
                values = [unsafe, unsafe, safe, unsafe, unsafe, unsafe, safe, unsafe, unsafe, unsafe]
                attempts, notices, logs = self.run_polls([
                    reading(index, **{field: value}) for index, value in enumerate(values)
                ])
                self.assertEqual(attempts, [[], [], [], [], [], TARGETS, [], [], [], TARGETS])
                self.assertEqual(len(notices), 1)
                self.assertIn(title, notices[0].kwargs['data']['title'])
                self.assertIn(f'cleared shutdown latch key={key}', logs)

    def test_stale_missing_and_failed_sensor_reads_trigger_no_data_and_recover(self):
        first, recovered = reading(0), reading(7)
        cases = {
            'repeated timestamp': (first, recovered),
            'offline': ({'status': 'offline'},) * 2,
            'missing timestamp': ({'status': 'ok'},) * 2,
            'HTTP timeout': (TimeoutError('simulated timeout'),) * 2,
        }
        for scenario, (first_fault, second_fault) in cases.items():
            with self.subTest(scenario=scenario):
                polls = [first] + [first_fault] * 6 + [recovered] + [second_fault] * 5
                attempts, notices, logs = self.run_polls(polls)
                self.assertEqual(attempts, [[], [], [], [], [], TARGETS, TARGETS, [], [], [], [], [], TARGETS])
                self.assertEqual(len(notices), 2)
                self.assertTrue(all('I2C SENSOR NO DATA' in call.kwargs['data']['title'] for call in notices))
                self.assertIn('cleared shutdown latch key=no_data', logs)

    def test_dry_run_evaluates_every_alarm_without_connecting_or_notifying(self):
        polls = [reading(i, temperature_c=28.5, humidity_rh=61.0, dew_point_c=13.0) for i in range(3)]
        attempts, notices, logs = self.run_polls(polls + [{'status': 'offline'}] * 5, dry_run=True)
        self.assertEqual(attempts, [[] for _ in range(8)])
        self.assertEqual(notices, [])
        for condition in ('temp_high', 'humid_high', 'dew_approach', 'no_data'):
            self.assertIn(f'set shutdown latch key={condition}', logs)
        for host, _ in TARGETS:
            self.assertEqual(logs.count(f'dry-run: would issue powerOff to host={host} '), 4)

    def test_psu13_only_success_is_logged_as_partial_and_retried_next_poll(self):
        def unavailable_peers(poll, address):
            if poll == 2 and address != TARGETS[13]:
                return socket.gaierror(socket.EAI_NONAME, 'synthetic DNS failure')
            return 0

        attempts, notices, logs = self.run_polls(
            [reading(i, temperature_c=28.38) for i in range(4)], failure=unavailable_peers)
        self.assertEqual(attempts, [[], [], TARGETS, TARGETS])
        self.assertEqual(len(notices), 1)
        self.assertEqual(logs.count('failed powerOff host='), 17)
        self.assertEqual(logs.count('global powerOff completed with failures'), 1)
        self.assertEqual(logs.count('global powerOff completed for all hosts'), 1)

    def test_timeout_and_rejected_reply_do_not_stop_delivery_to_later_hosts(self):
        failures = {TARGETS[0]: TimeoutError('synthetic connection timeout'), TARGETS[8]: -1}
        attempts, _, logs = self.run_polls(
            [reading(i, temperature_c=28.38) for i in range(3)],
            failure=lambda poll, address: failures.get(address, 0))
        self.assertEqual(attempts, [[], [], TARGETS])
        self.assertIn('failed powerOff host=mu2e-trk-psu0.fnal.gov', logs)
        self.assertIn('failed powerOff host=mu2e-trk-psu8.fnal.gov', logs)
        self.assertIn('issued powerOff to host=mu2e-trk-psu17.fnal.gov', logs)
        self.assertNotIn('global powerOff completed for all hosts', logs)
