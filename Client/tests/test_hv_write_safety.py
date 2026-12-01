"""Real Python ramp helpers with fake IO; no calibration imports or hardware."""
import ast
import math
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / 'common'))
from lvhv_protocol_generated import HV_DAC_MAX


class HVWriteSafetyTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / 'PowerSupplyServerConnection.py'
        tree = ast.parse(path.read_text())
        namespace = dict(math=math, time=time, MAXDACALLOWED=HV_DAC_MAX)
        classes = ast.Module(body=[node for node in tree.body if isinstance(node, ast.ClassDef)], type_ignores=[])
        exec(compile(classes, str(path), 'exec'), namespace)
        self.power = object.__new__(namespace['PowerSupplyServerConnection'])
        self.power.WriteRead = Mock(return_value=[(0,)])
        self.power._log_dac_value = Mock()

    def test_invalid_dac_values_are_rejected_before_logging_or_sending(self):
        for value in (-1, .5, 15000.25, HV_DAC_MAX + 1, float('nan'), float('inf'), -float('inf')):
            with self.subTest(value=value):
                self.assertIsNone(self.power._set_hv_by_dac(0, value))
        self.power.WriteRead.assert_not_called()
        self.power._log_dac_value.assert_not_called()

    def test_zero_and_existing_upper_limit_still_send(self):
        for value in (0, float(HV_DAC_MAX)):
            self.assertEqual(self.power._set_hv_by_dac(11, value), [(0,)])
        self.assertEqual(self.power.WriteRead.call_count, 2)
        self.power.WriteRead.assert_called_with('set_hv_by_dac', 11, float(HV_DAC_MAX))

    def test_failed_dac_ack_aborts_real_stepping_without_retry(self):
        self.power.GetHVLock = Mock(return_value=False)
        self.power.QueryLastHVSetting = Mock(return_value=100)
        self.power.QueryTripStatus = Mock(return_value=0)
        self.power.QueryWireVoltage = Mock(return_value=10)
        self.power.WriteRead.return_value = [(-1,)]
        with patch.object(time, 'sleep') as sleep:
            with self.assertRaisesRegex(RuntimeError, 'without retry'):
                self.power._take_dac_steps(0, 50, 3, 0)
        self.power.WriteRead.assert_called_once_with('set_hv_by_dac', 0, 150)
        sleep.assert_not_called()
        self.power.QueryWireVoltage.assert_not_called()

    def prepare_ramp(self, dac=100, voltage=10, trips=()):
        self.power.GetHVLock = Mock(return_value=False)
        self.power.QueryLastHVSetting = Mock(return_value=dac)
        self.power.QueryWireVoltage = Mock(return_value=voltage)
        self.power.QueryTripStatus = Mock(side_effect=trips)

    def test_trip_reason_survives_every_ramp_stage(self):
        # Trip checks occur in the outer ramp, voltage walk and DAC-step loop.
        # Exercise fine, medium and coarse ramps through the public API.
        for target in (15, 50, 200):
            for checks_before_trip in range(3):
                with self.subTest(target=target, checks=checks_before_trip):
                    self.prepare_ramp(trips=[0] * checks_before_trip + [1])
                    self.power.WriteRead.reset_mock()
                    result = self.power.SetWireVoltage(9, target)
                    self.assertEqual(result, 'trip status set')
                    self.power.WriteRead.assert_not_called()

    def test_trip_after_a_dac_write_stops_without_further_writes(self):
        self.prepare_ramp(trips=[0, 0, 0, 1])
        with patch.object(time, 'sleep'):
            self.assertEqual(self.power.SetWireVoltage(9, 50), 'trip status set')
        self.power.WriteRead.assert_called_once_with('set_hv_by_dac', 9, 110)

    def test_real_dac_limit_keeps_its_own_reason(self):
        for target in (15, 50, 200):
            with self.subTest(target=target):
                self.prepare_ramp(dac=HV_DAC_MAX, trips=[0, 0, 0])
                self.power.WriteRead.reset_mock()
                self.assertEqual(self.power.SetWireVoltage(9, target), 'DAC limit exceeded')
                self.power.WriteRead.assert_not_called()

    def test_zero_target_still_writes_zero_if_trip_is_detected(self):
        for checks_before_trip in range(2):
            with self.subTest(checks=checks_before_trip):
                self.prepare_ramp(trips=[0] * checks_before_trip + [1])
                self.power.QueryLastHVSetting.side_effect = [100] * max(1, checks_before_trip) + [0]
                self.power.WriteRead.reset_mock()
                with patch.object(time, 'sleep'):
                    result = self.power.SetWireVoltage(9, 0)
                self.assertEqual(result, 'trip status set; DAC 0' if checks_before_trip == 0
                                 else 'stop @ DAC 0')
                self.power.WriteRead.assert_called_once_with('set_hv_by_dac', 9, 0)

    def test_trip_inside_dac_steps_still_zeros_dac_during_ramp_down(self):
        self.prepare_ramp(trips=[1])
        with patch.object(time, 'sleep'):
            self.assertEqual(self.power._take_dac_steps(9, -2, 1, 0, trip_zero=True), 10)
        self.power.WriteRead.assert_called_once_with('set_hv_by_dac', 9, 0)

    def test_successful_ramp_still_returns_success(self):
        self.prepare_ramp(voltage=15, trips=[0])
        self.assertTrue(self.power.SetWireVoltage(9, 15).startswith('stop @'))
        self.power.WriteRead.assert_not_called()

    def test_hv_lock_still_stops_without_writing(self):
        self.prepare_ramp()
        self.power.GetHVLock.return_value = True
        self.assertEqual(self.power.SetWireVoltage(9, 50), 'HV lock set')
        self.power.WriteRead.assert_not_called()


if __name__ == '__main__':
    unittest.main()
