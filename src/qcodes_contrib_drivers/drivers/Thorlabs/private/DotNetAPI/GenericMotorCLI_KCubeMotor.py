"""Classes mirroring the Kinesis K-Cube motors."""

from __future__ import annotations

from .DeviceManagerCLI import ILockableDeviceCLI
from .GenericMotorCLI_AdvancedMotor import GenericAdvancedMotorCLI
from .kinesis_dotnet import KinesisDotNetDevice


class IKCubeMotor(KinesisDotNetDevice):
    """A K-Cube motor controller.

    Not bound yet: the K-Cube display, trigger and joystick (MMI) settings.

    .NET: ``IKCubeMotor``.
    """

    _dotnet_interface = "IKCubeMotor"


class GenericKCubeMotorCLI(IKCubeMotor, ILockableDeviceCLI, GenericAdvancedMotorCLI):
    """A K-Cube motor controller: an advanced motor with a lockable front panel.

    .NET: ``GenericKCubeMotorCLI``.
    """
