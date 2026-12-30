"""Motions and settings at connect of the Kinesis .NET motors, with fake .NET objects.

The motor classes' methods run on a fake device that has only what they use, so no
Kinesis installation or pythonnet is needed.
"""

import threading
import time
import warnings
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from qcodes_contrib_drivers.drivers.Thorlabs.private.dotnet_integration import DecimalNumbers
from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI import (
    GenericMotorCLI_AdvancedMotor as advanced_motor,
)
from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.GenericMotorCLI_AdvancedMotor import (
    DEVICE_PARAMETERS,
    STORED_SETTINGS,
    AxisNotHomedError,
    GenericAdvancedMotorCLI,
    KinesisDeviceLimitsWarning,
    RotationalStageValidator,
    device_settings_maximum,
    settings_source,
    stage_to_write,
    wrap_degrees,
)
from qcodes_contrib_drivers.drivers.Thorlabs.private.motion import (
    Motion,
    MotionFailed,
    MotionStopped,
    idle_for,
    wait_for_motion,
)
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_bscxxx_dotnet import ThorlabsBSCxxx
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_k10cr1_dotnet import ThorlabsK10CR1
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_kdc101_dotnet import ThorlabsKDC101
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_mff10x_dotnet import ThorlabsMFF10x
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_tdc001_dotnet import ThorlabsTDC001
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_tst001_dotnet import ThorlabsTST001


class DeviceError(Exception):
    """Stands for a typed .NET exception, such as ``MoveTimeoutException``."""


class _Status:
    def __init__(self) -> None:
        self.IsInMotion = False


class _Configuration:
    def __init__(self, stage: str, preference: str) -> None:
        self.DeviceSettingsName = stage
        self.WorkingSettingsLoadOption = preference

    loads = True  # whether Kinesis can load the named settings
    returns = True  # what UpdateCurrentConfiguration returns (TST001: always False)

    limits: Any = None  # the device's AdvancedMotorLimits

    def UpdateCurrentConfiguration(self) -> bool:
        if not self.loads:  # Kinesis falls back to 'Default' (simulator)
            self.DeviceSettingsName = "Default"
        elif self.limits is not None:  # the stage's limits, in both units
            self.limits.VelocityMaximum_DeviceUnit = 466944.0
            self.limits.AccelerationMaximum_DeviceUnit = 466944.0
        return self.returns


class _AdvancedMotorLimits:
    """A TST001's maxima when Kinesis reports the device's settings: raw.

    As on a real TST001 and the Kinesis Simulator, Kinesis 1.14.60.
    """

    VelocityMaximum = 116736.0
    AccelerationMaximum = 46694.0
    VelocityMaximum_DeviceUnit = 0.0  # 466944.0 when Kinesis loaded the stage
    AccelerationMaximum_DeviceUnit = 0.0
    VelocityUnits = "mm/s"
    AccelerationUnits = "mm/s²"


class FakeDevice:
    """A Kinesis motor: a move takes ``move_s``; Stop calls back only if it moved."""

    HOMED = 1 << 10  # the status bit _check_homed() reads

    def __init__(self, move_s: float = 0.2) -> None:
        self.move_s = move_s
        self.IsEnabled = True
        self.NeedsHoming = False
        self.status_bits = 0
        self.Status = _Status()
        self.MotorDeviceSettings = object()
        self.AdvancedMotorLimits = _AdvancedMotorLimits()
        self.error: Exception | None = None
        self.ignore = False  # the device ignores motion commands
        self.written: list[tuple[object, bool, bool]] = []
        self.commands: list[tuple[Any, ...]] = []
        self.polling = True
        self.configuration = _Configuration("PY004Z8 Yaw", STORED_SETTINGS)
        self.configuration.limits = self.AdvancedMotorLimits
        self._next_id = 0

    def _command(self, callback: Callable[[int], None], seconds: float) -> int:
        self._next_id += 1
        command_id = self._next_id
        if self.ignore:
            return command_id  # no motion, no callback, no error
        self.Status.IsInMotion = True

        def run() -> None:
            time.sleep(seconds)
            if self.IsEnabled:  # a disabled motor ends without its callback
                self.Status.IsInMotion = False
                callback(command_id)

        threading.Thread(target=run, daemon=True).start()
        return command_id

    def MoveTo(self, position: Any, callback: Callable[[int], None]) -> int:
        self.commands.append(("MoveTo", position))
        return self._command(callback, self.move_s)

    def MoveRelative(
        self, direction: str, distance: Any, callback: Callable[[int], None]
    ) -> int:
        self.commands.append(("MoveRelative", direction, distance))
        return self._command(callback, self.move_s)

    def Home(self, callback: Callable[[int], None]) -> int:
        self.commands.append(("Home",))
        self.status_bits |= self.HOMED
        return self._command(callback, self.move_s)

    def MoveJog(self, direction: str, callback: Callable[[int], None]) -> int:
        self.commands.append(("MoveJog", direction))
        return self._command(callback, self.move_s)

    def MoveContinuous(self, direction: str) -> int:
        if not self.IsEnabled:
            raise DeviceError("DeviceNotEnabledException")
        self.commands.append(("MoveContinuous", direction))
        self.Status.IsInMotion = True
        self._next_id += 1
        return self._next_id

    def reach_limit(self) -> None:
        """A continuous move ends at a limit switch, without a callback."""
        self.Status.IsInMotion = False

    def Stop(self, callback: Callable[[int], None] | int) -> int:
        if isinstance(callback, int):  # Stop(Int32): blocks until stopped
            self.commands.append(("Stop", callback))
            self.Status.IsInMotion = False
            return 0
        if not self.Status.IsInMotion:
            self._next_id += 1
            return self._next_id  # Kinesis never calls back
        return self._command(callback, 0.05)

    def GetStatusBits(self) -> int:
        return self.status_bits

    def ClearDeviceExceptions(self) -> None:
        self.error = None

    def ThrowLastDeviceException(self) -> None:
        error, self.error = self.error, None  # Kinesis clears it, too
        if error is not None:
            raise error

    def DisableDevice(self) -> None:  # the status follows one poll later
        threading.Timer(0.1, setattr, (self, "IsEnabled", False)).start()

    def EnableDevice(self) -> None:  # the status follows one poll later
        threading.Timer(0.1, setattr, (self, "IsEnabled", True)).start()

    def StopPolling(self) -> None:
        self.polling = False

    def LoadMotorConfiguration(self, serial: str, mode: str) -> _Configuration:
        return self.configuration

    def SetSettings(self, settings: object, update_device: bool, persist: bool) -> None:
        self.written.append((settings, update_device, persist))


class _Position:
    """What ``move_to`` reads of the ``position`` parameter."""

    vals = DecimalNumbers(-100, 100)
    validate = vals.validate


class _JogParameters:
    def __init__(self) -> None:
        self.mode = "SingleStep"

    def jog_mode(self) -> str:
        return self.mode


class FakeMotor(GenericAdvancedMotorCLI):
    """The advanced motor's own methods on a fake device, without qcodes.

    At run time the motor classes are mixins on ``object``, so everything but the
    .NET calls and the qcodes parameters is the real code.
    """

    _idle_limit_s = 0.3
    _kinesis_directory = None
    full_name = "motor"

    def __init__(self, device: FakeDevice, startup_settings_mode: str) -> None:
        self._device = device
        self._serial_number = "27000001"
        self._motions = set()
        self._motions_lock = threading.Lock()
        self._polling_rate_ms = 50
        self._startup_settings_mode = startup_settings_mode
        self.position = _Position()  # type: ignore[assignment]  # a fake parameter
        self.jog_parameters = _JogParameters()  # type: ignore[assignment]  # a fake

    def _dotnet_completion_callback(self, completed: Callable[[int], None]) -> Any:
        return completed

    def _startup_mode(self) -> str:
        return cast(str, self._startup_settings_mode)

    def _motor_direction(self, direction: str) -> Any:
        if direction not in ("forward", "reverse"):
            raise ValueError(direction)
        return direction

    def _reported_maximum(self, member: str) -> float:
        return float(getattr(self.dotnet_handle.AdvancedMotorLimits, member))

    def _device_units_to_real(
        self, value: float | Decimal, unit_type: str
    ) -> float | Decimal:
        return float(value) / 466944  # the TST001 with a ZST6, for both


@pytest.fixture(autouse=True)
def _decimal_as_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """Positions go to the fake device as they are, not as ``System.Decimal``."""
    monkeypatch.setattr(advanced_motor, "to_dotnet_decimal", lambda value: value)


def motor(startup_settings_mode: str = "UseConfiguredSettings") -> FakeMotor:
    return FakeMotor(FakeDevice(), startup_settings_mode)


# Motions


def test_move_completes() -> None:
    m = motor()
    assert m.move_to(1.0).result() == 1


def test_a_completed_motion_drops_its_callback() -> None:
    m = motor()
    motion = m.move_to(1.0)
    assert motion._callback is None
    assert not m._motions


def test_stop_on_an_idle_motor_returns() -> None:
    m = motor()
    start = time.monotonic()
    m.stop(timeout=5)
    assert time.monotonic() - start < 1


def test_stop_while_moving_fails_the_motion() -> None:
    m = motor()
    m.dotnet_handle.move_s = 2
    motion = m.move_to(1.0, block=False)
    m.stop(timeout=5)
    with pytest.raises(MotionStopped):
        motion.result(timeout=1)


def test_an_error_kinesis_reports_fails_the_motion_with_it() -> None:
    m = motor()
    motion = m.move_to(1.0, block=False)
    m.dotnet_handle.error = DeviceError("lag error")
    with pytest.raises(DeviceError, match="lag error"):
        motion.result(timeout=2)


def test_an_earlier_error_does_not_fail_the_next_motion() -> None:
    m = motor()
    m.dotnet_handle.error = DeviceError("from before")
    assert m.move_to(1.0).result() == 1


def test_disabling_the_motor_mid_move_fails_the_motion() -> None:
    m = motor()
    m.dotnet_handle.move_s = 0.5
    threading.Timer(0.1, setattr, (m.dotnet_handle, "IsEnabled", False)).start()
    with pytest.raises(MotionFailed, match="disabled"):
        m.move_to(1.0, timeout=5)
    assert not m._motions


def test_an_ignored_command_fails_the_motion() -> None:
    m = motor()
    m.dotnet_handle.ignore = True
    with pytest.raises(MotionFailed, match="idle"):
        m.move_to(1.0, timeout=5)


def test_a_motion_longer_than_the_idle_limit_completes() -> None:
    m = motor()
    m.dotnet_handle.move_s = 1.0  # moving all along, over three idle limits
    assert m.move_to(1.0).result() == 1


def test_stop_on_a_disabled_motor_returns() -> None:
    m = motor()
    m.dotnet_handle.IsEnabled = False
    m.stop(timeout=5)


def test_a_move_right_after_enabling_completes() -> None:
    m = motor()
    device = m.dotnet_handle
    device.IsEnabled = False  # the status still says disabled for a moment
    threading.Timer(0.05, setattr, (device, "IsEnabled", True)).start()
    assert m.move_to(1.0).result() == 1


def test_enable_device_returns_once_the_motor_is_enabled() -> None:
    m = motor()
    m.dotnet_handle.IsEnabled = False
    m.enable_device()
    assert m.dotnet_handle.IsEnabled


def test_disable_device_returns_once_the_motor_is_disabled() -> None:
    m = motor()
    m.disable_device()
    assert not m.dotnet_handle.IsEnabled


def test_disabling_fails_a_non_blocking_motion() -> None:
    m = motor()
    m.dotnet_handle.move_s = 2
    motion = m.move_to(1.0, block=False)
    m.disable_device()
    with pytest.raises(MotionStopped, match="disabled"):
        motion.result(timeout=1)


def test_a_failure_found_at_the_deadline_is_reported_as_such() -> None:
    with pytest.raises(MotionFailed, match="reason"):
        wait_for_motion(Motion("move"), 0.1, lambda: "reason")


def test_wait_for_motion_times_out() -> None:
    with pytest.raises(TimeoutError):
        wait_for_motion(Motion("move"), 0.2, lambda: None)


def test_idle_for_needs_the_motor_idle_that_long() -> None:
    device = FakeDevice()
    m = FakeMotor(device, "UseConfiguredSettings")
    finished = idle_for(0.1, m)
    assert not finished()
    time.sleep(0.15)
    assert finished()
    device.Status.IsInMotion = True
    assert not finished()


# The public motion methods


def test_move_to_sends_the_position() -> None:
    m = motor()
    m.move_to(12.5)
    assert m.dotnet_handle.commands == [("MoveTo", 12.5)]


def test_move_to_refuses_a_position_out_of_range() -> None:
    m = motor()
    with pytest.raises(ValueError):
        m.move_to(500.0)
    assert m.dotnet_handle.commands == []


def test_move_by_moves_the_distance_in_its_direction() -> None:
    m = motor()
    m.move_by(-2.5)
    assert m.dotnet_handle.commands == [("MoveRelative", "reverse", 2.5)]


def test_move_by_zero_sends_nothing() -> None:
    m = motor()
    assert m.move_by(0).result() is None
    assert m.dotnet_handle.commands == []


@pytest.mark.parametrize(
    "move",
    [
        lambda m: m.move_to(1.0),
        lambda m: m.move_by(1.0),
        lambda m: m.move_continuous(),
    ],
)
def test_a_move_before_homing_raises(move: Callable[[FakeMotor], Any]) -> None:
    m = motor()
    m.dotnet_handle.NeedsHoming = True
    with pytest.raises(AxisNotHomedError):
        move(m)
    assert m.dotnet_handle.commands == []


def test_a_move_after_homing_completes() -> None:
    m = motor()
    m.dotnet_handle.NeedsHoming = True
    m.home()
    assert m.move_to(1.0).result() == 2


def test_a_single_step_jog_blocks() -> None:
    m = motor()
    motion = m.jog("reverse")
    assert motion.done()
    assert m.dotnet_handle.commands == [("MoveJog", "reverse")]


def test_a_continuous_jog_returns_at_once() -> None:
    m = motor()
    m.dotnet_handle.move_s = 2
    m.jog_parameters.mode = "Continuous"  # type: ignore[attr-defined]  # the fake's
    motion = m.jog()
    assert not motion.done()
    m.stop(timeout=5)
    with pytest.raises(MotionStopped):
        motion.result(timeout=1)


def test_a_continuous_move_runs_until_stop() -> None:
    m = motor()
    motion = m.move_continuous("reverse")
    time.sleep(0.5)  # longer than the idle limit
    assert not motion.done()
    m.stop(timeout=5)
    with pytest.raises(MotionStopped):
        motion.result(timeout=1)
    assert m.dotnet_handle.commands == [("MoveContinuous", "reverse")]


def test_a_continuous_move_that_fails_to_start_leaves_nothing_pending() -> None:
    m = motor()
    m.dotnet_handle.IsEnabled = False
    with pytest.raises(DeviceError, match="DeviceNotEnabled"):
        m.move_continuous()
    assert not m._motions
    m.dotnet_handle.IsEnabled = True
    m.dotnet_handle.error = DeviceError("from before")
    assert m.move_to(1.0).result() == 1


def test_a_continuous_move_ends_at_a_limit() -> None:
    m = motor()
    motion = m.move_continuous()
    m.dotnet_handle.reach_limit()
    assert motion.result(timeout=2) is None
    assert not m._motions


def test_closing_fails_pending_motions() -> None:
    m = motor()
    m.dotnet_handle.move_s = 2
    motion = m.move_to(1.0, block=False)
    m._shut_down_device(m.dotnet_handle)
    with pytest.raises(MotionStopped, match="closed"):
        motion.result(timeout=1)
    assert not m.dotnet_handle.polling


def test_closing_stops_a_moving_motor() -> None:
    # A move went on to its target after close() (TST001, hardware test).
    m = motor()
    m.dotnet_handle.move_s = 2
    m.move_to(1.0, block=False)
    m._shut_down_device(m.dotnet_handle)
    assert ("Stop", 10_000) in m.dotnet_handle.commands
    assert not m.dotnet_handle.Status.IsInMotion


def test_closing_stops_a_move_the_status_does_not_show_yet() -> None:
    # The status shows a move one polling period after its start (simulator).
    m = motor()
    m.dotnet_handle.move_s = 2
    m.move_to(1.0, block=False)
    m.dotnet_handle.Status.IsInMotion = False  # not polled yet
    m._shut_down_device(m.dotnet_handle)
    assert ("Stop", 1_000) in m.dotnet_handle.commands


def test_ctrl_c_while_closing_waits_for_the_stop_still_shuts_down() -> None:
    m = motor()
    m.dotnet_handle.move_s = 2
    m.move_to(1.0, block=False)

    def interrupted(timeout_ms: int) -> int:
        raise KeyboardInterrupt

    m.dotnet_handle.Stop = interrupted  # Ctrl+C
    with pytest.raises(KeyboardInterrupt):
        m._shut_down_device(m.dotnet_handle)
    assert not m.dotnet_handle.polling


def test_closing_an_idle_motor_sends_no_stop() -> None:
    m = motor()
    m._shut_down_device(m.dotnet_handle)
    assert not any(command[0] == "Stop" for command in m.dotnet_handle.commands)


def test_a_callback_after_closing_does_nothing() -> None:
    m = motor()
    m.dotnet_handle.move_s = 2
    motion = m.move_to(1.0, block=False)
    m._shut_down_device(m.dotnet_handle)
    del m._device, m._motions_lock  # what qcodes' close() strips
    m._completed(motion, 1)


@pytest.mark.parametrize(
    ("position", "wrapped"),
    [
        (Decimal("-10"), Decimal("350")),
        (-1e-17, 0.0),
        (370.0, 10.0),
        (Decimal("360"), Decimal("0")),
        (359.5, 359.5),
    ],
)
def test_rotational_positions_wrap_into_0_to_360(
    position: float | Decimal, wrapped: float | Decimal
) -> None:
    assert wrap_degrees(position) == wrapped
    assert type(wrap_degrees(position)) is type(wrapped)


def test_a_rotational_stage_moves_to_the_wrapped_position() -> None:
    m = motor()
    m.position.vals = RotationalStageValidator()
    m.move_to(Decimal("-10"))
    assert m.dotnet_handle.commands == [("MoveTo", Decimal("350"))]


# Settings at connect


@pytest.mark.parametrize(
    ("mode", "preference", "source"),
    [
        ("UseConfiguredSettings", "UseDeviceSettings", DEVICE_PARAMETERS),
        ("UseConfiguredSettings", "UseFileSettings", STORED_SETTINGS),
        ("UseDeviceSettings", "UseFileSettings", DEVICE_PARAMETERS),
        ("UseFileSettings", "UseDeviceSettings", STORED_SETTINGS),
    ],
)
def test_settings_source(mode: str, preference: str, source: str) -> None:
    assert settings_source(mode, preference) == source


def test_an_unknown_settings_source_raises() -> None:
    with pytest.raises(ValueError, match="'0'"):
        settings_source("UseConfiguredSettings", "0")


def test_device_parameters_write_nothing() -> None:
    m = motor()
    m.dotnet_handle.configuration.WorkingSettingsLoadOption = "UseDeviceSettings"
    with pytest.warns(KinesisDeviceLimitsWarning):
        m._configure_stage("27000001", None)
    assert m.dotnet_handle.written == []


def _maxima(m: FakeMotor) -> tuple[Any, Any]:
    limits = m.dotnet_handle.AdvancedMotorLimits
    return (
        m._device_settings_parser("Velocity")(limits.VelocityMaximum),
        m._device_settings_parser("Acceleration")(limits.AccelerationMaximum),
    )


@pytest.mark.parametrize("mode", ["UseDeviceSettings", "UseFileSettings"])
def test_maxima_reported_in_device_units_are_converted_and_warned(mode: str) -> None:
    m = motor(mode)
    with pytest.warns(KinesisDeviceLimitsWarning, match=r"0\.25 mm/s and 0\.1 mm/s²"):
        m._configure_stage("27000001", None)
    assert _maxima(m) == (0.25, 0.1)


def test_maxima_kinesis_loaded_are_kept_without_a_warning() -> None:
    m = motor("UseFileSettings")
    m.dotnet_handle.AdvancedMotorLimits.VelocityMaximum_DeviceUnit = 466944.0
    m.dotnet_handle.AdvancedMotorLimits.AccelerationMaximum_DeviceUnit = 466944.0
    with warnings.catch_warnings():
        warnings.simplefilter("error", KinesisDeviceLimitsWarning)
        m._configure_stage("27000001", None)
    assert _maxima(m) == (116736.0, 46694.0)


def test_without_a_stage_there_are_no_maxima() -> None:
    m = motor("UseDeviceSettings")
    m.dotnet_handle.configuration.DeviceSettingsName = "Default"
    with warnings.catch_warnings():
        warnings.simplefilter("error", KinesisDeviceLimitsWarning)
        with pytest.warns(UserWarning, match="no stage set"):
            m._configure_stage("27000001", None)
    assert _maxima(m) == (None, None)


@pytest.mark.parametrize(
    ("value", "in_device_units", "stage", "expected"),
    [
        (0.4001, 186826.0, "ZST6(B)", 0.4001),  # loaded: kept
        (116736.0, 0.0, "ZST6(B)", 0.25),  # the device's setting: converted
        (46694.0, 0.0, "ZST6(B)", 0.1),  # 0.0999991, rounded up
        (116736.0, 0.0, "Default", None),  # no stage: no maximum
        (0.0, 0.0, "ZST6(B)", 0.0),  # nothing reported
    ],
)
def test_device_settings_maximum(
    value: float, in_device_units: float, stage: str, expected: float | None
) -> None:
    maximum = device_settings_maximum(
        value, in_device_units, stage, lambda raw: float(raw) / 466944
    )
    assert maximum == expected


def test_device_settings_maximum_keeps_decimal() -> None:
    maximum = device_settings_maximum(
        Decimal(46694), 0.0, "ZST6(B)", lambda raw: Decimal(raw) / 466944
    )
    assert maximum == Decimal("0.1000")


def test_stored_settings_write_the_stage_to_working_memory() -> None:
    m = motor()
    with pytest.warns(KinesisDeviceLimitsWarning):  # the stored stage isn't reloaded
        m._configure_stage("27000001", None)
    assert m.dotnet_handle.written == [
        (m.dotnet_handle.MotorDeviceSettings, True, False)
    ]


def test_a_stage_kinesis_cannot_load_raises() -> None:
    m = motor("UseFileSettings")
    m.dotnet_handle.configuration.DeviceSettingsName = "Default"
    m.dotnet_handle.configuration.loads = False
    with pytest.raises(ValueError, match="can't load actuator_name 'Z825B'"):
        m._configure_stage("27000001", "Z825B")
    assert m.dotnet_handle.written == []


def test_a_stage_loads_although_kinesis_returns_false() -> None:
    # The TST001's configuration returns False although the settings load
    # (Kinesis Simulator, Kinesis 1.14.60): the name read back decides.
    m = motor("UseFileSettings")
    m.dotnet_handle.configuration.DeviceSettingsName = "Default"
    m.dotnet_handle.configuration.returns = False
    m._configure_stage("27000001", "Z825B")
    assert m.dotnet_handle.configuration.DeviceSettingsName == "Z825B"
    assert m.dotnet_handle.written == [
        (m.dotnet_handle.MotorDeviceSettings, True, False)
    ]


def test_a_stage_not_listed_for_the_device_type_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Kinesis loads a DC servo stage into a TST001, with 100 % move power
    # (Kinesis Simulator): refused before anything is written.
    monkeypatch.setattr(
        advanced_motor, "stage_names", lambda directory, device_type: ["ZST6(B)"]
    )
    m = motor("UseFileSettings")
    m.dotnet_handle.configuration.DeviceSettingsName = "Default"
    with pytest.raises(ValueError, match="'MTS50' is not a stage Kinesis lists"):
        m._configure_stage("80000001", "MTS50")
    assert m.dotnet_handle.configuration.DeviceSettingsName == "Default"
    assert m.dotnet_handle.written == []


def test_a_stage_not_listed_is_refused_without_the_warning_that_it_differs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A simulated BSC203 warned "using 'hs DRV014 50mm'", then refused it.
    monkeypatch.setattr(
        advanced_motor, "stage_names", lambda directory, device_type: ["ZST6(B)"]
    )
    m = motor("UseFileSettings")
    m.dotnet_handle.configuration.DeviceSettingsName = "ZST6(B)"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match=r"'zst6\(B\)' is not a stage"):
            m._configure_stage("80000001", "zst6(B)")
    assert m.dotnet_handle.written == []


def test_the_hint_never_suggests_the_name_that_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        advanced_motor, "stage_names", lambda directory, device_type: ["Z825B"]
    )
    monkeypatch.setattr(
        advanced_motor,
        "close_stage_names",
        lambda directory, device_type, name: [
            "Z825B",
            "Z825",
        ],
    )
    m = motor("UseFileSettings")
    m.dotnet_handle.configuration.DeviceSettingsName = "Default"
    m.dotnet_handle.configuration.loads = False
    with pytest.raises(ValueError, match="can't load") as raised:
        m._configure_stage("27000001", "Z825B")
    assert "did you mean 'Z825'?" in str(raised.value)


def test_actuator_name_with_device_parameters_names_the_ways_out() -> None:
    with pytest.raises(ValueError) as raised:
        stage_to_write(DEVICE_PARAMETERS, "MTS50", "Default", None, "servo")
    message = str(raised.value)
    assert "choose the stage in the Kinesis application" in message
    assert "Purge settings" in message
    assert "startup_settings_mode='UseFileSettings'" in message
    assert "'Use Stored Settings'" in message


def test_device_parameters_without_a_stage_warn() -> None:
    with pytest.warns(UserWarning, match="generic scaling"):
        assert stage_to_write(DEVICE_PARAMETERS, None, "Default", None, "x") is None


@pytest.mark.parametrize(
    ("actuator_name", "configured", "integrated", "stage"),
    [
        (None, "PRM1-Z8", None, "PRM1-Z8"),
        (None, "Default", "K10CR1 Rotation Stage", "K10CR1 Rotation Stage"),
        ("MTS50", "Default", None, "MTS50"),
        ("MTS50", "MTS50", None, "MTS50"),
    ],
)
def test_stored_settings_stage(
    actuator_name: str | None, configured: str, integrated: str | None, stage: str
) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert (
            stage_to_write(STORED_SETTINGS, actuator_name, configured, integrated, "x")
            == stage
        )


def test_stored_settings_warn_when_actuator_name_differs() -> None:
    with pytest.warns(UserWarning, match="differs"):
        assert stage_to_write(STORED_SETTINGS, "MTS50", "CR1-Z6", None, "x") == "MTS50"


@pytest.mark.parametrize(
    "driver",
    [ThorlabsKDC101, ThorlabsTDC001, ThorlabsTST001, ThorlabsK10CR1, ThorlabsBSCxxx],
)
def test_a_motor_driver_needs_startup_settings_mode(driver: Any) -> None:
    with pytest.raises(ValueError, match="needs startup_settings_mode") as raised:
        driver("stage", "27000001")
    for choice in ("UseConfiguredSettings", "UseDeviceSettings", "UseFileSettings"):
        assert choice in str(raised.value)


def test_stored_settings_without_a_stage_write_nothing() -> None:
    with pytest.warns(UserWarning, match="nothing is written"):
        assert stage_to_write(STORED_SETTINGS, None, "Default", None, "x") is None


class _K10CR1Motor(FakeMotor):
    _integrated_stage_name = "K10CR1 Rotation Stage"


def test_a_built_in_stage_kinesis_cannot_load_is_not_called_actuator_name() -> None:
    m = _K10CR1Motor(FakeDevice(), "UseFileSettings")
    m.dotnet_handle.configuration.DeviceSettingsName = "Default"
    m.dotnet_handle.configuration.loads = False
    with pytest.raises(ValueError, match="built-in stage 'K10CR1") as raised:
        m._configure_stage("55000001", None)
    assert "actuator_name '" not in str(raised.value)


@pytest.mark.parametrize(("hardware", "advised"), [(0, True), (1, False)])
def test_tst001_with_old_firmware_advises_in_the_no_stage_warning(
    hardware: int, advised: bool
) -> None:
    # Firmware 1.0.2 reports hardware version 0: the Kinesis application then
    # offers no actuator (TST001 with firmware 1.0.2).
    stage = ThorlabsTST001.__new__(ThorlabsTST001)
    stage._device_info = type(
        "Info", (), {"HardwareVersion": hardware, "FirmwareVersion": "1.0.2"}
    )()
    advice = stage._no_stage_advice()
    assert (advice is not None and "hardware version 0" in advice) == advised
    with pytest.warns(UserWarning) as caught:
        stage_to_write(DEVICE_PARAMETERS, None, "Default", None, "tst", advice)
    assert len(caught) == 1
    message = str(caught[0].message)
    assert ("hardware version 0" in message) == advised
    assert ("Set the stage there" in message) != advised


_SETTINGS_XML = """<?xml version="1.0"?>
<SettingsCollection><Devices>
  <DeviceType ID="80" Name="TST001"><DeviceSettings>
    <DeviceSettingsType Name="ZST6(B)" PartNumber="ZST6" HardwareRevision="1"
      Legacy="true" StageIDs="32"/>
    <DeviceSettingsType Name="HS ZST6(B)" PartNumber="ZST6" HardwareRevision="3"
      Legacy="true" StageIDs="32"/>
    <DeviceSettingsType Name="ZST206" PartNumber="ZST206" HardwareRevision="1"
      Settings="ZST206(B)"/>
  </DeviceSettings></DeviceType>
  <DeviceType ID="83" Name="TDC001"><DeviceSettings>
    <DeviceSettingsType Name="MTS50" HardwareRevision="1"/>
  </DeviceSettings></DeviceType>
</Devices><DeviceSettingsList>
  <DeviceSettingsDefinition Name="ZST6(B)"><Physical><MaxPos>6.00</MaxPos>
    <MaxAccn>0.5001</MaxAccn><MaxVel>0.4001</MaxVel></Physical>
    <Misc><MoveFactor>60</MoveFactor><RestFactor>20</RestFactor></Misc>
  </DeviceSettingsDefinition>
  <DeviceSettingsDefinition Name="HS ZST6(B)"><Physical><MaxPos>6.00</MaxPos>
    <MaxAccn>1.00</MaxAccn><MaxVel>1.00</MaxVel></Physical>
    <Misc><MoveFactor>30</MoveFactor><RestFactor>5</RestFactor></Misc>
  </DeviceSettingsDefinition>
  <DeviceSettingsDefinition Name="ZST206(B)"><Physical><MaxPos>6.00</MaxPos>
    </Physical></DeviceSettingsDefinition>
</DeviceSettingsList></SettingsCollection>
"""


def test_available_stages_lists_the_device_types_entries(tmp_path: Path) -> None:
    (tmp_path / "ThorlabsDefaultSettings.xml").write_text(_SETTINGS_XML)
    stages = {s.name: s for s in ThorlabsTST001.available_stages(str(tmp_path))}
    assert list(stages) == ["ZST6(B)", "HS ZST6(B)", "ZST206"]
    zst6, hs = stages["ZST6(B)"], stages["HS ZST6(B)"]
    assert (zst6.hardware_revisions, zst6.legacy, zst6.part_number) == (
        (1,),
        True,
        "ZST6",
    )
    assert (zst6.max_position, zst6.max_velocity, zst6.max_acceleration) == (
        6.0,
        0.4001,
        0.5001,
    )
    assert (zst6.move_power, zst6.rest_power) == (60, 20)
    assert (hs.hardware_revisions, hs.move_power, hs.rest_power) == ((3,), 30, 5)
    # An entry with Settings= takes that definition; unset values are None.
    zst206 = stages["ZST206"]
    assert (zst206.max_position, zst206.max_velocity, zst206.move_power) == (
        6.0,
        None,
        None,
    )


def test_available_stages_without_the_database_is_empty(tmp_path: Path) -> None:
    assert ThorlabsTST001.available_stages(str(tmp_path)) == []


def test_available_stages_needs_a_device_type() -> None:
    # The flippers have no stages.
    with pytest.raises(NotImplementedError, match="names no Kinesis device type"):
        ThorlabsMFF10x.available_stages()


def test_available_stages_reads_a_list_of_revisions(tmp_path: Path) -> None:
    # Many of the BSC's entries name "3,4" (Kinesis 1.14.60's stage database).
    (tmp_path / "ThorlabsDefaultSettings.xml").write_text("""<SettingsCollection>
<Devices><DeviceType ID="70" Name="BSC203"><DeviceSettings>
  <DeviceSettingsType Name="HS DRV014 50mm" HardwareRevision="3,4"/>
  <DeviceSettingsType Name="DRV014 50mm" HardwareRevision="x"/>
</DeviceSettings></DeviceType></Devices><DeviceSettingsList/></SettingsCollection>
""")
    stages = ThorlabsBSCxxx.available_stages(str(tmp_path))
    assert [s.hardware_revisions for s in stages] == [(3, 4), ()]


def test_a_connect_warning_points_at_the_caller() -> None:
    with pytest.warns(UserWarning) as caught:
        stage_to_write(DEVICE_PARAMETERS, None, "Default", None, "x")
    assert caught[0].filename == __file__  # not a line of the driver


def test_each_motor_driver_exports_the_limits_warning() -> None:
    from qcodes_contrib_drivers.drivers.Thorlabs import (
        thorlabs_bscxxx_dotnet,
        thorlabs_k10cr1_dotnet,
        thorlabs_kdc101_dotnet,
        thorlabs_tdc001_dotnet,
        thorlabs_tst001_dotnet,
    )

    for module in (
        thorlabs_bscxxx_dotnet,
        thorlabs_k10cr1_dotnet,
        thorlabs_kdc101_dotnet,
        thorlabs_tdc001_dotnet,
        thorlabs_tst001_dotnet,
    ):
        assert module.KinesisDeviceLimitsWarning is KinesisDeviceLimitsWarning


def test_dc_servo_stages_have_no_phase_powers(tmp_path: Path) -> None:
    # The database sets 100 / 20 % for DC servo entries too (PY004Z8 Yaw, MTS50).
    (tmp_path / "ThorlabsDefaultSettings.xml").write_text("""<SettingsCollection>
<Devices><DeviceType ID="27" Name="KDC101"><DeviceSettings>
  <DeviceSettingsType Name="MTS50" HardwareRevision="1"/>
</DeviceSettings></DeviceType></Devices><DeviceSettingsList>
  <DeviceSettingsDefinition Name="MTS50"><Physical><MaxPos>50</MaxPos></Physical>
    <Misc><MoveFactor>100</MoveFactor><RestFactor>20</RestFactor></Misc>
  </DeviceSettingsDefinition>
</DeviceSettingsList></SettingsCollection>
""")
    (stage,) = ThorlabsKDC101.available_stages(str(tmp_path))
    assert (stage.max_position, stage.move_power, stage.rest_power) == (
        50.0,
        None,
        None,
    )
