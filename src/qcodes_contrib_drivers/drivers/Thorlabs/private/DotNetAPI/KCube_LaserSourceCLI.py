"""Classes mirroring the Kinesis K-Cube laser source."""

from __future__ import annotations

import time
from enum import STRICT, IntFlag

from ..dotnet_integration import (
    DecimalNumbers,
    DotNetObjectModule,
    DotNetParameter,
    decimal_numbers_within,
)
from ..int_flag_parsers import create_int_flag_parsers
from .DeviceManagerCLI import (
    IDeviceScanning,
    IGenericCoreDeviceCLI,
    IGenericDeviceCLI,
    ILockableDeviceCLI,
)


class LaserSourceStatusBits(IntFlag, boundary=STRICT):
    """Status bits of the K-Cube laser source.

    Bits 0 to 3 are named after the .NET status properties that read them
    (``LaserSourceStatus``), the others follow the help text.

    .NET help: ``KCubeLaserSource.GetStatusBits()``.
    """

    LASER_ENABLED = 1 << 0  # laser output enabled
    KEY_ENABLED = 1 << 1  # key switch enabled
    CLOSED_LOOP = 1 << 2  # constant power (closed loop); not set: constant current
    SAFETY_INTERLOCK_ENABLED = 1 << 3
    UNITS_MODE_MA = 1 << 4  # units mode mA
    UNITS_MODE_MW = 1 << 5  # units mode mW
    UNITS_MODE_DBM = 1 << 6  # units mode dBm
    ERROR = 1 << 30


CONTROL_SOURCES = {
    "SoftwareOnly": 0,
    "ExternalSignal": 1,
    "WheelAndSoftware": 2,
    "Potentiometer": 4,
}
"""
Control sources: the .NET enum ``LaserSourceInputSourceFlags`` defines 0, 1
and 2; the help of ``GetControlSource()`` documents 0, 1 and 4 ("set by
software, potentiometer and external signal"), the C API names 4
``KLS_Potentiometer``. The simulated device reports 4.
"""


class LaserLimits(DotNetObjectModule):
    """Limits of the laser source, fixed by the device.

    .NET: ``LaserLimits`` (``GetLimits()``).
    """

    def __init__(self, parent: ILaserSource, name: str = "laser_limits") -> None:
        """A submodule of ``parent``; arguments as in the class docstring."""
        super().__init__(
            parent, name, dotnet_read_object=lambda: parent.dotnet_handle.GetLimits()
        )
        # .NET help: LaserLimits.MaxCurrent ("0 to 655.35 mA"),
        # MaxPower ("0 to 6.5535 mW")
        self.max_current: DotNetParameter = self.add_parameter(
            "max_current",
            parameter_class=DotNetParameter,
            dotnet_property="MaxCurrent",
            unit="mA",
            docstring="Maximum laser current.",
        )
        """Maximum laser current."""
        self.max_power: DotNetParameter = self.add_parameter(
            "max_power",
            parameter_class=DotNetParameter,
            dotnet_property="MaxPower",
            unit="mW",
            docstring="Maximum laser power.",
        )
        """Maximum laser power."""


class ILaserSource(IGenericCoreDeviceCLI, IGenericDeviceCLI):
    """A laser source: output, power, control source and readings.

    .NET: ``ILaserSource``.
    """

    _dotnet_interface = "ILaserSource"

    def _add_parameters(self) -> None:
        super()._add_parameters()
        self.laser_limits: LaserLimits = self.add_submodule(
            "laser_limits", LaserLimits(self)
        )
        """Limits of the laser source, fixed by the device."""
        self.status_bits: DotNetParameter = self.add_parameter(
            "status_bits",
            parameter_class=DotNetParameter,
            dotnet_getter="GetStatusBits",
            max_val_age=0,
            docstring="Status bits as a list of names, e.g. ['KEY_ENABLED', "
            "'SAFETY_INTERLOCK_ENABLED'].",
            **create_int_flag_parsers(LaserSourceStatusBits),
        )
        """Status bits as a list of names.

        For example, ``['KEY_ENABLED', 'SAFETY_INTERLOCK_ENABLED']``.
        """
        self.output_enabled: DotNetParameter = self.add_parameter(
            "output_enabled",
            parameter_class=DotNetParameter,
            dotnet_read_object=lambda: self.dotnet_handle.Status,
            dotnet_property="LaserEnabled",
            dotnet_setter=self.set_output,
            max_val_age=0,
            docstring="Whether the laser output is on. It turns on only with the key "
            "switch on and the safety interlock in place.",
        )
        """Whether the laser output is on (needs the key switch and the interlock)."""
        # mW, mA: indirect in the .NET help (SetPower takes 0 to MaxPower; the KLS
        # example prints Status.ActualPower as mW, ActualCurrent as mA);
        # unchecked on hardware.
        self.power: DotNetParameter = self.add_parameter(
            "power",
            parameter_class=DotNetParameter,
            dotnet_getter="GetPowerReading",
            unit="mW",
            max_val_age=0,
            docstring="Measured laser power (set the power with power_setpoint).",
        )
        """Measured laser power (set the power with ``power_setpoint``)."""
        self.power_setpoint: DotNetParameter = self.add_parameter(
            "power_setpoint",
            parameter_class=DotNetParameter,
            dotnet_getter="GetSetPower",
            dotnet_setter="SetPower",
            unit="mW",
            vals=self._power_validator(),
            max_val_age=0,
            docstring="Laser power setpoint; power reads the measured power.",
        )
        """Laser power setpoint; ``power`` reads the measured power."""
        self.current: DotNetParameter = self.add_parameter(
            "current",
            parameter_class=DotNetParameter,
            dotnet_getter="GetCurrentReading",
            unit="mA",
            max_val_age=0,
            docstring="Measured laser current.",
        )
        """Measured laser current."""
        # .NET help: GetWavelength() ("Wavelength in nm")
        self.wavelength: DotNetParameter = self.add_parameter(
            "wavelength",
            parameter_class=DotNetParameter,
            dotnet_getter="GetWavelength",
            unit="nm",
            docstring="Wavelength of the laser source, fixed (635 or 1550).",
        )
        """Wavelength of the laser source, fixed (635 or 1550)."""
        self.control_source: DotNetParameter = self.add_parameter(
            "control_source",
            parameter_class=DotNetParameter,
            dotnet_getter="GetControlSource",
            dotnet_setter="SetControlSource",
            val_mapping=CONTROL_SOURCES,
            docstring="What sets the laser power besides software: 'SoftwareOnly', "
            "'ExternalSignal', 'WheelAndSoftware', 'Potentiometer' (.NET and its help "
            "disagree on the values, see CONTROL_SOURCES in KCube_LaserSourceCLI).",
        )
        """What sets the laser power besides software (see ``CONTROL_SOURCES``)."""
        self.interlock_state: DotNetParameter = self.add_parameter(
            "interlock_state",
            parameter_class=DotNetParameter,
            dotnet_getter="GetInterlockState",
            max_val_age=0,
            docstring="Whether the safety interlock is enabled.",
        )
        """Whether the safety interlock is enabled."""

    def _power_validator(self) -> DecimalNumbers:
        """0 to ``MaxPower``; from 0 up if the device reports a maximum of 0."""
        maximum = self.laser_limits.max_power()
        if maximum > 0:
            return decimal_numbers_within(0, maximum)
        return DecimalNumbers(min_value=0)

    def set_output(self, on: bool, timeout_s: float = 2.0) -> None:
        """Switch the laser output on or off, and wait until Kinesis reports it.

        Kinesis reports the change on its next status poll, so without the wait
        ``output_enabled()`` would still read the old state.

        Raises:
            TimeoutError: Not reported on (or off) within ``timeout_s`` seconds; the
                output turns on only with the key switch on and the interlock in
                place. A switch-on that times out sends ``SetOff()`` first, so the
                laser doesn't come on later, such as when the key is turned.
        """
        device = self.dotnet_handle
        if on:
            device.SetOn()
        else:
            device.SetOff()
        deadline = time.monotonic() + timeout_s
        while bool(device.Status.LaserEnabled) != on:
            if time.monotonic() > deadline:
                state = "on" if on else "off"
                hint = ""
                if on:
                    device.SetOff()  # the help doesn't say whether SetOn() stays
                    hint = (
                        " (the key switch must be on and the interlock in place);"
                        " switched off again, so it doesn't come on later"
                    )
                raise TimeoutError(
                    f"{self.full_name}: output not {state} after {timeout_s} s{hint}"
                )
            time.sleep(0.05)


class KCubeLaserSource(ILockableDeviceCLI, IDeviceScanning, ILaserSource):
    """A K-Cube laser source, e.g. the KLS1550.

    .NET: ``KCubeLaserSource``.
    """
