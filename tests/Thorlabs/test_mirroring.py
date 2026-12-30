"""Checks by reflection that the Thorlabs classes mirror the Kinesis .NET types.

It reads the installed Kinesis assemblies and needs no device or simulator. It runs
only on Windows with pythonnet and Kinesis.

1. Each module in ``private/DotNetAPI/`` is named after a Kinesis namespace.
2. Each public class there is a .NET type of its namespace, or in ``ADDITIONS``.
3. Each base class and each ``_dotnet_interface`` is a base or interface of the
   .NET type the class mirrors. A driver is checked against its device's .NET
   class.
4. Each bound member exists on the .NET type it's read from.
5. A parameter not named after its member in snake case is in ``RENAMES``.
6. No bound member is a ``[Flags]`` enum, which the binding refuses.
7. The members the motors call to convert units and to stop exist, with the
   types the motion tests' fakes stand in for.

A deviation that isn't listed fails; so does a listed one that no longer occurs.
Run as a script, it lists the .NET members our code doesn't use.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

# It reads the Kinesis installed on the machine, and skips without it.
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason=".NET needs Windows")

THORLABS = Path(__file__).parents[2] / "src" / "qcodes_contrib_drivers" / "drivers" / "Thorlabs"
DOTNETAPI = THORLABS / "private" / "DotNetAPI"
NOT_MIRRORS = ("__init__", "kinesis_dotnet")  # the instrument classes, ours

ASSEMBLIES = (
    "Thorlabs.MotionControl.DeviceManagerCLI",
    "Thorlabs.MotionControl.GenericMotorCLI",
    "Thorlabs.MotionControl.KCube.DCServoCLI",
    "Thorlabs.MotionControl.TCube.DCServoCLI",
    "Thorlabs.MotionControl.TCube.StepperMotorCLI",
    "Thorlabs.MotionControl.IntegratedStepperMotorsCLI",
    "Thorlabs.MotionControl.KCube.LaserSourceCLI",
    "Thorlabs.MotionControl.FilterFlipperCLI",
    "Thorlabs.MotionControl.Benchtop.StepperMotorCLI",
)

ADDITIONS = {
    "DCMotorStatusBits": "the status bits as an IntFlag",
    "StepperMotorStatusBits": "the status bits as an IntFlag",
    "LaserSourceStatusBits": "the status bits as an IntFlag",
    "MotorStatus": "the motor's Status object (StatusBase and subclasses); "
    "status_bits and is_moving() cover the rest",
    "AxisNotHomedError": "raised by a move before homing",
    "KinesisDeviceLimitsWarning": "warned when Kinesis reports the device's "
    "velocity and acceleration as the maxima",
    "RotationalStageValidator": "positions of rotational stages",
}
"""Public classes in ``private/DotNetAPI/`` that mirror no .NET type of their
namespace."""

READ_FROM = {
    # Only the KDC101's status has it.
    "MotorStatus.motor_current": (
        "Thorlabs.MotionControl.GenericMotorCLI.KCubeMotor.KCubeDCStatus"
    ),
    "JogParameters.max_velocity": (
        "Thorlabs.MotionControl.GenericMotorCLI.ControlParameters.VelocityParameters"
    ),
    "JogParameters.acceleration": (
        "Thorlabs.MotionControl.GenericMotorCLI.ControlParameters.VelocityParameters"
    ),
    "ILaserSource.output_enabled": (
        "Thorlabs.MotionControl.KCube.LaserSourceCLI.LaserSourceStatus"
    ),
}
"""The .NET type to read from when it isn't the mirrored type. Key an addition by
class and a parameter by class.parameter."""

DEVIATIONS = {
    "GenericMotorCLI.enabled": "Kinesis declares IsEnabled separately on "
    "GenericAdvancedMotorCLI and FilterFlipper; one binding keeps it with the waits "
    "of enable_device() and disable_device()",
}
"""Bound members the mirrored .NET type doesn't have."""

RENAMES = {
    "IGenericCoreDeviceCLI.device_busy": "IsDeviceBusy: booleans drop 'is'",
    "GenericMotorCLI.enabled": "IsEnabled: booleans drop 'is'",
    "ILaserSource.output_enabled": "LaserEnabled: the laser output",
    "ILaserSource.power": "GetPowerReading: the measured power, read only",
    "ILaserSource.power_setpoint": "GetSetPower, SetPower: the setpoint",
    "ILaserSource.current": "GetCurrentReading: the measured current",
}
"""Parameters not named after their member in snake case."""

DRIVER_TYPES = {
    "ThorlabsKDC101": "Thorlabs.MotionControl.KCube.DCServoCLI.KCubeDCServo",
    "ThorlabsTDC001": "Thorlabs.MotionControl.TCube.DCServoCLI.TCubeDCServo",
    "ThorlabsTST001": "Thorlabs.MotionControl.TCube.StepperMotorCLI.TCubeStepper",
    "ThorlabsK10CR1": "Thorlabs.MotionControl.IntegratedStepperMotorsCLI.CageRotator",
    "ThorlabsKLSnnn": "Thorlabs.MotionControl.KCube.LaserSourceCLI.KCubeLaserSource",
    "ThorlabsMFF10x": "Thorlabs.MotionControl.FilterFlipperCLI.FilterFlipper",
    "ThorlabsBSCxxx": (
        "Thorlabs.MotionControl.Benchtop.StepperMotorCLI.BenchtopStepperMotor"
    ),
    "ThorlabsBSCxxxChannel": (
        "Thorlabs.MotionControl.Benchtop.StepperMotorCLI.StepperMotorChannel"
    ),
}
"""The .NET class each driver class stands for."""


@dataclass
class OurClass:
    """A class in our sources, as written."""

    module: str
    bases: list[str]
    dotnet_interface: str | None = None
    parameters: list[dict[str, Any]] = field(default_factory=list)


def our_classes() -> dict[str, OurClass]:
    """The classes of ``private/DotNetAPI/`` and the drivers, read with ``ast``."""
    found: dict[str, OurClass] = {}
    paths = sorted(DOTNETAPI.glob("*.py")) + sorted(THORLABS.glob("thorlabs_*.py"))
    for path in paths:
        if path.stem in NOT_MIRRORS:
            continue
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
                continue
            ours = OurClass(path.stem, [ast.unparse(b) for b in node.bases])
            for item in node.body:
                if (
                    isinstance(item, ast.Assign)
                    and any(
                        isinstance(t, ast.Name) and t.id == "_dotnet_interface"
                        for t in item.targets
                    )
                    and isinstance(item.value, ast.Constant)
                ):
                    ours.dotnet_interface = str(item.value.value)
            for call in ast.walk(node):
                if not (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "add_parameter"
                ):
                    continue
                keywords = {k.arg: k.value for k in call.keywords}
                if (
                    "dotnet_property" not in keywords
                    and "dotnet_getter" not in keywords
                ):
                    continue

                def text(key: str, kw: dict[str | None, ast.expr] = keywords) -> Any:
                    value = kw.get(key)
                    return value.value if isinstance(value, ast.Constant) else None

                ours.parameters.append(
                    {
                        "name": text_of(call.args[0]),
                        "property": text("dotnet_property"),
                        "getter": text("dotnet_getter"),
                        "setter": text("dotnet_setter"),
                        "own_object": "dotnet_read_object" in keywords,
                    }
                )
            found[node.name] = ours
    return found


def text_of(node: ast.expr) -> str:
    assert isinstance(node, ast.Constant)
    return str(node.value)


def namespace_of(module: str) -> str:
    return "Thorlabs.MotionControl." + module.replace("_", ".")


def snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


class Kinesis:
    """The public types of the loaded Kinesis assemblies."""

    def __init__(self) -> None:
        from System import AppDomain

        self.by_namespace: dict[str, dict[str, Any]] = {}
        self.by_full_name: dict[str, Any] = {}
        for assembly in AppDomain.CurrentDomain.GetAssemblies():
            if (
                not str(assembly.GetName().Name)
                .lower()
                .startswith("thorlabs.motioncontrol")
            ):
                continue
            for t in assembly.GetTypes():
                if t.IsPublic:
                    names = self.by_namespace.setdefault(str(t.Namespace).lower(), {})
                    names[str(t.Name)] = t
                    self.by_full_name[str(t.FullName)] = t

    def type_in(self, module: str, name: str) -> Any:
        return self.by_namespace.get(namespace_of(module).lower(), {}).get(name)

    @staticmethod
    def lineage(t: Any) -> Iterator[Any]:
        """``t``, its base types and all their interfaces."""
        while t is not None:
            yield t
            yield from t.GetInterfaces()
            t = t.BaseType

    def members(self, t: Any) -> set[str]:
        from System.Reflection import BindingFlags

        flags = BindingFlags.Public | BindingFlags.Instance | BindingFlags.Static
        return {str(m.Name) for u in self.lineage(t) for m in u.GetMembers(flags)}


@pytest.fixture(scope="module")
def kinesis() -> Kinesis:
    pytest.importorskip("clr")
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.kinesis_dotnet import (
        DEFAULT_KINESIS_DIRECTORY,
        load_kinesis_assemblies,
    )

    if not (Path(DEFAULT_KINESIS_DIRECTORY) / f"{ASSEMBLIES[0]}.dll").is_file():
        pytest.skip("Kinesis isn't installed")
    load_kinesis_assemblies(None, ASSEMBLIES)
    return Kinesis()


@pytest.fixture(scope="module")
def ours() -> dict[str, OurClass]:
    return our_classes()


def mirrored(kinesis: Kinesis, ours: dict[str, OurClass]) -> dict[str, Any]:
    """Our classes in ``private/DotNetAPI/`` that mirror a .NET type, with it."""
    return {
        name: t
        for name, c in ours.items()
        if not c.module.startswith("thorlabs_")
        and (t := kinesis.type_in(c.module, name)) is not None
    }


def test_modules_are_named_after_namespaces(kinesis: Kinesis) -> None:
    missing = [
        path.name
        for path in sorted(DOTNETAPI.glob("*.py"))
        if path.stem not in NOT_MIRRORS
        and namespace_of(path.stem).lower() not in kinesis.by_namespace
    ]
    assert missing == [], "modules not named after a Kinesis namespace"


def test_classes_mirror_types_or_are_listed_additions(
    kinesis: Kinesis, ours: dict[str, OurClass]
) -> None:
    unmirrored = {
        name
        for name, c in ours.items()
        if not c.module.startswith("thorlabs_")
        and kinesis.type_in(c.module, name) is None
    }
    assert sorted(unmirrored - set(ADDITIONS)) == [], (
        "classes that mirror no .NET type of their namespace: name the .NET type, "
        "or add them to ADDITIONS with the reason"
    )
    assert sorted(set(ADDITIONS) - unmirrored) == [], "stale entries in ADDITIONS"


def test_inheritance_is_kinesis_inheritance(
    kinesis: Kinesis, ours: dict[str, OurClass]
) -> None:
    mirrors = mirrored(kinesis, ours)
    stands_for = {**mirrors}
    stands_for.update({n: kinesis.by_full_name[f] for n, f in DRIVER_TYPES.items()})
    wrong = []
    for name, t in stands_for.items():
        lineage_names = {str(u.Name) for u in kinesis.lineage(t)}
        for base in ours[name].bases:
            if base in mirrors and not mirrors[base].IsAssignableFrom(t):
                wrong.append(
                    f"{name}: {base} isn't a base or interface of {t.FullName}"
                )
        interface = ours[name].dotnet_interface
        if interface is not None and interface not in lineage_names:
            wrong.append(f"{name}: {t.FullName} doesn't implement {interface}")
    assert wrong == []


def test_every_driver_class_is_in_driver_types(ours: dict[str, OurClass]) -> None:
    drivers = {name for name, c in ours.items() if c.module.startswith("thorlabs_")}
    assert sorted(drivers - set(DRIVER_TYPES)) == [], (
        "driver classes the inheritance check skips: add them to DRIVER_TYPES"
    )
    assert sorted(set(DRIVER_TYPES) - drivers) == [], "stale entries in DRIVER_TYPES"


def bindings(
    kinesis: Kinesis, ours: dict[str, OurClass]
) -> Iterator[tuple[str, dict[str, Any], Any]]:
    """Each bound parameter as ``(class.parameter, parameter, .NET type)``."""
    mirrors = mirrored(kinesis, ours)
    for name, c in ours.items():
        for parameter in c.parameters:
            key = f"{name}.{parameter['name']}"
            full_name = READ_FROM.get(key) or READ_FROM.get(name)
            t = kinesis.by_full_name[full_name] if full_name else mirrors.get(name)
            if parameter["own_object"] and key not in READ_FROM:
                t = None
            yield key, parameter, t


def test_bound_members_exist_or_are_listed_deviations(
    kinesis: Kinesis, ours: dict[str, OurClass]
) -> None:
    unknown, missing, deviating = [], [], set()
    for key, parameter, t in bindings(kinesis, ours):
        if t is None:
            unknown.append(f"{key}: add the .NET type it's read from to READ_FROM")
            continue
        members = kinesis.members(t)
        for kind in ("property", "getter", "setter"):
            member = parameter[kind]
            if member is not None and member not in members:
                if key in DEVIATIONS:
                    deviating.add(key)
                else:
                    missing.append(f"{key}: {t.FullName} has no {kind} {member}")
    assert unknown == []
    assert missing == [], "a bound member Kinesis doesn't have: fix it or list it"
    assert sorted(set(DEVIATIONS) - deviating) == [], "stale entries in DEVIATIONS"


def test_parameters_are_named_after_their_members_or_listed_renames(
    kinesis: Kinesis, ours: dict[str, OurClass]
) -> None:
    renamed = set()
    for key, parameter, _ in bindings(kinesis, ours):
        member = parameter["property"] or re.sub(r"^Get", "", parameter["getter"])
        if snake(member) != parameter["name"]:
            renamed.add(key)
    assert sorted(renamed - set(RENAMES)) == [], (
        "parameters not named after their member: rename them, or add them to "
        "RENAMES with the reason"
    )
    assert sorted(set(RENAMES) - renamed) == [], "stale entries in RENAMES"


def used_names() -> set[str]:
    """Names our sources use.

    Attributes, such as ``MoveTo`` in ``device.MoveTo()``, and names in strings,
    such as ``"GetHomingParams"``.
    """
    paths = sorted(DOTNETAPI.glob("*.py")) + sorted(THORLABS.glob("thorlabs_*.py"))
    names = set()
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names.update(re.findall(r"[A-Z]\w+", node.value))
    return names


def coverage(kinesis: Kinesis, ours: dict[str, OurClass]) -> dict[str, list[str]]:
    """The public members each mirrored type declares that our code doesn't use.

    A member counts as used when a parameter binds it or the code calls it.
    """
    from System.Reflection import BindingFlags

    flags = BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly
    bound = {
        member
        for _, parameter, _ in bindings(kinesis, ours)
        for member in (parameter["property"], parameter["getter"], parameter["setter"])
        if member
    } | used_names()
    report = {}
    for name, t in mirrored(kinesis, ours).items():
        declared = sorted(
            {
                str(m.Name)
                for m in t.GetMembers(flags)
                if not str(m.Name).startswith(("get_", "set_", "add_", "remove_"))
            }
        )
        report[f"{name} ({t.FullName})"] = [m for m in declared if m not in bound]
    return report


if __name__ == "__main__":
    import clr  # noqa: F401  # loads pythonnet

    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.kinesis_dotnet import (
        load_kinesis_assemblies,
    )

    load_kinesis_assemblies(None, ASSEMBLIES)
    for type_name, unbound in coverage(Kinesis(), our_classes()).items():
        print(f"{type_name}: {len(unbound)} unused")
        for member in unbound:
            print(f"    {member}")


def _member_type(
    kinesis: Kinesis, t: Any, property_name: str | None, getter: str | None
) -> Any:
    """The .NET type a bound property or getter gives, or None if not found."""
    for u in kinesis.lineage(t):
        if property_name is not None and (p := u.GetProperty(property_name)):
            return p.PropertyType
        if getter is not None:
            for m in u.GetMethods():
                if m.Name == getter and len(m.GetParameters()) == 0:
                    return m.ReturnType
    return None


def test_no_bound_member_is_a_flags_enum(
    kinesis: Kinesis, ours: dict[str, OurClass]
) -> None:
    # The binding refuses a [Flags] enum without val_mapping when connecting.
    flags, enums = [], 0
    for key, parameter, t in bindings(kinesis, ours):
        if t is None:
            continue
        value_type = _member_type(
            kinesis, t, parameter["property"], parameter["getter"]
        )
        if value_type is None or not value_type.IsEnum:
            continue
        enums += 1
        attributes = value_type.GetCustomAttributes(False)
        if any(a.GetType().FullName == "System.FlagsAttribute" for a in attributes):
            flags.append(f"{key}: {value_type.FullName}")
    assert enums > 10  # the check found the enum bindings
    assert flags == []


def test_the_unit_conversion_and_stop_the_motors_call_exist(kinesis: Kinesis) -> None:
    # What _device_units_to_real, _reported_maximum and close() call, and what
    # the motion tests' fakes stand in for.
    from System import Decimal

    motor = kinesis.by_full_name[
        "Thorlabs.MotionControl.GenericMotorCLI.AdvancedMotor.GenericAdvancedMotorCLI"
    ]
    converter = motor.GetProperty("UnitConverter").PropertyType
    unit_type = converter.GetNestedType("UnitType")
    assert {"Velocity", "Acceleration"} <= {str(n) for n in unit_type.GetEnumNames()}
    to_real = converter.GetMethod("DeviceUnitToReal", [Decimal, unit_type])
    assert to_real is not None and to_real.ReturnType.FullName == "System.Decimal"
    limits = motor.GetProperty("AdvancedMotorLimits").PropertyType
    for name, type_name in (
        ("VelocityMaximum", "System.Decimal"),
        ("AccelerationMaximum", "System.Decimal"),
        ("VelocityMaximum_DeviceUnit", "System.Int32"),
        ("AccelerationMaximum_DeviceUnit", "System.Int32"),
    ):
        assert limits.GetProperty(name).PropertyType.FullName == type_name, name
    assert any(
        m.Name == "Stop"
        and [p.ParameterType.FullName for p in m.GetParameters()] == ["System.Int32"]
        for u in kinesis.lineage(motor)
        for m in u.GetMethods()
    )
