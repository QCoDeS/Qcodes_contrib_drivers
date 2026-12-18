"""Classes mirroring the Kinesis DeviceManagerCLI interfaces.

They are mixed into a ``ThorlabsKinesisDotNetInstrument`` or a
``ThorlabsKinesisDotNetChannel`` and extend its cooperative hooks
``_start_device``, ``_add_parameters`` and ``_shut_down_device``.
"""

from __future__ import annotations

import time
from typing import Any, Self

from ..dotnet_integration import DotNetParameter
from .kinesis_dotnet import KinesisDotNetDevice


class IGenericCoreDeviceCLI(KinesisDotNetDevice):
    """The device as a unit one connects to, and whether it's busy.

    Connecting and disconnecting are done by the instrument classes. A rack is only
    this; single-channel devices and the channels of a rack are also
    :class:`IGenericDeviceCLI`, a separate interface in Kinesis.

    .NET: ``IGenericCoreDeviceCLI``.
    """

    _dotnet_interface = "IGenericCoreDeviceCLI"

    device_busy: DotNetParameter[bool, Self]
    """Whether the device is busy."""

    def _add_parameters(self) -> None:
        super()._add_parameters()
        self.device_busy = self.add_parameter(
            "device_busy",
            parameter_class=DotNetParameter,
            dotnet_property="IsDeviceBusy",
            max_val_age=0,
            docstring="Whether the device is busy.",
        )


class IGenericRackDevice(KinesisDotNetDevice):
    """A device with several channels, each its own .NET object.

    .NET: ``IGenericRackDevice``.
    """

    _dotnet_interface = "IGenericRackDevice"

    channel_count: DotNetParameter[int, Self]
    """Number of channels of the device."""

    def _add_parameters(self) -> None:
        super()._add_parameters()
        self.channel_count = self.add_parameter(
            "channel_count",
            parameter_class=DotNetParameter,
            dotnet_property="ChannelCount",
            docstring="Number of channels of the device.",
        )


class IGenericDeviceCLI(KinesisDotNetDevice):
    """A device or channel as an instrument: state and control.

    Starting it waits for the settings, starts polling, then loads its configuration
    (``_load_configuration``, e.g. the stage of a motor). It doesn't enable the
    device, since connecting shouldn't change the instrument: a motor disabled to
    move it by hand stays disabled until ``enable_device()``.

    .NET: ``IGenericDeviceCLI``.
    """

    _dotnet_interface = "IGenericDeviceCLI"

    def _start_device(self) -> None:
        super()._start_device()
        device = self.dotnet_handle
        if not device.IsSettingsInitialized():
            device.WaitForSettingsInitialized(10000)  # returns nothing
            if not device.IsSettingsInitialized():  # as the help's example checks
                raise TimeoutError(
                    f"{self.full_name}: Kinesis hasn't initialized the device's "
                    f"settings after 10 s"
                )
        device.StartPolling(self._polling_rate_ms)
        time.sleep(0.5)  # first status poll, as in the Kinesis examples
        self._load_configuration()

    def _load_configuration(self) -> None:
        """Load device- or stage-specific settings (hook)."""

    def _shut_down_device(self, device: Any) -> None:
        try:
            device.StopPolling()
        finally:
            super()._shut_down_device(device)

    def enable_device(self) -> None:
        """Enable the device; a motor is then powered and holds its position."""
        self.dotnet_handle.EnableDevice()

    def disable_device(self) -> None:
        """Disable the device; a motor is then unpowered and can be moved by hand."""
        self.dotnet_handle.DisableDevice()

    def identify_device(self) -> None:
        """Make the device identify itself (usually by flashing its display or LED)."""
        self.dotnet_handle.IdentifyDevice()


class ILockableDeviceCLI(KinesisDotNetDevice):
    """A device whose front panel can be locked, so it ignores its hardware controls.

    ``front_panel_locked`` exists only if the device supports it
    (``CanDeviceLockFrontPanel()``; not the simulated KDC101).

    .NET: ``ILockableDeviceCLI``.
    """

    _dotnet_interface = "ILockableDeviceCLI"

    front_panel_locked: DotNetParameter[bool, Self]
    """Whether the device ignores its front-panel controls.

    Exists only if the device supports it.
    """

    def _add_parameters(self) -> None:
        super()._add_parameters()
        if self.dotnet_handle.CanDeviceLockFrontPanel():
            self.front_panel_locked = self.add_parameter(
                "front_panel_locked",
                parameter_class=DotNetParameter,
                dotnet_getter="GetFrontPanelLocked",
                dotnet_setter="SetFrontPanelLock",
                docstring="Whether the device ignores its front-panel controls.",
            )


class IDeviceScanning(KinesisDotNetDevice):
    """Device self-checks. Not bound yet: ``CheckForIssues()``, ``FixIssue()``.

    .NET: ``IDeviceScanning``.
    """

    _dotnet_interface = "IDeviceScanning"
