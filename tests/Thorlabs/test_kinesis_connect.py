"""Tests for connecting to a Kinesis device and closing it, without Kinesis."""

import logging
import struct
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from qcodes.instrument import Instrument

from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI import kinesis_dotnet
from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.DeviceManagerCLI import (
    IGenericDeviceCLI,
)
from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.kinesis_dotnet import (
    ThorlabsKinesisDotNetChannel,
    ThorlabsKinesisDotNetInstrument,
    connect_hint,
)
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_bscxxx_dotnet import channels_to_build

LISTED = ["27000001", "83000001"]


def test_a_device_of_another_type_names_the_expected_prefix() -> None:
    hint = connect_hint("83000001", LISTED, [27], "ThorlabsKDC101")
    assert hint is not None
    assert "starting with 27" in hint
    assert "another device type" in hint


def test_a_serial_kinesis_does_not_list_says_so() -> None:
    hint = connect_hint("27000009", LISTED, [27], "ThorlabsKDC101")
    assert hint is not None
    assert "lists no device 27000009" in hint
    assert "27000001, 83000001" in hint


def test_a_listed_device_of_the_right_type_gets_no_hint() -> None:
    assert connect_hint("27000001", LISTED, [27], "ThorlabsKDC101") is None


def test_any_of_several_prefixes_matches() -> None:
    assert connect_hint("40000001", ["40000001"], [70, 40], "ThorlabsBSCxxx") is None


def test_a_simulated_device_kinesis_does_not_list_names_the_simulator() -> None:
    hint = connect_hint("27000009", LISTED, [27], "ThorlabsKDC101", simulation=True)
    assert hint is not None
    assert "lists no simulated device 27000009" in hint
    assert "Kinesis Simulator running" in hint


def test_a_real_device_kinesis_does_not_list_names_simulation_true() -> None:
    hint = connect_hint("27000009", LISTED, [27], "ThorlabsKDC101")
    assert hint is not None
    assert "simulation=True" in hint


def test_a_missing_assembly_names_the_bitness(tmp_path: Path) -> None:
    pytest.importorskip("clr")
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.kinesis_dotnet import (
        load_kinesis_assemblies,
    )

    bits = 8 * struct.calcsize("P")
    with pytest.raises(FileNotFoundError, match=f"bitness: {bits}-bit Python"):
        load_kinesis_assemblies(str(tmp_path), ("Thorlabs.MotionControl.Nothing",))
    assert str(tmp_path) not in sys.path


class _FakeDotNetDevice:
    """A Kinesis device or channel object that records the calls closing makes."""

    DeviceID = "70000001-2"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def Disconnect(self, stop_polling: bool) -> None:
        self.calls.append("Disconnect")


class _Instrument(ThorlabsKinesisDotNetInstrument):
    """Connected without Kinesis: only what closing and the channels read."""

    def __init__(self, name: str, device: Any) -> None:
        Instrument.__init__(self, name)
        self._device = device
        self._simulation = False
        self._polling_rate_ms = 250
        self._startup_settings_mode = None
        self._kinesis_directory = None


class _FailingChannel(ThorlabsKinesisDotNetChannel):
    """A channel whose stage can't be loaded, after polling has started."""

    def _check_dotnet_interfaces(self) -> None:
        pass

    def _start_device(self) -> None:
        self._device.calls.append("StartPolling")

    def _add_parameters(self) -> None:
        raise ValueError("unknown actuator_name")

    def _shut_down_device(self, device: Any) -> None:
        device.calls.append("StopPolling")


def test_a_second_close_does_nothing() -> None:
    device = _FakeDotNetDevice()
    instrument = _Instrument("kinesis_closed_twice", device)
    instrument.close()
    instrument.close()
    assert device.calls == ["Disconnect"]


def test_a_channel_that_fails_while_built_shuts_itself_down() -> None:
    parent = _Instrument("kinesis_failing_channel", _FakeDotNetDevice())
    channel_device = _FakeDotNetDevice()
    try:
        with pytest.raises(ValueError, match="actuator_name"):
            _FailingChannel(parent, "channel2", channel_device)
    finally:
        parent.close()
    assert channel_device.calls == ["StartPolling", "StopPolling"]


class _ConnectingDevice:
    """A Kinesis device object for the connect itself."""

    class _Info:
        Name = "KDC101"
        FirmwareVersion = "1.0"

    class _Type:
        def GetFields(self) -> list[Any]:
            return []

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.connect_error: BaseException | None = None

    def Connect(self, serial_number: str) -> None:
        self.calls.append("Connect")
        if self.connect_error is not None:
            raise self.connect_error

    def Disconnect(self, stop_polling: bool) -> None:
        self.calls.append("Disconnect")

    def GetDeviceInfo(self) -> Any:
        return self._Info()

    def GetType(self) -> Any:
        return self._Type()


class _Driver(ThorlabsKinesisDotNetInstrument):
    """A driver whose device is a fake; ``start_error`` interrupts the start."""

    _known_models = ("KDC101",)

    def __init__(
        self, name: str, device: _ConnectingDevice, start_error: BaseException | None
    ) -> None:
        self._fake = device
        self._start_error = start_error
        super().__init__(name, "27000001")

    def _create_device(self, serial_number: str) -> Any:
        return self._fake

    def _check_dotnet_interfaces(self) -> None:
        pass

    def _start_device(self) -> None:
        if self._start_error is not None:
            raise self._start_error


@pytest.fixture
def without_kinesis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connecting runs without Kinesis.

    No assemblies, a device manager listing 27000001, no exit handler.
    """
    manager = types.SimpleNamespace(
        BuildDeviceList=lambda: None, GetDeviceList=lambda: ["27000001"]
    )
    module = types.ModuleType("Thorlabs.MotionControl.DeviceManagerCLI")
    module.DeviceManagerCLI = manager  # type: ignore[attr-defined]  # a fake module
    for name in ("Thorlabs", "Thorlabs.MotionControl"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(kinesis_dotnet, "load_kinesis_assemblies", lambda *_: None)
    monkeypatch.setattr(_Driver, "_register_exit_handler", lambda self: None)


@pytest.mark.usefixtures("without_kinesis")
def test_a_failed_connect_disconnects_nothing_and_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    device = _ConnectingDevice()
    device.connect_error = RuntimeError("DeviceNotReadyException")
    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(RuntimeError, match="NotReady"),
    ):
        _Driver("kinesis_not_ready", device, None)
    assert device.calls == ["Connect"]
    assert caplog.records == []


@pytest.mark.usefixtures("without_kinesis")
def test_ctrl_c_while_starting_disconnects() -> None:
    device = _ConnectingDevice()
    with pytest.raises(KeyboardInterrupt):
        _Driver("kinesis_interrupted_start", device, KeyboardInterrupt())
    assert device.calls == ["Connect", "Disconnect"]


@pytest.mark.usefixtures("without_kinesis")
def test_ctrl_c_while_connecting_disconnects() -> None:
    device = _ConnectingDevice()
    device.connect_error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        _Driver("kinesis_interrupted_connect", device, None)
    assert device.calls == ["Connect", "Disconnect"]


class _SlowSettingsDevice:
    def __init__(self) -> None:
        self.polling = False

    def IsSettingsInitialized(self) -> bool:
        return False

    def WaitForSettingsInitialized(self, timeout_ms: int) -> None:
        pass  # returns after the time, as Kinesis does, without saying so

    def StartPolling(self, rate_ms: int) -> None:
        self.polling = True


class _Starting(IGenericDeviceCLI):
    """Starting a device, without qcodes."""

    full_name = "device"

    def __init__(self, device: Any) -> None:
        self._device = device
        self._polling_rate_ms = 250


def test_settings_that_never_initialize_stop_the_connect() -> None:
    device = _SlowSettingsDevice()
    with pytest.raises(TimeoutError, match="settings"):
        _Starting(device)._start_device()
    assert not device.polling


def _two_motor_cards(number: int) -> str | None:
    """``GetChannel()`` of a BSC203 with motor cards in slots 1 and 2."""
    return f"channel {number}" if number <= 2 else None


def test_an_empty_slot_has_no_channel() -> None:
    assert channels_to_build(None, 3, _two_motor_cards, "BSC203") == [
        (1, "channel 1", None),
        (2, "channel 2", None),
    ]


def test_a_stage_for_an_empty_slot_raises() -> None:
    with pytest.raises(ValueError, match="no motor card"):
        channels_to_build(["HDR50/M", None, "NRT100"], 3, _two_motor_cards, "BSC203")


def test_empty_actuator_names_count_as_given() -> None:
    with pytest.raises(ValueError, match="0 entries"):
        channels_to_build([], 3, _two_motor_cards, "BSC203")


def test_a_second_instrument_for_an_open_device_is_refused_before_kinesis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_kdc101_dotnet import ThorlabsKDC101

    def no_kinesis(*args: Any) -> None:
        raise AssertionError("reached Kinesis")

    monkeypatch.setattr(kinesis_dotnet, "load_kinesis_assemblies", no_kinesis)
    monkeypatch.setitem(kinesis_dotnet._open_devices, (True, "27000001"), "stage")
    with pytest.raises(ValueError, match="27000001 is open already, as 'stage'"):
        ThorlabsKDC101(
            "kinesis_second",
            "27000001",
            simulation=True,
            startup_settings_mode="UseDeviceSettings",
        )
    assert kinesis_dotnet._open_devices == {(True, "27000001"): "stage"}


def test_a_real_and_a_simulated_device_with_one_serial_are_apart() -> None:
    kinesis_dotnet._claim_device(True, "27000009", "simulated")
    try:
        kinesis_dotnet._claim_device(False, "27000009", "real")
        kinesis_dotnet._release_device(False, "27000009")
    finally:
        kinesis_dotnet._release_device(True, "27000009")
    assert (True, "27000009") not in kinesis_dotnet._open_devices


def test_close_releases_the_device() -> None:
    kinesis_dotnet._claim_device(False, "70000001", "kinesis_releases")
    instrument = _Instrument("kinesis_releases", _FakeDotNetDevice())
    instrument._serial_number = "70000001"
    instrument._claimed, instrument._claimed_simulation = True, False
    instrument.close()
    assert (False, "70000001") not in kinesis_dotnet._open_devices


class _InterruptedInstrument(_Instrument):
    """Ctrl+C arrives while the device shuts down."""

    def _shut_down_device(self, device: Any) -> None:
        raise KeyboardInterrupt


def test_ctrl_c_while_closing_releases_the_device_and_the_name() -> None:
    kinesis_dotnet._claim_device(False, "70000002", "kinesis_interrupted")
    instrument = _InterruptedInstrument("kinesis_interrupted", _FakeDotNetDevice())
    instrument._serial_number = "70000002"
    instrument._claimed, instrument._claimed_simulation = True, False
    with pytest.raises(KeyboardInterrupt):
        instrument.close()
    assert (False, "70000002") not in kinesis_dotnet._open_devices
    assert not Instrument.exist("kinesis_interrupted")
