"""Classes mirroring the Kinesis T-Cube stepper motor controller."""

from __future__ import annotations

from .GenericMotorCLI_AdvancedMotor import GenericAdvancedMotorCLI
from .GenericMotorCLI_ControlParameters import PowerParameters


class TCubeStepper(GenericAdvancedMotorCLI):
    """A T-Cube stepper motor controller.

    .NET: ``TCubeStepper``.
    """

    power_parameters: PowerParameters
    """Phase powers at rest and while moving."""

    def _add_parameters(self) -> None:
        super()._add_parameters()
        self.power_parameters = self.add_submodule(
            "power_parameters", PowerParameters(self)
        )
