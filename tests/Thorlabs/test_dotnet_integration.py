"""Tests for the .NET integration (Thorlabs/private/dotnet_integration.py).

They run against a small C# class compiled at test time: real .NET types, no
vendor DLLs needed. Windows with pythonnet only.
"""

import logging
import sys
import threading
import warnings
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason=".NET needs Windows")
clr = pytest.importorskip("clr")

from qcodes.instrument import Instrument  # noqa: E402  # after importorskip
from qcodes.validators import Ints  # noqa: E402  # after importorskip

from qcodes_contrib_drivers.drivers.Thorlabs.private.dotnet_integration import (  # noqa: E402  # as above
    DecimalNumbers,
    DotNetObjectModule,
    DotNetParameter,
    from_dotnet_decimal,
    ints_within,
    positive_decimal_numbers_up_to,
)
from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.GenericMotorCLI_SimpleMotor import (  # noqa: E402  # as above
    GenericSimpleMotorCLI,
)

SOURCE = """
namespace BindingTest {
  public enum Mode { Off = 0, Single = 2, Continuous = 5 }
  public enum JogModes { ContinuousHeld = 1, SingleStep = 2, ContinuousUnheld = 3 }
  [System.Flags] public enum Leds { None = 0, Move = 1, Limit = 2 }
  public class Settings {
    public decimal Speed { get; set; }
    public Mode Mode { get; set; }
  }
  public class Device {
    private Settings settings = new Settings { Speed = 1.5m, Mode = Mode.Single };
    private decimal backlash = 0.25m;
    public int StatusReads = 0;
    public decimal Position { get; set; }
    private decimal step = 0.5m;
    public decimal Step {
      get { return step; }
      set { step = System.Math.Round(value, 2); }
    }
    public bool Enabled { get { return true; } }
    public int Count { get; set; }
    public Mode Policy { get; set; }  // set to a value Mode doesn't define
    public Leds Leds { get; set; }
    public double Ratio { get; set; }
    private bool locked;
    public bool GetLocked() { return locked; }
    public void SetLocked(bool value) { locked = value; }
    public uint Bits { get { StatusReads++; return 0x80000400u; } }
    public decimal GetBacklash() { return backlash; }
    public void SetBacklash(decimal value) { backlash = value; }
    public Settings GetSettings() {
      return new Settings { Speed = settings.Speed, Mode = settings.Mode };
    }
    public void SetSettings(Settings value) { settings = value; }
    private JogParams jog = new JogParams();
    public JogParams GetJogParams() { return jog.Copy(); }
    public void SetJogParams(JogParams value) { jog = value.Copy(); }
  }
  public class FlipperStatus { public bool IsInMotion { get { return false; } } }
  public class Flipper {  // the members a filter flipper's move_to() uses
    public uint Target;
    public bool IsEnabled { get { return true; } }
    public FlipperStatus Status { get { return new FlipperStatus(); } }
    public void ClearDeviceExceptions() {}
    public void ThrowLastDeviceException() {}
    public int SetPosition(uint position, System.Action<ulong> done) {
      Target = position; done(7); return 7;
    }
  }
  public class Profile {
    public decimal MaxVelocity { get; set; }
    public decimal Acceleration { get; set; }
  }
  public class JogParams {
    private Profile profile = new Profile { MaxVelocity = 2m, Acceleration = 4m };
    public JogModes JogMode { get; set; }  // 0 unless set, as Kinesis' K10CR1
    public Mode StopMode { get; set; }
    public decimal StepSize { get; set; }
    public Profile VelocityParams { get { return profile; } }  // read-only, as Kinesis'
    public JogParams Copy() {
      JogParams c = new JogParams {
        JogMode = JogMode, StopMode = StopMode, StepSize = StepSize };
      c.profile = new Profile {
        MaxVelocity = profile.MaxVelocity, Acceleration = profile.Acceleration };
      return c;
    }
  }
}
"""


@pytest.fixture(scope="module")
def assembly() -> Any:  # a .NET Assembly
    clr.AddReference("System")
    from Microsoft.CSharp import CSharpCodeProvider
    from System.CodeDom.Compiler import CompilerParameters

    parameters = CompilerParameters()
    parameters.GenerateInMemory = True
    result = CSharpCodeProvider().CompileAssemblyFromSource(parameters, SOURCE)
    assert result.Errors.Count == 0
    return result.CompiledAssembly


class _Host(Instrument):
    decimal_as_float: bool = True  # as read by DotNetParameter

    def __init__(self, name: str, device: Any, **kwargs: Any) -> None:
        super().__init__(name, **kwargs)
        self.device = device

    def _dotnet_bound_object(self) -> Any:
        return self.device

    def _dotnet_write_bound_object(self, dotnet_object: Any) -> None:
        pass


@pytest.fixture
def host(assembly: Any) -> Iterator[_Host]:
    instrument = _Host(
        "dotnet_integration_test", assembly.CreateInstance("BindingTest.Device")
    )
    yield instrument
    instrument.close()


def test_property_decimal_round_trip_culture_invariant(host: _Host) -> None:
    host.add_parameter(
        "position", parameter_class=DotNetParameter, dotnet_property="Position"
    )
    host.position(1e-5)
    assert host.position() == 1e-5
    host.position(2.5)
    assert host.position() == 2.5
    assert isinstance(host.position(), float)


def test_decimal_mode_returns_decimal(host: _Host) -> None:
    host.decimal_as_float = False
    host.add_parameter(
        "position", parameter_class=DotNetParameter, dotnet_property="Position"
    )
    host.position(Decimal("0.1"))
    assert host.position() == Decimal("0.1")
    host.position(0.5)  # floats accepted too
    assert host.position() == Decimal("0.5")


def test_getter_setter_methods(host: _Host) -> None:
    host.add_parameter(
        "backlash",
        parameter_class=DotNetParameter,
        dotnet_getter="GetBacklash",
        dotnet_setter="SetBacklash",
    )
    assert host.backlash() == 0.25
    host.backlash(0.75)
    assert host.backlash() == 0.75
    assert host.backlash.dotnet_member == "Device.GetBacklash() / SetBacklash()"


def test_read_only_property_is_not_settable(host: _Host) -> None:
    host.add_parameter(
        "enabled", parameter_class=DotNetParameter, dotnet_property="Enabled"
    )
    assert host.enabled() is True
    assert not host.enabled.settable
    with pytest.raises(
        NotImplementedError
    ):  # qcodes' behaviour for read-only parameters
        host.enabled(False)


def test_set_cmd_false_makes_writable_member_read_only(host: _Host) -> None:
    host.add_parameter(
        "position",
        parameter_class=DotNetParameter,
        dotnet_property="Position",
        set_cmd=False,
    )
    assert not host.position.settable


def test_settable_decimal_cache_reads_what_dotnet_holds(host: _Host) -> None:
    # Kinesis rounds what is set to the stage's units, as Step does to 0.01.
    host.dotnet_decimals_read_back = True  # type: ignore[attr-defined]  # as Kinesis
    host.add_parameter("step", parameter_class=DotNetParameter, dotnet_property="Step")
    host.step(0.1234)
    assert host.step.cache() == 0.12
    assert host.step.get_latest() == 0.12


def test_decimal_max_val_age_only_by_default_and_only_when_settable(
    host: _Host,
) -> None:
    host.dotnet_decimals_read_back = True  # type: ignore[attr-defined]  # as Kinesis
    host.add_parameter("step", parameter_class=DotNetParameter, dotnet_property="Step")
    host.add_parameter(
        "kept",
        parameter_class=DotNetParameter,
        dotnet_property="Step",
        max_val_age=60,
    )
    host.add_parameter(
        "read_only",
        parameter_class=DotNetParameter,
        dotnet_property="Step",
        set_cmd=False,
    )
    assert host.step.cache.max_val_age == 0
    assert host.kept.cache.max_val_age == 60
    assert host.read_only.cache.max_val_age is None


def test_decimal_cache_is_qcodes_default_unless_the_instrument_reads_back(
    host: _Host,
) -> None:
    # Another vendor's API may query the device on every read.
    host.add_parameter("step", parameter_class=DotNetParameter, dotnet_property="Step")
    assert host.step.cache.max_val_age is None


def test_the_kinesis_instruments_read_decimals_back() -> None:
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.kinesis_dotnet import (
        KinesisDotNetDevice,
    )

    assert KinesisDotNetDevice.dotnet_decimals_read_back


def test_value_is_fetched_on_every_access(host: _Host) -> None:
    host.add_parameter("bits", parameter_class=DotNetParameter, dotnet_property="Bits")
    host.bits()
    host.bits()
    host.bits()
    assert host.device.StatusReads == 3
    assert host.bits() == 0x80000400


@pytest.mark.parametrize(
    "binding, message",
    [
        (dict(dotnet_property="Positon"), "no property Positon"),
        (
            dict(dotnet_getter="GetBacklash", dotnet_setter="SetBaclash"),
            "no method SetBaclash",
        ),
        (dict(dotnet_getter="GetBaklash"), "no method GetBaklash"),
    ],
)
def test_typos_fail_at_construction(
    host: _Host, binding: dict[str, str], message: str
) -> None:
    with pytest.raises(AttributeError, match=message):
        host.add_parameter("broken", parameter_class=DotNetParameter, **binding)


def test_settings_copy_written_back_through_sink(host: _Host) -> None:
    device = host.device
    settings = DotNetObjectModule(
        host,
        "settings",
        dotnet_read_object=device.GetSettings,
        dotnet_write_object=device.SetSettings,
    )
    host.add_submodule("settings", settings)
    settings.add_parameter(
        "speed", parameter_class=DotNetParameter, dotnet_property="Speed"
    )
    settings.add_parameter(
        "mode", parameter_class=DotNetParameter, dotnet_property="Mode"
    )
    assert settings.speed() == 1.5
    settings.speed(3.0)
    assert settings.speed() == 3.0  # written back, not lost in a copy
    assert device.GetSettings().Speed.ToString() in ("3", "3.0", "3,0")


def test_enum_mapping_generated_from_the_dll(host: _Host) -> None:
    device = host.device
    settings = DotNetObjectModule(
        host,
        "settings",
        dotnet_read_object=device.GetSettings,
        dotnet_write_object=device.SetSettings,
    )
    host.add_submodule("settings", settings)
    settings.add_parameter(
        "mode", parameter_class=DotNetParameter, dotnet_property="Mode"
    )
    assert settings.mode.val_mapping == {"Off": 0, "Single": 2, "Continuous": 5}
    assert settings.mode() == "Single"
    settings.mode("Continuous")
    assert settings.mode() == "Continuous"
    with pytest.raises(ValueError):
        settings.mode("Multiple")


class _Limits:
    """The stage limits ``JogParameters`` reads its units and ranges from."""

    def length_units(self) -> str:
        return "mm"

    def velocity_units(self) -> str:
        return "mm/s"

    def acceleration_units(self) -> str:
        return "mm/s²"

    def velocity_maximum(self) -> float:
        return 10.0

    def acceleration_maximum(self) -> float:
        return 10.0


def test_jog_velocity_is_written_back_with_the_jog_settings(host: _Host) -> None:
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.GenericMotorCLI_ControlParameters import (  # noqa: E501  # the name
        JogParameters,
    )

    host.dotnet_handle = host.device  # type: ignore[attr-defined]  # a stand-in
    host.advanced_motor_limits = _Limits()  # type: ignore[attr-defined]  # a stand-in
    host._stage_maximum = lambda unit_type: 10.0  # type: ignore[attr-defined]  # loaded
    jog = JogParameters(host)  # type: ignore[arg-type]  # a stand-in motor
    assert jog.max_velocity() == 2.0
    jog.max_velocity(7.5)
    jog.acceleration(3.0)
    profile = host.device.GetJogParams().VelocityParams  # a fresh copy
    assert from_dotnet_decimal(profile.MaxVelocity) == 7.5
    assert from_dotnet_decimal(profile.Acceleration) == 3.0
    assert jog.max_velocity.cache() == 7.5


@pytest.mark.parametrize(
    ("binding", "value", "expected"),
    [
        (dict(dotnet_property="Count"), np.int64(3), 3),
        (dict(dotnet_property="Ratio"), np.float32(0.5), 0.5),
        (dict(dotnet_property="Ratio"), Decimal("0.25"), 0.25),
        (dict(dotnet_getter="GetLocked", dotnet_setter="SetLocked"), np.bool_(1), True),
    ],
)
def test_numpy_and_decimal_values_reach_dotnet(
    host: _Host, binding: dict[str, str], value: Any, expected: Any
) -> None:
    host.add_parameter("member", parameter_class=DotNetParameter, **binding)
    host.member(value)
    assert host.member() == expected


class _Position:
    vals = Ints(1, 2)
    validate = vals.validate


class _Flipper(GenericSimpleMotorCLI):
    """The simple motor's methods on the C# flipper (no qcodes instrument)."""

    full_name = "flipper"
    _polling_rate_ms = 50

    def __init__(self, device: Any) -> None:
        self._device = device
        self._motions = set()
        self._motions_lock = threading.Lock()
        self.position = _Position()  # type: ignore[assignment]  # a fake parameter


def test_a_flipper_moves_to_a_numpy_position(assembly: Any) -> None:
    flipper = _Flipper(assembly.CreateInstance("BindingTest.Flipper"))
    assert flipper.move_to(np.int64(2)).result(timeout=1) == 7
    assert flipper.dotnet_handle.Target == 2


def test_a_binding_error_is_raised_once_with_its_message(host: _Host) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # qcodes warns when it retries a TypeError
        with pytest.raises(ValueError, match="exactly one"):
            host.add_parameter(
                "broken",
                parameter_class=DotNetParameter,
                dotnet_property="Position",
                dotnet_getter="GetBacklash",
            )


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_decimal_numbers_refuse_what_dotnet_decimal_cannot_hold(value: float) -> None:
    with pytest.raises(ValueError):  # nan fails the range check already
        DecimalNumbers().validate(value)


@pytest.mark.parametrize(("minimum", "maximum"), [(1, 1), (0, 0), (2, 1)])
def test_ints_within_limits_that_make_no_range_are_unlimited(
    minimum: int, maximum: int
) -> None:
    ints_within(minimum, maximum).validate(5)


def test_ints_within_a_range() -> None:
    validator = ints_within(1, 2)
    validator.validate(2)
    with pytest.raises(ValueError):
        validator.validate(3)


@pytest.mark.parametrize("maximum", [None, 0.0, -1.0])
def test_positive_numbers_without_a_maximum_refuse_only_zero_and_below(
    maximum: float | None,
) -> None:
    validator = positive_decimal_numbers_up_to(maximum)
    validator.validate(1e6)
    validator.validate(Decimal("0.001"))
    for value in (0, 0.0, Decimal(0), -0.1):
        with pytest.raises(ValueError):
            validator.validate(value)


def test_positive_numbers_up_to_a_maximum() -> None:
    validator = positive_decimal_numbers_up_to(0.4)
    validator.validate(0.4)
    with pytest.raises(ValueError):
        validator.validate(0.45)
    with pytest.raises(ValueError, match="above 0"):
        validator.validate(0)
    assert repr(validator) == "<PositiveDecimalNumbers 0<v<=0.4>"


def test_jog_velocity_refuses_zero(host: _Host) -> None:
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.GenericMotorCLI_ControlParameters import (  # noqa: E501  # the name
        JogParameters,
    )

    host.dotnet_handle = host.device  # type: ignore[attr-defined]  # a stand-in
    host.advanced_motor_limits = _Limits()  # type: ignore[attr-defined]  # a stand-in
    host._stage_maximum = lambda unit_type: 10.0  # type: ignore[attr-defined]  # loaded
    jog = JogParameters(host)  # type: ignore[arg-type]  # a stand-in motor
    for parameter in (jog.max_velocity, jog.acceleration):
        with pytest.raises(ValueError, match="above 0"):
            parameter(0)


def test_jog_mode_reads_undefined_and_refuses_to_set_it(host: _Host) -> None:
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.GenericMotorCLI_ControlParameters import (  # noqa: E501  # the name
        JogParameters,
    )

    host.dotnet_handle = host.device  # type: ignore[attr-defined]  # a stand-in
    host.advanced_motor_limits = _Limits()  # type: ignore[attr-defined]  # a stand-in
    host._stage_maximum = lambda unit_type: 10.0  # type: ignore[attr-defined]  # loaded
    jog = JogParameters(host)  # type: ignore[arg-type]  # a stand-in motor
    assert jog.jog_mode() == "Undefined"
    with pytest.raises(ValueError):
        jog.jog_mode("Undefined")
    jog.jog_mode("SingleStep")
    assert jog.jog_mode() == "SingleStep"


def _undefined(host: _Host, number: int) -> None:
    """Make the fixture's ``Policy`` report a value ``Mode`` doesn't define."""
    from System import Enum

    host.device.Policy = Enum.ToObject(host.device.Policy.GetType(), number)


def test_a_value_the_enum_does_not_define_reads_and_snapshots(
    host: _Host, caplog: pytest.LogCaptureFixture
) -> None:
    host.add_parameter(
        "policy", parameter_class=DotNetParameter, dotnet_property="Policy"
    )
    _undefined(host, 16)
    with caplog.at_level(logging.WARNING):
        assert host.policy() == "UNDEFINED_16"
        assert host.policy() == "UNDEFINED_16"
        snapshot = host.snapshot(update=True)["parameters"]["policy"]
    assert snapshot["value"] == "UNDEFINED_16"
    assert snapshot["raw_value"] == 16
    warnings_logged = [r for r in caplog.records if "UNDEFINED_16" in r.getMessage()]
    assert len(warnings_logged) == 1  # once per parameter and value
    assert "Could not update" not in caplog.text


def test_an_undefined_value_cannot_be_set(host: _Host) -> None:
    host.add_parameter(
        "policy", parameter_class=DotNetParameter, dotnet_property="Policy"
    )
    with pytest.raises(ValueError):
        host.policy("UNDEFINED_16")
    host.policy("Continuous")
    assert host.policy() == "Continuous"


def test_a_named_undefined_value_and_an_unnamed_one(host: _Host) -> None:
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.GenericMotorCLI_ControlParameters import (  # noqa: E501  # the name
        JogParameters,
    )

    host.dotnet_handle = host.device  # type: ignore[attr-defined]  # a stand-in
    host.advanced_motor_limits = _Limits()  # type: ignore[attr-defined]  # a stand-in
    host._stage_maximum = lambda unit_type: 10.0  # type: ignore[attr-defined]  # loaded
    jog = JogParameters(host)  # type: ignore[arg-type]  # a stand-in motor
    assert jog.jog_mode() == "Undefined"  # 0, named by the C API
    from System import Enum

    settings = host.device.GetJogParams()
    settings.JogMode = Enum.ToObject(settings.JogMode.GetType(), 7)
    host.device.SetJogParams(settings)
    assert jog.jog_mode() == "UNDEFINED_7"


def test_an_explicit_mapping_falls_back_for_a_value_it_lacks(host: _Host) -> None:
    host.add_parameter(
        "policy",
        parameter_class=DotNetParameter,
        dotnet_property="Policy",
        val_mapping={"Off": 0, "Single": 2, "Continuous": 5, "Extra": 9},
    )
    _undefined(host, 9)
    assert host.policy() == "Extra"
    _undefined(host, 16)
    assert host.policy() == "UNDEFINED_16"
    host.policy("Extra")  # an explicit name stays settable


def test_a_flags_enum_needs_a_mapping(host: _Host) -> None:
    with pytest.raises(ValueError, match=r"\[Flags\] enum"):
        host.add_parameter(
            "leds", parameter_class=DotNetParameter, dotnet_property="Leds"
        )
    host.add_parameter(
        "leds",
        parameter_class=DotNetParameter,
        dotnet_property="Leds",
        val_mapping={"None": 0, "Move": 1, "Limit": 2, "Both": 3},
    )
    assert host.leds() == "None"


@pytest.mark.parametrize(("stage_maximum", "accepted"), [(None, True), (10.0, False)])
def test_jog_velocity_is_bounded_only_by_limits_kinesis_loaded(
    host: _Host, stage_maximum: float | None, accepted: bool
) -> None:
    # A K10CR1 jogs at 15 deg/s while its moves run at 10 (stage database).
    from qcodes_contrib_drivers.drivers.Thorlabs.private.DotNetAPI.GenericMotorCLI_ControlParameters import (  # noqa: E501  # the name
        JogParameters,
    )

    host.dotnet_handle = host.device  # type: ignore[attr-defined]  # a stand-in
    host.advanced_motor_limits = _Limits()  # type: ignore[attr-defined]  # moves: 10
    host._stage_maximum = lambda unit_type: stage_maximum  # type: ignore[attr-defined]  # a stand-in
    jog = JogParameters(host)  # type: ignore[arg-type]  # a stand-in motor
    if accepted:
        jog.max_velocity(15)
        assert jog.max_velocity() == 15
    else:
        with pytest.raises(ValueError):
            jog.max_velocity(15)


def test_extra_names_combine_with_an_explicit_mapping(host: _Host) -> None:
    host.add_parameter(
        "policy",
        parameter_class=DotNetParameter,
        dotnet_property="Policy",
        val_mapping={"off": 0, "on": 2},
        dotnet_undefined_values={"Unset": 7},
    )
    host.policy("on")
    assert host.policy() == "on"
    with pytest.raises(ValueError):
        host.policy("Single")  # a name of the .NET enum, not of the mapping
    with pytest.raises(ValueError):
        host.policy("Unset")
    _undefined(host, 7)
    assert host.policy() == "Unset"


def test_an_explicit_mapping_of_none_reflects_the_enum(host: _Host) -> None:
    host.add_parameter(
        "policy",
        parameter_class=DotNetParameter,
        dotnet_property="Policy",
        val_mapping=None,
    )
    host.policy("Continuous")
    assert host.policy() == "Continuous"


@pytest.mark.parametrize("maximum", [None, 0.4])
def test_positive_numbers_give_valid_values(maximum: float | None) -> None:
    validator = positive_decimal_numbers_up_to(maximum)
    for value in validator.valid_values:
        validator.validate(value)
