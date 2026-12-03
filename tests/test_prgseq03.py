"""Exercise the real sequence/controller with simulated GPIO and a virtual clock."""
import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SequenceTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.pins = {}
        self.now_ms = 0
        self.stop_at_ms = None
        self.sensor_level = lambda now: 0
        self.fail_pwm = lambda duty: False
        self.fail_relay = False
        owner = self

        class Pin:
            IN = 0
            OUT = 1

            def __init__(self, number, mode=None, value=None):
                self.number = number
                self.mode = mode
                self.level = 0
                owner.pins[number] = self
                if value is not None:
                    self.value(value)

            def value(self, value=None):
                if value is None:
                    if self.number == 0:
                        return owner.sensor_level(owner.now_ms)
                    return self.level
                if owner.fail_relay and self.number == 17:
                    raise OSError("relay unavailable")
                self.level = value
                owner.events.append(("relay", value, owner.now_ms))

        class PWM:
            def __init__(self, pin, *, freq=None, duty_u16=None):
                self.pin = pin
                self.duty = None
                self.released = False
                if freq is not None:
                    self.freq(freq)
                if duty_u16 is not None:
                    self.duty_u16(duty_u16)

            def freq(self, frequency):
                self.frequency = frequency

            def duty_u16(self, duty):
                if owner.fail_pwm(duty):
                    raise OSError("PWM unavailable")
                self.duty = duty
                owner.events.append(
                    ("pwm", duty, owner.now_ms, owner.pins[17].level)
                )

            def deinit(self):
                self.released = True
                owner.events.append(("deinit", owner.now_ms))

        def sleep_ms(milliseconds):
            self.now_ms += milliseconds
            if self.stop_at_ms is not None and self.now_ms >= self.stop_at_ms:
                raise KeyboardInterrupt()

        machine = types.ModuleType("machine")
        machine.Pin = Pin
        machine.PWM = PWM
        self.status_led = Mock()
        rp2 = types.ModuleType("rp2")
        rp2.PIO = types.SimpleNamespace(OUT_LOW=0)
        rp2.asm_pio = lambda **kwargs: lambda program: program
        rp2.StateMachine = Mock(return_value=self.status_led)
        clock = types.ModuleType("time")
        clock.sleep = lambda seconds: sleep_ms(round(seconds * 1000))
        clock.sleep_ms = sleep_ms
        clock.ticks_ms = lambda: self.now_ms
        clock.ticks_diff = lambda now, start: now - start

        with patch.dict(sys.modules, {"machine": machine, "rp2": rp2, "time": clock}):
            self.legacy_controller = load_module(
                "_roomlight_legacy_controller_test", ROOT / "lib/BlackLight/BlackLightControl.py"
            ).BlackLightControl
            controller = load_module(
                "_roomlight_controller_test", ROOT / "lib/BlackLight/PwmControl.py"
            )
            with patch.dict(sys.modules, {"lib.BlackLight.PwmControl": controller}):
                self.sequence = load_module(
                    "_roomlight_sequence_test", ROOT / "prgSeq01/prgSeq03.py"
                )
        self.pwm = self.sequence.light_pwm._pwm

    def events_named(self, name):
        return [event for event in self.events if event[0] == name]

    def run_quietly(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.sequence.run()

    def assert_outputs_off(self):
        self.assertEqual(self.pins[17].level, 0)
        self.assertEqual(self.pwm.duty, 0)
        self.assertTrue(self.pwm.released)

    def test_pins_and_initial_outputs(self):
        self.sequence.rp2.StateMachine.assert_not_called()
        self.assertEqual(set(self.pins), {0, 16, 17})
        self.assertEqual(self.pins[0].mode, self.pins[0].IN)
        self.assertEqual(self.pins[17].mode, self.pins[17].OUT)
        self.assertIs(self.sequence.bRelay, self.pins[17])
        self.assertEqual(self.pwm.pin.number, 16)
        self.assertEqual(self.pwm.frequency, 1000)
        self.assertEqual(self.pins[17].level, 0)
        self.assertEqual(self.pwm.duty, 0)
        self.assertEqual(self.events_named("pwm"), [("pwm", 0, 0, 0)])
        self.assertFalse(self.pwm.released)

    def test_run_starts_status_led_before_main_and_turns_it_off_on_exit(self):
        def interrupt_main():
            self.sequence.rp2.StateMachine.assert_called_once_with(
                7, self.sequence._status_blink, freq=4000, set_base=self.pins[25]
            )
            self.assertEqual(self.status_led.mock_calls, [call.put(1997), call.active(1)])
            raise KeyboardInterrupt()

        with patch.object(self.sequence, "main", side_effect=interrupt_main):
            with self.assertRaises(KeyboardInterrupt):
                self.run_quietly()

        self.assertEqual(
            self.status_led.mock_calls,
            [call.put(1997), call.active(1), call.active(0), call.exec("set(pins, 0)")],
        )
        self.assert_outputs_off()

    def test_controller_pwm_is_not_inverted(self):
        self.events.clear()
        for percent in (0, 50, 100):
            self.sequence.light_pwm.set_percent(percent)
        self.assertEqual(
            [event[1] for event in self.events_named("pwm")], [0, 32767, 65535]
        )

    def test_controller_ramps_from_current_percent_at_configured_intervals(self):
        controller = self.sequence.light_pwm
        controller.set_percent(20)
        self.events.clear()

        controller.ramp_up(85, step_percent=30, step_interval_ms=7)
        controller.ramp_down(15, step_percent=30, step_interval_ms=11)

        self.assertEqual(
            self.events_named("pwm"),
            [
                ("pwm", percent * 65535 // 100, ms, 0)
                for percent, ms in ((50, 7), (80, 14), (85, 21), (55, 32), (25, 43), (15, 54))
            ],
        )
        self.assertEqual(controller.get_percent(), 15)

    def test_legacy_controller_distributes_partial_steps_over_ramp_duration(self):
        controller = self.legacy_controller(28)
        for start, end, levels in (
            (0, 100, (0, 30, 60, 90, 100)),
            (100, 0, (100, 70, 40, 10, 0)),
        ):
            with self.subTest(start=start, end=end):
                self.events.clear()
                self.now_ms = 0
                controller.ramp_percent(30, 1, start, end)
                self.assertEqual(
                    self.events_named("pwm"),
                    [
                        ("pwm", level * 65535 // 100, ms, 0)
                        for level, ms in zip(levels, (0, 300, 600, 900, 1000))
                    ],
                )

    def test_legacy_controller_applies_start_and_waits_when_step_exceeds_range(self):
        controller = self.legacy_controller(28)
        self.events.clear()
        controller.ramp_percent(25, 0.5, 20, 30)
        self.assertEqual(
            self.events_named("pwm"), [("pwm", 13107, 0, 0), ("pwm", 19660, 500, 0)]
        )

    def test_wake_ramps_to_full_pwm_before_activating_relay(self):
        self.events.clear()
        self.sequence.fbiWakeUp()
        self.assertEqual(
            self.events[:-1],
            [
                ("pwm", percent * 65535 // 100, percent * 10, 0)
                for percent in range(1, 101)
            ],
        )
        self.assertEqual(self.events[-1], ("relay", 1, 1002))

    def test_sleep_keeps_relay_active_until_final_pwm(self):
        self.sequence.fbiWakeUp()
        self.events.clear()
        self.sequence.fbiSleep()
        self.assertEqual(
            self.events[:-1],
            [
                ("pwm", percent * 65535 // 100, 1002 + (100 - percent) * 10, 1)
                for percent in range(99, -1, -1)
            ],
        )
        self.assertEqual(self.events[-1], ("relay", 0, 2004))

    def test_high_hold_restarts_after_short_pulse(self):
        self.sensor_level = lambda now: int(now < 100 or now >= 200)
        self.sequence.wait_for_high_hold(0.2)
        self.assertEqual(self.now_ms, 400)

    def test_held_sensor_does_not_toggle_repeatedly(self):
        self.sensor_level = lambda now: 1
        self.stop_at_ms = 2500
        with self.assertRaises(KeyboardInterrupt):
            self.run_quietly()
        self.assertEqual(
            [event for event in self.events_named("relay") if event[1] == 1],
            [("relay", 1, 1202)],
        )
        self.assert_outputs_off()

    def test_sensor_cycle_turns_on_then_off_and_cleans_up(self):
        self.sensor_level = lambda now: int(now < 1400 or 1500 <= now < 2800)
        self.stop_at_ms = 3000
        with self.assertRaises(KeyboardInterrupt):
            self.run_quietly()
        self.assertIn(("relay", 1, 1202), self.events)
        self.assertIn(("relay", 0, 2704), self.events)
        self.assertEqual(
            len([event for event in self.events_named("relay") if event[1] == 1]), 1
        )
        self.assert_outputs_off()

    def test_failed_final_pwm_write_does_not_activate_relay(self):
        self.fail_pwm = lambda duty: duty == 65535
        self.events.clear()

        with self.assertRaisesRegex(OSError, "PWM unavailable"):
            self.sequence.fbiWakeUp()

        self.assertEqual(self.events_named("relay"), [])

    def test_wake_failure_turns_outputs_off(self):
        self.sensor_level = lambda now: 1
        self.fail_pwm = lambda duty: duty == 32767
        with self.assertRaisesRegex(OSError, "PWM unavailable"):
            self.run_quietly()
        self.assertFalse(any(event[1] == 1 for event in self.events_named("relay")))
        self.assertIn(("relay", 0, 700), self.events)
        self.assert_outputs_off()

    def test_sleep_failure_also_turns_outputs_off(self):
        self.sensor_level = lambda now: int(now < 1400 or 1500 <= now < 2800)
        self.fail_pwm = lambda duty: duty == 32767 and self.pins[17].level == 1
        with self.assertRaisesRegex(OSError, "PWM unavailable"):
            self.run_quietly()
        self.assertIn(("relay", 1, 1202), self.events)
        self.assertIn(("relay", 0, 2202), self.events)
        self.assert_outputs_off()

    def test_shutdown_attempts_pwm_cleanup_even_if_relay_write_fails(self):
        self.sequence.fbiWakeUp()
        self.fail_relay = True
        with self.assertRaisesRegex(OSError, "relay unavailable"):
            self.sequence.shutdown()
        self.assertEqual(self.pwm.duty, 0)
        self.assertTrue(self.pwm.released)


if __name__ == "__main__":
    unittest.main()
