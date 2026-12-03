"""Control PWM directo con rampas y un intervalo fijo entre pasos."""

import time
from machine import Pin, PWM


class PwmControl:
    def __init__(self, pin, frequency=1000):
        self._pwm = PWM(Pin(pin), freq=frequency, duty_u16=0)
        self._percent = 0

    def set_percent(self, percent):
        """Aplica un ciclo de trabajo entre 0 y 100 %."""
        percent = max(0, min(100, int(percent)))
        self._pwm.duty_u16(percent * 65535 // 100)
        self._percent = percent

    def get_percent(self):
        """Devuelve el ultimo porcentaje escrito con exito."""
        return self._percent

    def ramp_up(self, target_percent=100, step_percent=1, step_interval_ms=10):
        """Sube desde el nivel actual hasta el objetivo si es mayor."""
        target = max(0, min(100, int(target_percent)))
        if target > self._percent:
            self._ramp_to(target, step_percent, step_interval_ms)

    def ramp_down(self, target_percent=0, step_percent=1, step_interval_ms=10):
        """Baja desde el nivel actual hasta el objetivo si es menor."""
        target = max(0, min(100, int(target_percent)))
        if target < self._percent:
            self._ramp_to(target, step_percent, step_interval_ms)

    def _ramp_to(self, target, step_percent, step_interval_ms):
        step = max(1, abs(int(step_percent)))
        interval_ms = max(1, int(step_interval_ms))
        direction = 1 if target > self._percent else -1

        while self._percent != target:
            time.sleep_ms(interval_ms)
            increment = min(step, abs(target - self._percent))
            self.set_percent(self._percent + direction * increment)

    def deinit(self):
        """Libera el PWM."""
        self._pwm.deinit()
