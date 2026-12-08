"""Classes mirroring the Kinesis filter flipper."""

from __future__ import annotations

from .GenericMotorCLI_SimpleMotor import GenericSimpleMotorCLI


class FilterFlipper(GenericSimpleMotorCLI):
    """A motorized filter flipper (positions 1 and 2), e.g. the MFF101.

    .NET: ``FilterFlipper``.
    """
