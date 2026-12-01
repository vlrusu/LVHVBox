# Ed Callaghan
# Abstract out details of communicating with lvhv server
# October 2024

import os.path
import math
import threading
import time
from MessagingConnection import MessagingConnection
from WireAnalogDigitalConversion import WireAnalogDigitalConversion
from lvhv_protocol_generated import HV_DAC_MAX
from TripResetGuards import load_trip_reset_guards, require_trip_reset_allowed

MAXDACALLOWED = HV_DAC_MAX
DAC_LOG_PATH = '/tmp/lvhv-dac-values.log'

class HVRampTripped(RuntimeError):
    """Carry a detected trip out of nested ramp steps without losing its cause."""


class SharedValue:
    def __init__(self, value):
        self.value = value
        self.lock = threading.Lock()

    def Get(self):
        self.lock.acquire()
        rv = self.value
        self.lock.release()
        return rv

    def Set(self, value):
        self.lock.acquire()
        self.value = value
        self.lock.release()

class PowerSupplyServerConnection():
    def __init__(self, host, port, header='/etc/mu2e-tracker-lvhv-tools/commands.h', cpath=None, psu_label=None, trip_reset_guards=None):
        self.host = host
        self.port = port
        self.psu_label = psu_label if psu_label is not None else host
        self.header = header
        self.trip_reset_guards_path = os.path.abspath(os.path.expanduser(
            trip_reset_guards or os.path.join(os.path.dirname(os.path.abspath(header)), 'trip-reset-guards.json')))
        load_trip_reset_guards(self.trip_reset_guards_path)
        self.reestablish()

        self.specials = {}
        with open(header, 'r') as f:
            for line in f:
                line = line.strip()
                tokens = line.split()
                key = tokens[1]
                value = int(tokens[2])
                self.specials[key] = value
        self.types = {
                      'powerOn'      : 'lv',
                      'powerOff'     : 'lv',
                      'station_reset': 'lv',
                      'readMonV48'   : 'lv',
                      'readMonI48'   : 'lv',
                      'readMonV6'    : 'lv',
                      'readMonI6'    : 'lv',
                      'get_vhv'      : 'pico',
                      'get_ihv'      : 'pico',
                      'get_vhvs'     : 'pico',
                      'get_ihvs'     : 'pico',
                      'trip_status'  : 'pico',
                      'trip_currents': 'pico',
                      'reset_trip'   : 'pico',
                      'set_trip'     : 'pico',
                      'pcb_temp'     : 'pico',
                      'pico_current' : 'pico',
                      'query_hv_dac_cache': 'hv',
                      'current_burst': 'pico',
                     }

        self.specials['COMMAND_set_hv_by_dac'] = 344631823
        self.types['set_hv_by_dac'] = 'hv'
        self.MS_PER_NS = 1e-6

        keys = [str(i) for i in range(12)]
        path = cpath
        if path is None:
            cdir = os.path.dirname(header)
            path = os.path.join(cdir, 'measured-hv-dac-calibration.json')
            if not os.path.exists(path):
                print('warning: cannot find dedicated dac calibration. using a nominal calibration. monitor HV transitions, and be careful.')
                path = os.path.join(cdir, 'nominal-hv-dac-calibration.json')
                keys = ['nominal' for i in range(12)]
        self.wire_analog_digital_conversions = {
            i: WireAnalogDigitalConversion(path, key) \
                    for i,key in enumerate(keys)
        }
        self.minimum_hv_step = 0.01

        self.hv_lock = [SharedValue(False) for i in range(12)]

    def reestablish(self):
        self.connection = MessagingConnection(self.host, self.port)

    def close(self):
        self.connection.close()

    def WriteRead(self, command, channel=None, numeric=None):
        if command == 'reset_trip':
            require_trip_reset_allowed(self, channel)
        ckey = 'COMMAND_%s' % command
        tkey = 'TYPE_%s' % self.types[command]
        if channel is None:
            channel = 0
        if numeric is None:
            numeric = 0.0

        self.connection.send_request(self.specials[ckey], self.specials[tkey], channel, numeric)
        rvs = self.connection.recv_message()
        return rvs

    def DisableLowVoltage(self, channel=6):
        # channel 6 is a flag to disable all channels and disable 6V driver
        rvs = self.WriteRead('powerOff', channel)
        return rvs

    def EnableLowVoltage(self, channel):
        rvs = self.WriteRead('powerOn', channel)
        return rvs

    def ResetStation(self):
        return self.WriteRead('station_reset')

    def QueryPowerVoltage(self, channel):
        rvs = self.WriteRead('readMonV48', channel)
        rv = rvs[0][0]
        return rv

    def QueryPowerVoltages(self):
        rvs = self.WriteRead('readMonV48', 6)
        rv = rvs[0]
        return rv

    def QueryPowerCurrent(self, channel):
        rvs = self.WriteRead('readMonI48', channel)
        rv = rvs[0][0]
        return rv

    def QueryPowerCurrents(self):
        rvs = self.WriteRead('readMonI48', 6)
        rv = rvs[0]
        return rv

    def QuerySwitchingVoltage(self, channel):
        rvs = self.WriteRead('readMonV6', channel)
        rv = rvs[0][0]
        return rv

    def QuerySwitchingVoltages(self):
        rvs = self.WriteRead('readMonV6', 6)
        rv = rvs[0]
        return rv

    def QuerySwitchingCurrent(self, channel):
        rvs = self.WriteRead('readMonI6', channel)
        rv = rvs[0][0]
        return rv

    def QuerySwitchingCurrents(self):
        rvs = self.WriteRead('readMonI6', 6)
        rv = rvs[0]
        return rv

    def QueryWireVoltage(self, channel):
        rvs = self.WriteRead('get_vhv', channel)
        rv = rvs[0][0]
        return rv

    def QueryWireCurrent(self, channel):
        rvs = self.WriteRead('get_ihv', channel)
        rv = rvs[0][0]
        return rv

    @staticmethod
    def _wire_block_values(reply):
        """Keep six channel positions even when a Pico returns one error code."""
        if (not isinstance(reply, (list, tuple)) or len(reply) != 1 or
                not isinstance(reply[0], (list, tuple)) or len(reply[0]) != 6):
            return [None] * 6
        return [value if type(value) in (int, float) and math.isfinite(value)
                else None for value in reply[0]]

    def BlockQueryWireVoltages(self, channel):
        return self._wire_block_values(self.WriteRead('get_vhvs', channel))

    def BlockQueryWireCurrents(self, channel):
        return self._wire_block_values(self.WriteRead('get_ihvs', channel))

    def QueryWireVoltages(self):
        rv = []
        rv += self.BlockQueryWireVoltages(0)
        rv += self.BlockQueryWireVoltages(6)
        return rv

    def QueryWireCurrents(self):
        rv = []
        rv += self.BlockQueryWireCurrents(0)
        rv += self.BlockQueryWireCurrents(6)
        return rv

    def QueryPcbTemp(self):
        rvs = self.WriteRead('pcb_temp')
        rv = rvs[0][0]
        return rv

    def QueryPicoCurrent(self):
        rvs = self.WriteRead('pico_current')
        rv = rvs[0][0]
        return rv

    def GetHVLock(self, channel):
        rv = self.hv_lock[channel].Get()
        return rv

    def SetHVLock(self, channel, value):
        self.hv_lock[channel].Set(value)

    def _dac_allowed(self, channel, dac):
        rv = math.isfinite(dac) and 0 <= dac <= MAXDACALLOWED and dac == int(dac)
        if not rv:
            print('error: channel %d DAC target %.1f must be an integer in 0..%d; stopping ramp' % (
                channel, dac, MAXDACALLOWED
            ))
        return rv

    def _log_dac_value(self, channel, dac):
        try:
            with open(DAC_LOG_PATH, 'a') as f:
                f.write('%s %s %d %s %d %.1f\n' % (
                    time.strftime('%Y-%m-%d %H:%M:%S', time.localtime()),
                    self.host, self.port, self.psu_label, channel, dac
                ))
        except OSError as e:
            print('warning: failed to write DAC log %s: %s' % (
                DAC_LOG_PATH, str(e)
            ))

    def _set_hv_by_dac(self, channel, dac):
        if not self._dac_allowed(channel, dac):
            return None
        self._log_dac_value(channel, dac)
        rvs = self.WriteRead('set_hv_by_dac', channel, dac)
        if rvs != [(0,)]:
            raise RuntimeError('HV DAC write failed; ramp stopped without retry')
        return rvs

    def _voltage_to_dac(self, channel, voltage):
        conversion = self.wire_analog_digital_conversions[channel]
        rv = conversion.AnalogToDigital(voltage)
        return rv

    def _timed_dac_set(self, channel, dac, pause):
        if self.GetHVLock(channel):
            return None
        self._set_hv_by_dac(channel, dac)
        time.sleep(pause)

    def _take_dac_steps(self, channel, step, steps, pause, trip_zero=False):
        current = self.QueryLastHVSetting(channel)
        for i in range(steps):
            if self.GetHVLock(channel):
                rv = self.QueryWireVoltage(channel)
                return rv
            if self.QueryTripStatus(channel):
                if trip_zero:
                    print('error: channel %d tripped; setting DAC to 0' % channel)
                    self._timed_dac_set(channel, 0, pause)
                    return self.QueryWireVoltage(channel)
                print('error: channel %d tripped; stopping ramp' % channel)
                raise HVRampTripped('trip status set')
            target = current + step
            if target < 0:
                self._timed_dac_set(channel, 0, pause)
                return self.QueryWireVoltage(channel)
            if not self._dac_allowed(channel, target):
                return None
            self._timed_dac_set(channel, target, pause)
            current = target
        rv = self.QueryWireVoltage(channel)
        return rv

    def _walk_dac_steps(self, channel, target, step, pause, readback, trip_zero=False):
        sign = +1
        current = self.QueryWireVoltage(channel)
        if target < current:
            step = -step
            sign = -1

        stop = False
        while not stop:
            if self.GetHVLock(channel):
                current = self.QueryWireVoltage(channel)
                return current
            if self.QueryTripStatus(channel):
                if trip_zero:
                    print('error: channel %d tripped; setting DAC to 0' % channel)
                    self._timed_dac_set(channel, 0, pause)
                    return self.QueryWireVoltage(channel)
                print('error: channel %d tripped; stopping ramp' % channel)
                raise HVRampTripped('trip status set')
            current = self._take_dac_steps(channel, step, readback, pause, trip_zero)
            if current is None:
                return None
            remaining = target - current
            if sign * remaining < 0:
                stop = True

        return current


    def _take_macro_step(self, channel, target, step, pause, readback, trip_zero=False):
        if self.GetHVLock(channel):
            rv = self.QueryWireVoltage(channel)
            return rv
        rv = self._walk_dac_steps(channel, target, step, pause, readback, trip_zero)
        return rv

    def _set_wire_voltage(self, channel, voltage):
        try:
            return self._ramp_wire_voltage(channel, voltage)
        except HVRampTripped as error:
            # Keep the result-string API used by both the CLI and GUI. None
            # from a ramp step is reserved for an actual rejected DAC target.
            return str(error)

    def _ramp_wire_voltage(self, channel, voltage):
        volts_per_dac = 0.1
        max_step = 50
        max_readback = 10
        max_pause = 0.01
        med_step = 10
        med_readback = 10
        med_pause = 0.01
        min_step = 2
        min_readback = 1
        min_pause = 0.1

        max_tolerance = max_step * max_readback * volts_per_dac
        med_tolerance = med_step * med_readback * volts_per_dac
        min_tolerance = 1.0

        last_action = None
        target = voltage

        stop = False
        while not stop:
            if voltage <= 0 and self.QueryLastHVSetting(channel) <= 0:
                last_action = 'stop @ DAC 0'
                break

            sign = +1
            current = self.QueryWireVoltage(channel)
            if voltage < current:
                sign = -1

            remaining = abs(voltage - current)
            if self.GetHVLock(channel):
                last_action = 'HV lock set'
                stop = True
            elif self.QueryTripStatus(channel):
                if voltage <= 0:
                    last_action = 'trip status set; DAC 0'
                    print('error: channel %d tripped; setting DAC to 0' % channel)
                    self._set_hv_by_dac(channel, 0)
                else:
                    last_action = 'trip status set'
                    print('error: channel %d tripped; stopping ramp' % channel)
                stop = True
            elif 0 < voltage and remaining < min_tolerance:
                tup = (target, current, remaining, min_tolerance)
                last_action = 'stop @ %.1f (%.1f): %.1f vs %.1f' % tup
                stop = True
            elif remaining < 2*med_tolerance:
                target = voltage
                last_action = 'min_step'
                current = self._take_macro_step(channel, target,
                                                min_step, min_pause, min_readback,
                                                voltage <= 0)
                if current is None:
                    last_action = 'DAC limit exceeded'
                    stop = True
            elif remaining < 2*max_tolerance:
                last_action = 'med_step'
                target = voltage - sign*med_tolerance
                current = self._take_macro_step(channel, target,
                                                med_step, med_pause, med_readback,
                                                voltage <= 0)
                if current is None:
                    last_action = 'DAC limit exceeded'
                    stop = True
            else:
                last_action = 'max_step'
                target = voltage - sign*max_tolerance
                current = self._take_macro_step(channel, target,
                                                max_step, max_pause, max_readback,
                                                voltage <= 0)
                if current is None:
                    last_action = 'DAC limit exceeded'
                    stop = True
        rv = last_action
        return rv

    def SetWireVoltage(self, channel, value):
        tolerance = 1.0
        start = self.QueryWireVoltage(channel)
        rv = self._set_wire_voltage(channel, value)
        return rv

    def _step_hv_dac(self, channel, target, step, interval):
        target = int(target)
        current = self.QueryLastHVSetting(channel)
        if current < target:
            sign = +1
        elif target < current:
            sign = -1
        else:
            return current

        remaining = target - current
        while 0 < sign*remaining:
            dac = current + sign*step
            if not self._dac_allowed(channel, dac):
                return current
            self._set_hv_by_dac(channel, dac)
            time.sleep(interval)
            current = self.QueryLastHVSetting(channel)
            remaining = target - current

        return current

    def QueryTripStatus(self, channel):
        rvs = self.WriteRead('trip_status', channel)
        rv = rvs[0][0]
        return rv

    def QueryTripCurrents(self, channel):
        rvs = self.WriteRead('trip_currents', channel)
        rv = rvs[0][0]
        return rv

    def ResetTripStatus(self, channel):
        rvs = self.WriteRead('reset_trip', channel)
        rv = rvs[0][0]
        return rv

    def SetTripThreshold(self, channel, value):
        rvs = self.WriteRead('set_trip', channel, value)
        rv = rvs[0][0]
        return rv

    def QueryLastHVSetting(self, channel):
        rvs = self.WriteRead('query_hv_dac_cache', channel)
        rv = rvs[0][0]
        return rv
