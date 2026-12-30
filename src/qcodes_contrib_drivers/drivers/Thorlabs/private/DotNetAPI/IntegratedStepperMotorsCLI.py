"""Classes mirroring the Kinesis integrated stepper motors."""

from __future__ import annotations

from .GenericMotorCLI import StepperMotorStatusBits
from .GenericMotorCLI_AdvancedMotor import GenericAdvancedMotorCLI


class IntegratedStepperMotor(GenericAdvancedMotorCLI):
    """A stepper motor with an integrated controller.

    .NET: ``IntegratedStepperMotor``.
    """

    _status_bits_type = StepperMotorStatusBits


class CageRotator(IntegratedStepperMotor):
    """A motorized rotation mount, e.g. the K10CR1.

    .NET: ``CageRotator``.
    """
