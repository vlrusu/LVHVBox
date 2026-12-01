"""Policy and real raw reset dispatch with fake transport; no hardware IO."""
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

CLIENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLIENT))
from TripResetGuards import load_trip_reset_guards, require_trip_reset_allowed


class ConfiguredTripGuardTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'trip-reset-guards.json'
        self.rule = dict(psu='psu4', channels=[7], label='test panel', reason='Keep tripped')
        self.write([self.rule])
        tree = ast.parse((CLIENT/'PowerSupplyServerConnection.py').read_text())
        nodes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
        self.transport = Mock()
        namespace = dict(os=os, threading=threading, load_trip_reset_guards=load_trip_reset_guards,
                         require_trip_reset_allowed=require_trip_reset_allowed,
                         MessagingConnection=self.transport, WireAnalogDigitalConversion=Mock())
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'client', 'exec'), namespace)
        self.kind = namespace['PowerSupplyServerConnection']
        self.power = object.__new__(self.kind)
        self.power.trip_reset_guards_path = self.path
        self.power.psu_label, self.power.host = 'psu4', 'localhost'
        self.power.connection = Mock()
        self.power.connection.recv_message.return_value = [(0,)]
        self.power.specials = dict(COMMAND_reset_trip=1, COMMAND_trip_status=2, TYPE_pico=3)
        self.power.types = dict(reset_trip='pico', trip_status='pico')

    def write(self, rules):
        self.path.write_text(json.dumps(dict(schema_version=1, blocked=rules)))

    def test_configured_rule_blocks_public_and_raw_dispatch_before_transport(self):
        for label in ('psu4', 'PSU4', 'mu2e-trk-psu4.fnal.gov'):
            self.power.psu_label = label
            for channel in (7, '7', '07'):
                for call in (self.power.ResetTripStatus,
                             lambda c:self.power.WriteRead('reset_trip', c)):
                    with self.assertRaisesRegex(PermissionError, 'test panel'):
                        call(channel)
        self.power.connection.send_request.assert_not_called()

    def test_other_channels_and_monitoring_still_dispatch(self):
        self.power.ResetTripStatus(6)
        self.assertEqual(self.power.QueryTripStatus(7), 0)
        self.assertEqual(self.power.connection.send_request.call_count, 2)

    def test_direct_hostname_is_checked_despite_alias_label(self):
        self.power.psu_label, self.power.host = 'alias', 'mu2e-trk-psu4.fnal.gov'
        with self.assertRaises(PermissionError):self.power.ResetTripStatus(7)
        self.power.connection.send_request.assert_not_called()

    def test_unknown_or_conflicting_psu_is_blocked(self):
        for label, host in [('alias','localhost'), ('psu3','psu4')]:
            self.power.psu_label, self.power.host = label, host
            with self.assertRaises(PermissionError):self.power.ResetTripStatus(0)
        self.power.connection.send_request.assert_not_called()

    def test_missing_or_malformed_policy_fails_closed_on_each_dispatch(self):
        for text in (None, '{bad json', '{"schema_version":1,"blocked":"invalid"}'):
            if text is None:self.path.unlink()
            else:self.path.write_text(text)
            with self.assertRaises(PermissionError):self.power.ResetTripStatus(0)
        self.power.connection.send_request.assert_not_called()

    def test_policy_changes_are_read_before_the_next_raw_reset(self):
        self.write([]);self.power.ResetTripStatus(7)
        self.power.connection.reset_mock();self.write([self.rule])
        with self.assertRaises(PermissionError):self.power.WriteRead('reset_trip', 7)
        self.power.connection.send_request.assert_not_called()

    def test_invalid_duplicate_or_unknown_schema_rejected(self):
        for policy in [dict(schema_version=2,blocked=[]),
                       dict(schema_version=1,blocked=[self.rule,self.rule]),
                       dict(schema_version=1,blocked=[dict(self.rule,channels=[12])]),
                       dict(schema_version=1,blocked=[],unexpected=True)]:
            self.path.write_text(json.dumps(policy))
            with self.assertRaises(ValueError):load_trip_reset_guards(self.path)

    def test_invalid_channel_is_rejected_before_transport(self):
        for channel in (None, True, 7.5, -1, 12, 'nan'):
            with self.assertRaises(PermissionError):self.power.ResetTripStatus(channel)
        self.power.connection.send_request.assert_not_called()

    def test_constructor_checks_explicit_policy_before_connecting(self):
        with self.assertRaises(FileNotFoundError):
            self.kind('localhost',12000,trip_reset_guards=str(self.path)+'-missing')
        self.transport.assert_not_called()

    def test_constructor_default_resolves_policy_beside_header(self):
        power = self.kind('psu2',12000,header=str(CLIENT.parent/'commands.h'))
        self.assertEqual(Path(power.trip_reset_guards_path),CLIENT.parent/'trip-reset-guards.json')
        with self.assertRaisesRegex(PermissionError,'MN115'):power.ResetTripStatus(3)
        self.transport.return_value.send_request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
