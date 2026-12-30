"""Classes mirroring the Kinesis T-Cube DC servo motor controller."""

from __future__ import annotations

from .DeviceManagerCLI import IDeviceScanning
from .GenericMotorCLI_AdvancedMotor import GenericAdvancedMotorCLI
from .GenericMotorCLI_ControlParameters import IDCPIDParameters


class TCubeDCServo(IDCPIDParameters, IDeviceScanning, GenericAdvancedMotorCLI):
    """A T-Cube DC servo motor controller.

    .NET: ``TCubeDCServo``.
    """
