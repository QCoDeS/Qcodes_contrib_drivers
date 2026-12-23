"""Tests of the Rigol DHO900 driver against its PyVISA-sim model.

The model (sims/Rigol_DHO900.yaml) stores settings independently of each other and
returns one 1000-point waveform block for every channel: four periods of a 1 V sine.
"""

import math
import time

import numpy as np
import pytest
import pyvisa

from qcodes_contrib_drivers.drivers.Rigol.Rigol_DHO900 import (
    MEASUREMENT_ITEMS,
    MemoryNotReadableError,
    RigolDHO900,
    RigolDHO900FrequencyResponse,
    RigolDHO900Waveform,
    fit_sine,
    log_frequencies,
)

SIM = "qcodes_contrib_drivers.sims:Rigol_DHO900.yaml"
ADDRESS = "USB0::0x1AB1::0x044C::DHO9S000000000::INSTR"


@pytest.fixture
def dho():
    scope = RigolDHO900("dho_sim", ADDRESS, pyvisa_sim_file=SIM)
    scope.run_confirm_time = 0.0  # the sim's trigger status is always STOP
    yield scope
    scope.close()


def commands_sent(monkeypatch):
    """The commands (not queries) written from now on."""
    sent = []
    write = pyvisa.resources.MessageBasedResource.write

    def recording(self, message, *args, **kwargs):
        if "?" not in message:
            sent.append(message)
        return write(self, message, *args, **kwargs)

    monkeypatch.setattr(pyvisa.resources.MessageBasedResource, "write", recording)
    return sent


def test_connect_writes_nothing_and_sends_no_device_clear(monkeypatch):
    sent = commands_sent(monkeypatch)
    cleared = []
    monkeypatch.setattr(RigolDHO900, "device_clear", lambda self: cleared.append(self))
    scope = RigolDHO900("dho_connect", ADDRESS, pyvisa_sim_file=SIM)
    try:
        assert sent == [] and cleared == []
        assert scope.model == "DHO914S"
        assert scope.n_channels == 4
        assert scope.has_awg
        assert [c.short_name for c in scope.channels] == ["ch1", "ch2", "ch3", "ch4"]
    finally:
        scope.close()


def test_snapshot(dho):
    snap = dho.snapshot(update=True)
    assert snap["submodules"]["ch1"]["parameters"]["scale"]["value"] == 0.5
    assert "value" not in snap["submodules"]["ch1"]["parameters"]["trace"]


def test_enumerations(dho, monkeypatch):
    sent = commands_sent(monkeypatch)
    dho.trigger.sweep("normal")
    dho.trigger.edge_slope("either")
    dho.ch1.bandwidth_limit(True)
    assert sent == [":TRIGger:SWEep NORM", ":TRIGger:EDGE:SLOPe RFAL",
                    ":CHANnel1:BWLimit 20M"]
    assert dho.trigger.sweep() == "normal"
    assert dho.ch1.bandwidth_limit() is True


def test_trace_and_time_axis(dho):
    y = dho.ch1.trace()
    t = dho.waveform.time_axis()
    assert y.shape == t.shape == (1000,)
    assert y.max() == pytest.approx(1.0)
    assert y.min() == pytest.approx(-1.0)
    assert t[1] - t[0] == pytest.approx(1e-6)


def test_trace_of_a_channel_that_is_off(dho):
    with pytest.raises(RuntimeError, match="off"):
        dho.ch2.trace()


@pytest.mark.parametrize("reply", [
    "1,0,1000,1,1E-6,-5E-4,0,1.5625E-04,-16063",  # nine fields
    "1,0,1000,1,1E-6,-5E-4,0,1.5625E-04,-16063,",  # an empty field
    "1,0,1000,1,1E-6,-5E-4,0,1.5625E-04,-16063,inf",
    "1,0,-1000,1,1E-6,-5E-4,0,1.5625E-04,-16063,32768",  # a negative number of points
])
def test_a_corrupted_preamble_is_refused(dho, monkeypatch, reply):
    ask = RigolDHO900.ask
    monkeypatch.setattr(RigolDHO900, "ask", lambda self, cmd: reply
                        if cmd == ":WAVeform:PREamble?" else ask(self, cmd))
    with pytest.raises(RuntimeError, match="unexpected preamble"):
        dho.ch1.trace()


def test_block_reads_turn_the_termination_character_off(dho, monkeypatch):
    states = []
    query = pyvisa.resources.MessageBasedResource.query_binary_values

    def recording(self, *args, **kwargs):
        states.append(self.read_termination)
        return query(self, *args, **kwargs)

    monkeypatch.setattr(pyvisa.resources.MessageBasedResource, "query_binary_values",
                        recording)
    dho.ch1.trace()
    assert states == [None]
    assert dho.visa_handle.read_termination == "\n"


def clipping_offsets(monkeypatch, limit):
    """Make the model clip CH1's offset and bias to +-limit without an error, as the
    instrument does."""
    write = RigolDHO900.write

    def clipping(self, cmd):
        header, _, value = cmd.partition(" ")
        if header in (":CHANnel1:OFFSet", ":CHANnel1:POSition"):
            cmd = f"{header} {max(-limit, min(limit, float(value))):.6e}"
        write(self, cmd)

    monkeypatch.setattr(RigolDHO900, "write", clipping)


def test_out_of_range_values_are_refused(dho):
    with pytest.raises(ValueError, match="outside"):
        dho.ch1.scale(200)  # 0.5 V/div at probe ratio 10: at most 100 V/div
    with pytest.raises(ValueError, match="outside"):
        dho.trigger.edge_level(2.3)
    dho.awg.function("square")
    with pytest.raises(ValueError, match="limit of square"):
        dho.awg.frequency(20e6)


def test_clipped_offset_stays_with_a_warning(dho, monkeypatch, caplog):
    clipping_offsets(monkeypatch, 8.0)
    with caplog.at_level("WARNING"):
        dho.ch1.offset(10.5)
    assert "the instrument set 8 V" in caplog.text
    assert float(dho.ask(":CHANnel1:OFFSet?")) == pytest.approx(8.0)
    assert dho.ch1.offset.cache.get(get_if_invalid=False) == pytest.approx(8.0)


def test_settings_the_instrument_would_ignore_are_refused(dho):
    with pytest.raises(ValueError, match="turn the channel on first"):
        dho.ch2.scale(1.0)  # ch2 is off
    with pytest.raises(ValueError, match="modulation is on"):
        dho.awg.am_depth(50)
    with pytest.raises(ValueError, match="counter is on"):
        dho.counter.statistics(True)


def test_measurements(dho):
    assert dho.ch1.vpp() == 2.0
    assert dho.ch1.positive_duty() == 0.5
    assert math.isnan(dho.measure("overshoot", wait=0))
    assert math.isnan(dho.ch2.vpp())  # off: not queried
    assert dho.measure_statistics("vpp")["count"] == 12
    with pytest.raises(ValueError, match="unknown measurement"):
        dho.measure("vpeak")
    assert len(MEASUREMENT_ITEMS) == 42


def test_dvm_reading_while_off_is_nan(dho):
    assert math.isnan(dho.dvm.value())
    dho.dvm.enabled(True)
    assert dho.dvm.value() == pytest.approx(0.7071)


def test_digitize_returns_once_stopped(dho):
    dho.digitize(timeout=2)
    assert dho.trigger.status() == "stop"


def test_log_frequencies_match_the_instrument_s_grid():
    # the instrument's Bode plot from 100 Hz to 25 MHz at 10 points per decade
    freqs = log_frequencies(100, 25e6, 10)
    assert len(freqs) == 55
    assert freqs[:2] == pytest.approx([100.0, 125.8925], rel=1e-6)
    assert freqs[-1] == 25e6


def test_fit_sine():
    rng = np.random.default_rng(1)
    t = np.arange(10_000) * 1.37e-6  # not a whole number of periods
    y = 0.8 * np.sin(2 * np.pi * 1e3 * t - 1.1) + 0.05 + rng.normal(0, 0.05, t.size)
    amplitude, phase, offset = fit_sine(t, y, 1e3)
    assert amplitude == pytest.approx(0.8, rel=2e-3)
    assert phase == pytest.approx(-1.1, abs=3e-3)
    assert offset == pytest.approx(0.05, abs=2e-3)


def test_bode_settings(dho):
    dho.bode.amplitude(1.5)
    assert dho.bode.amplitude() == 1.5
    with pytest.raises(ValueError, match="different channels"):
        dho.bode.output_source("ch1")  # the input
    assert not dho.bode.running.settable


def test_frequency_response_snapshot_runs_no_sweep(dho, monkeypatch):
    monkeypatch.setattr(RigolDHO900FrequencyResponse, "sweep",
                        lambda self, *a: pytest.fail("snapshot ran a sweep"))
    snap = dho.snapshot(update=True)["submodules"]["frequency_response"]
    assert "value" not in snap["parameters"]["response"]


def two_channels(dho, monkeypatch, response):
    """Waveforms of ch1 (the generator, 1 V amplitude) and ch2 (response(f))."""

    def read(self, source, points=None):
        f = float(dho.ask(":SOURce:FREQuency?"))
        n = 10_000
        dt = 10 * float(dho.ask(":TIMebase:MAIN:SCALe?")) / n
        t = np.arange(n) * dt
        h = 1.0 if source == "CHANnel1" else response(f)
        y = abs(h) * np.sin(2 * np.pi * f * t + np.angle(h))
        pre = {"points": n, "xincrement": dt, "xorigin": 0.0, "xreference": 0.0}
        return y, pre

    monkeypatch.setattr(RigolDHO900Waveform, "_read_memory", read)


def test_frequency_response_of_a_low_pass(dho, monkeypatch):
    """A first-order low-pass between ch1 and ch2, as waveforms."""
    fc = 10e3
    two_channels(dho, monkeypatch, lambda f: 1 / (1 + 1j * f / fc))
    fr = dho.frequency_response
    fr.amplitude(2.0)
    fr.start_frequency(1e3)
    fr.stop_frequency(1e5)
    fr.points_per_decade(2)
    assert fr.response.shapes == ((5,), (5,))
    gain, phase = fr.response()
    h = 1 / (1 + 1j * fr.frequencies() / fc)
    assert gain == pytest.approx(20 * np.log10(abs(h)), abs=0.01)
    assert phase == pytest.approx(np.degrees(np.angle(h)), abs=0.1)


def test_through_calibration_corrects_skew_and_gain(dho, monkeypatch):
    """A channel difference of 1.5 ns and 0.3 dB, measured on the same node and
    removed from the response of a low-pass behind it."""

    def path(f):
        return 10 ** (0.3 / 20) * np.exp(-2j * np.pi * f * 1.5e-9)

    fr = dho.frequency_response
    freqs = [1e3, 1e5, 1e7, 2.5e7]
    two_channels(dho, monkeypatch, path)
    fr.calibrate_through(freqs)
    fc = 1e6
    two_channels(dho, monkeypatch, lambda f: path(f) / (1 + 1j * f / fc))
    result = fr.sweep(freqs)
    h = 1 / (1 + 1j * np.array(freqs) / fc)
    assert result["gain"] == pytest.approx(20 * np.log10(abs(h)), abs=0.01)
    assert result["phase"] == pytest.approx(np.degrees(np.angle(h)), abs=0.1)


def test_math_fft_trace(dho):
    """math1 is the simulation's FFT of CH1: levels in dBV from fft_scale and fft_offset,
    over the frequency axis of fft_start and fft_stop."""
    m = dho.math1
    assert (m.operator(), m.enabled(), m.fft_unit()) == ("fft", True, "db")
    level = m.fft()
    frequencies = m.fft_frequencies()
    assert level.shape == frequencies.shape == (1000,)
    assert -60 < level.min() < level.max() < -25 and m.fft.unit == "dBV"
    assert frequencies[1] == pytest.approx(1e4)
    m.fft_offset(-10.0)
    assert np.allclose(m.fft(), level + 10.0)
    assert m.fft_resolution() == 5e3


def test_math_fft_refused_when_off_or_not_an_fft(dho):
    with pytest.raises(RuntimeError, match="not an FFT that is on"):
        dho.math2.fft()
    dho.ch1.enabled(False)
    with pytest.raises(RuntimeError, match="source channel ch1 is off"):
        dho.math1.fft()


def sleeps_recorded(monkeypatch):
    """The durations passed to time.sleep from now on, without sleeping."""
    sleeps = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    return sleeps


def mode_changes(sent):
    return [cmd for cmd in sent if cmd.startswith(":WAVeform:MODE")]


def test_waveform_read_refuses_an_fft_source(dho):
    """The preamble of an FFT describes neither its levels nor its frequency axis."""
    with pytest.raises(ValueError, match=r"read it with math1\.fft\(\)"):
        dho.waveform.read("math1")
    with pytest.raises(ValueError, match="FFT"):
        dho.waveform.preamble("math1")
    dho.math1.operator("add")
    assert dho.waveform.read("math1").shape == (1000,)


def test_turning_on_a_math_channel_delays_the_next_digitize(dho, monkeypatch):
    """Turning on an FFT turns its source channel on: digitize() allows for the
    reconfiguration as after a change of the channels."""
    dho.arming_time = 0.0
    poll = 1e-3
    sleeps = sleeps_recorded(monkeypatch)

    def settling():
        """The sleeps other than those between the polls of the trigger status."""
        return [s for s in sleeps if s != poll]

    dho.digitize(timeout=2, poll_interval=poll)
    assert settling() == []
    dho.math1.enabled(False)
    dho.math1.enabled(True)
    dho.digitize(timeout=2, poll_interval=poll)
    assert settling() == [pytest.approx(dho.channel_settling, abs=0.1)]


def test_fft_has_the_unit_of_the_instrument_from_connect_on(monkeypatch):
    ask_raw = RigolDHO900.ask_raw
    replies = {":MATH2:FFT:UNIT?": "VRMS", ":MATH3:FFT:UNIT?": "OTHER"}
    monkeypatch.setattr(
        RigolDHO900,
        "ask_raw",
        lambda self, cmd: replies.get(cmd) or ask_raw(self, cmd),
    )
    scope = RigolDHO900("dho_unit", ADDRESS, pyvisa_sim_file=SIM)
    try:
        # an unknown unit does not prevent the connect
        assert [m.fft.unit for m in scope.maths] == ["dBV", "V", "dBV", "dBV"]
    finally:
        scope.close()


def test_a_change_of_the_fft_unit_waits_only_while_the_math_channel_is_on(
    dho, monkeypatch
):
    m = dho.math1
    dho.fft_unit_settling = 0.25
    sleeps = sleeps_recorded(monkeypatch)
    m.fft_unit("vrms")
    assert sleeps == [0.25] and m.fft.unit == "V"
    m.fft_unit("vrms")  # unchanged
    assert sleeps == [0.25]
    m.enabled(False)
    m.fft_unit("db")
    assert sleeps == [0.25] and m.fft.unit == "dBV"


def blocks(monkeypatch, *replies):
    """Make query_block return replies in turn (a callable receives the real block),
    then the real blocks."""
    query = RigolDHO900.query_block
    queue = list(replies)

    def replying(self, command, datatype):
        block = query(self, command, datatype)
        if not queue:
            return block
        reply = queue.pop(0)
        return reply(block) if callable(reply) else reply

    monkeypatch.setattr(RigolDHO900, "query_block", replying)


EMPTY = np.empty(0, dtype=np.uint16)


def test_fft_read_restores_the_readout_after_an_empty_block(dho, monkeypatch):
    expected = dho.math1.fft()
    blocks(monkeypatch, EMPTY)
    sent = commands_sent(monkeypatch)
    assert np.array_equal(dho.math1.fft(), expected)
    assert mode_changes(sent) == [":WAVeform:MODE RAW", ":WAVeform:MODE NORM"]


def test_fft_read_refused_after_two_empty_blocks(dho, monkeypatch):
    blocks(monkeypatch, EMPTY, EMPTY)
    sent = commands_sent(monkeypatch)
    with pytest.raises(RuntimeError, match="no samples"):
        dho.math1.fft()
    # the readout is restored after each empty block, also before the error
    assert mode_changes(sent) == [":WAVeform:MODE RAW", ":WAVeform:MODE NORM"] * 2


def test_fft_read_refuses_a_block_of_another_length(dho, monkeypatch):
    blocks(monkeypatch, lambda block: block[:999])
    with pytest.raises(RuntimeError, match="999 points received instead of 1000"):
        dho.math1.fft()


@pytest.mark.parametrize("status, state", [
    ("WAIT", "waiting for the trigger"),
    ("RUN", "acquisition running"),
])
def test_memory_read_refused_while_armed_or_running(dho, monkeypatch, status, state):
    dho.waveform.mode("raw")
    ask = RigolDHO900.ask
    replies = {
        ":TRIGger:STATus?": status,
        # type 2: a raw read of the memory
        ":WAVeform:PREamble?": "1,2,1000,1,1E-6,-5E-4,0,1.5625E-04,-16063,32768",
    }
    monkeypatch.setattr(RigolDHO900, "ask",
                        lambda self, cmd: replies.get(cmd) or ask(self, cmd))
    with pytest.raises(MemoryNotReadableError, match=state):
        dho.ch1.trace()


def test_memory_read_refused_after_a_change_of_the_channels(dho):
    """A channel turned on after the acquisition moves the memory of the others."""
    dho.arming_time = 0.0
    dho.waveform.mode("raw")
    dho.digitize(timeout=2)
    assert dho.ch1.trace().shape == (1000,)
    dho.ch2.enabled(True)
    with pytest.raises(RuntimeError, match="acquire again"):
        dho.ch1.trace()


def test_fft_resolution_is_nan_without_a_stated_resolution(dho):
    assert math.isnan(dho.math2.fft_resolution())  # its window title states no RBW


def test_points_with_every_channel_off_reads_the_preamble_of_ch1(dho, monkeypatch):
    dho.ch1.enabled(False)
    sent = commands_sent(monkeypatch)
    assert dho.waveform.points() == 1000
    assert ":WAVeform:SOURce CHANnel1" in sent
