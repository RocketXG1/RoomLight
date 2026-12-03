"""Secuencia FBI con PWM directo en GP16, relevador en GP17 y sensor en GP0.

El relevador se activa despues de que el PWM llegue a 100 % y se desactiva
despues de que el PWM vuelva a 0 %.
"""

import time
import rp2
from machine import Pin
from lib.BlackLight.BlackLightControl import BlackLightControl


BLACK_LIGHT_PIN = 16
RELAY_PIN = 17
BLACK_LIGHT_FREQUENCY = 1000
SWITCH_PIN = 0
STATUS_LED_PIN = 25
STATUS_LED_SM_ID = 7
STATUS_LED_PIO_HZ = 4000
STATUS_LED_INTERVAL_MS = 500

LIGHT_OFF_PERCENT = 0
LIGHT_ON_PERCENT = 100
RAMP_STEP_PERCENT = 1
RAMP_TIME_SECONDS = 1
# El RP2040 aplica el nuevo duty al terminar el periodo PWM en curso.
PWM_LATCH_WAIT_MS = 1000 // BLACK_LIGHT_FREQUENCY + 1

WAKE_HOLD_SECONDS = 0.2
SLEEP_HOLD_SECONDS = 0.2
POLL_DELAY_SECONDS = 0.05

bSensor = Pin(SWITCH_PIN, Pin.IN)
bRelay = Pin(RELAY_PIN, Pin.OUT, value=0)
BlackLight = BlackLightControl(BLACK_LIGHT_PIN, BLACK_LIGHT_FREQUENCY)


@rp2.asm_pio(set_init=rp2.PIO.OUT_LOW)
def _status_blink():
    pull()
    wrap_target()
    set(pins, 1)
    mov(x, osr)
    label("on")
    jmp(x_dec, "on")
    set(pins, 0)
    mov(x, osr)
    label("off")
    jmp(x_dec, "off")
    wrap()


def set_relay(active):
    """Controla el relevador activo en alto: True enciende y False apaga."""
    bRelay.value(1 if active else 0)


def _ticks_ms():
    """Regresa el contador de milisegundos compatible con MicroPython."""
    return time.ticks_ms()


def _elapsed_seconds(start_ticks):
    """Calcula segundos transcurridos usando ticks_diff para manejar overflow."""
    return time.ticks_diff(time.ticks_ms(), start_ticks) / 1000


def fbiWakeUp():
    """Completa la rampa de subida antes de activar el relevador."""
    BlackLight.ramp_percent(
        RAMP_STEP_PERCENT,
        RAMP_TIME_SECONDS,
        start_percent=LIGHT_OFF_PERCENT,
        end_percent=LIGHT_ON_PERCENT,
    )
    time.sleep_ms(PWM_LATCH_WAIT_MS)
    set_relay(True)


def fbiSleep():
    """Baja el PWM hasta apagar la luz y luego desactiva el relevador."""
    BlackLight.ramp_percent(
        RAMP_STEP_PERCENT,
        RAMP_TIME_SECONDS,
        start_percent=LIGHT_ON_PERCENT,
        end_percent=LIGHT_OFF_PERCENT,
    )
    time.sleep_ms(PWM_LATCH_WAIT_MS)
    set_relay(False)


def wait_for_high_hold(hold_seconds):
    """Espera hasta que el switch permanezca en alto el tiempo indicado."""
    high_started_at = None

    while True:
        if bSensor.value():
            if high_started_at is None:
                high_started_at = _ticks_ms()
            elif _elapsed_seconds(high_started_at) >= hold_seconds:
                return
        else:
            high_started_at = None

        time.sleep(POLL_DELAY_SECONDS)


def wait_for_low():
    """Espera a que el switch vuelva a bajo antes de aceptar otra cuenta."""
    while bSensor.value():
        time.sleep(POLL_DELAY_SECONDS)


def main():
    """Alterna encendido/apagado con activaciones del sensor en GP0."""
    light_is_on = False
    set_relay(False)
    BlackLight.set_percent(LIGHT_OFF_PERCENT)

    while True:
        if light_is_on:
            print("ON")
            wait_for_high_hold(SLEEP_HOLD_SECONDS)
            fbiSleep()
            light_is_on = False
            wait_for_low()
        else:
            print("OFF")
            wait_for_high_hold(WAKE_HOLD_SECONDS)
            fbiWakeUp()
            light_is_on = True
            wait_for_low()


def shutdown():
    """Apaga ambas salidas y libera el PWM, incluso si un apagado falla."""
    try:
        set_relay(False)
    finally:
        try:
            BlackLight.set_percent(LIGHT_OFF_PERCENT)
        finally:
            BlackLight.deinit()


def run():
    """Inicia el indicador PIO y ejecuta la secuencia con limpieza al salir."""
    status_led = None
    try:
        status_led = rp2.StateMachine(
            STATUS_LED_SM_ID, _status_blink,
            freq=STATUS_LED_PIO_HZ, set_base=Pin(STATUS_LED_PIN),
        )
        # Cada fase usa SET, MOV y (contador + 1) instrucciones JMP.
        status_led.put(STATUS_LED_PIO_HZ * STATUS_LED_INTERVAL_MS // 1000 - 3)
        status_led.active(1)
        main()
    finally:
        try:
            shutdown()
        finally:
            if status_led is not None:
                status_led.active(0)
                status_led.exec("set(pins, 0)")


if __name__ == "__main__":
    run()
