"""Tests for the K-Cube laser source's output switch, with a fake .NET device."""

import threading
import time
from typing import Any

import pytest

from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.KCube_LaserSourceCLI import (
    ILaserSource,
)


class _Status:
    LaserEnabled = False


class FakeLaserDevice:
    """A Kinesis laser source whose status follows one poll later.

    It keeps a switch-on request until ``SetOff()``, and switches on once the key
    is turned: the help doesn't say whether a KLS does, so the driver mustn't
    rely on either.
    """

    def __init__(self, key_on: bool = True) -> None:
        self.Status = _Status()
        self.key_on = key_on
        self.requested = False

    def _report(self, on: bool) -> None:
        threading.Timer(0.1, setattr, (self.Status, "LaserEnabled", on)).start()

    def SetOn(self) -> None:
        self.requested = True
        if self.key_on:
            self._report(True)

    def SetOff(self) -> None:
        self.requested = False
        self._report(False)

    def turn_key_on(self) -> None:
        self.key_on = True
        if self.requested:
            self._report(True)


class _LaserLimits:
    def __init__(self, max_power: float) -> None:
        self.max_power = lambda: max_power


class FakeLaser:
    """The laser source's methods, on a fake device (typed Any: not the real self)."""

    set_output: Any = ILaserSource.set_output
    _power_validator: Any = ILaserSource._power_validator
    full_name = "laser"

    def __init__(self, device: FakeLaserDevice, max_power: float = 5.0) -> None:
        self.dotnet_handle = device
        self.laser_limits = _LaserLimits(max_power)


def test_set_output_returns_once_kinesis_reports_it() -> None:
    laser = FakeLaser(FakeLaserDevice())
    laser.set_output(True)
    assert laser.dotnet_handle.Status.LaserEnabled
    laser.set_output(False)
    assert not laser.dotnet_handle.Status.LaserEnabled


def test_set_output_on_with_the_key_off_says_why() -> None:
    laser = FakeLaser(FakeLaserDevice(key_on=False))
    with pytest.raises(TimeoutError, match="key switch"):
        laser.set_output(True, timeout_s=0.2)


def test_a_switch_on_that_timed_out_does_not_come_on_later() -> None:
    laser = FakeLaser(FakeLaserDevice(key_on=False))
    with pytest.raises(TimeoutError, match="switched off again"):
        laser.set_output(True, timeout_s=0.2)
    laser.dotnet_handle.turn_key_on()
    time.sleep(0.3)
    assert not laser.dotnet_handle.Status.LaserEnabled


@pytest.mark.parametrize("max_power", [5.0, 0.0])
def test_power_refuses_negative_values(max_power: float) -> None:
    validator = FakeLaser(FakeLaserDevice(), max_power)._power_validator()
    with pytest.raises(ValueError):
        validator.validate(-1.0)
    validator.validate(0.0)
