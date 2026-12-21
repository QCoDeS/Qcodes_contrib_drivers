"""Integrate .NET APIs into qcodes, via pythonnet.

Parameters bound to members of .NET objects, a submodule for one .NET object, and the
conversions between .NET and Python values.

Generic: nothing here is specific to a vendor.

A parameter names the .NET member it is bound to; the object holding that
member is read again on every access, because vendor APIs often return a new
snapshot (status) or a copy (settings) each time::

    self.max_velocity = self.add_parameter(
        "max_velocity",
        parameter_class=DotNetParameter,
        dotnet_property="MaxVelocity",
    )

The object comes from the parameter's instrument or submodule:

* an instrument (or channel) provides ``_dotnet_bound_object()``, returning
  its device object (the same object as its public ``dotnet_handle``), and
  ``_dotnet_write_bound_object()``, which does nothing (the device applies
  changes directly);
* a :class:`DotNetObjectModule` reads its object with ``dotnet_read_object``
  and, for copies, writes it back with ``dotnet_write_object``.

The binding is checked when the parameter is created (the member exists; a
setter exists where the parameter is settable), and the conversion follows
the member's .NET type:

==================  =========================================================
.NET type           Python value
==================  =========================================================
``System.Decimal``  ``float`` (or ``decimal.Decimal`` if the root instrument
                    has ``decimal_as_float = False``), culture-invariant
enums               the member name (``val_mapping`` generated from the
                    enum), e.g. ``'SingleStep'``; a value the enum doesn't
                    define reads as ``'UNDEFINED_<n>'`` and can't be set
``Boolean``         ``bool``
integer types       ``int``
``Double/Single``   ``float``
``String``          ``str``
==================  =========================================================

A value set is converted by the member's .NET type (:func:`to_dotnet`), so numpy's
integer, float and bool types, which qcodes sweeps produce, reach .NET too.
"""

from __future__ import annotations

import logging
import math
import operator
import sys
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, ClassVar, cast

from qcodes.extensions.parameters import ParameterMixin
from qcodes.instrument import InstrumentBase, InstrumentModule
from qcodes.parameters import (
    DelegateParameter,
    Parameter,
    ParameterBase,
    ParameterWithSetpoints,
)
from qcodes.validators import Bool, Ints, Numbers, Strings
from qcodes.validators import Enum as EnumValidator

_log = logging.getLogger(__name__)

_DOTNET_INTEGER_TYPES = {
    "System.Byte",
    "System.SByte",
    "System.Int16",
    "System.UInt16",
    "System.Int32",
    "System.UInt32",
    "System.Int64",
    "System.UInt64",
}
_DOTNET_FLOAT_TYPES = {"System.Double", "System.Single"}


def load_pythonnet() -> Any:
    """Import pythonnet's ``clr`` module, only when a .NET driver is used.

    The drivers can then be imported on any platform, e.g. for docs and tests.

    Raises:
        OSError: Not on Windows.
        ImportError: pythonnet is not installed.
    """
    if sys.platform != "win32":
        raise OSError(".NET instrument drivers only work on Windows.")
    try:
        import clr
    except ImportError as error:
        raise ImportError(
            "The .NET instrument drivers need pythonnet: pip install pythonnet"
        ) from error
    return clr


class DecimalNumbers(Numbers):
    """``Numbers`` that also accepts ``decimal.Decimal``, and only finite values.

    ``Decimal`` for ``decimal_as_float=False``. ``inf`` and ``nan`` are refused,
    since ``System.Decimal`` has neither.
    """

    validtypes = (*Numbers.validtypes, Decimal)  # type: ignore[assignment]  # widens the base's

    def validate(self, value: Any, context: str = "") -> None:
        """As ``Numbers``, and refuse ``inf`` and ``nan``.

        Raises:
            ValueError: ``value`` is out of range, infinite or not a number.
        """
        super().validate(value, context)
        if not math.isfinite(value):
            raise ValueError(f"{value!r} is not a finite number; {context}")


def decimal_numbers_within(minimum: float, maximum: float) -> DecimalNumbers:
    """``DecimalNumbers`` from ``minimum`` to ``maximum`` as reported by an API.

    Without limits if they make no range (e.g. 0 to 0 from a device that is not
    configured yet).
    """
    if maximum > minimum:
        return DecimalNumbers(minimum, maximum)
    return DecimalNumbers()


class PositiveDecimalNumbers(DecimalNumbers):
    """``DecimalNumbers`` above 0, up to ``max_value`` if given.

    For values a vendor API refuses at 0, such as a velocity.
    """

    def __init__(self, max_value: float | None = None) -> None:
        """Arguments as in the class docstring; no maximum if ``None``."""
        super().__init__(0, float("inf") if max_value is None else max_value)
        # Numbers gives (0, max); 0 is refused here (qcodes asks for valid values)
        self._valid_values = (1.0 if max_value is None else max_value,)

    def validate(self, value: Any, context: str = "") -> None:
        """As ``DecimalNumbers``, and refuse 0.

        Raises:
            ValueError: ``value`` is 0, out of range, infinite or not a number.
        """
        super().validate(value, context)
        if value == 0:
            raise ValueError(f"{value!r} must be above 0; {context}")

    def __repr__(self) -> str:
        """The range, open at 0."""
        maximum = "" if math.isinf(self._max_value) else f"<={self._max_value}"
        return f"<PositiveDecimalNumbers 0<v{maximum}>"


def positive_decimal_numbers_up_to(maximum: float | None) -> PositiveDecimalNumbers:
    """:class:`PositiveDecimalNumbers` up to ``maximum`` as reported by an API.

    Without a maximum if it's ``None`` or not above 0 (a device that is not
    configured yet).
    """
    if maximum is not None and maximum > 0:
        return PositiveDecimalNumbers(maximum)
    return PositiveDecimalNumbers()


def ints_within(minimum: int, maximum: int) -> Ints:
    """``Ints`` from ``minimum`` to ``maximum`` as reported by an API.

    Without limits if they make no range, as :func:`decimal_numbers_within`.
    """
    if maximum > minimum:
        return Ints(minimum, maximum)
    return Ints()


def from_dotnet_decimal(value: Any, as_float: bool = True) -> float | Decimal:
    """``System.Decimal`` to ``float`` or ``decimal.Decimal``, culture-invariant."""
    from System.Globalization import CultureInfo

    text = value.ToString(CultureInfo.InvariantCulture)
    return float(text) if as_float else Decimal(text)


def to_dotnet_decimal(value: float | Decimal) -> Any:
    """``float``, ``int`` or ``decimal.Decimal`` to ``System.Decimal``.

    Culture-invariant.
    """
    from System import Decimal as DotNetDecimal
    from System.Globalization import CultureInfo, NumberStyles

    text = format(Decimal(str(value)), "f")  # no exponent: 1e-05 -> 0.00001
    return DotNetDecimal.Parse(text, NumberStyles.Number, CultureInfo.InvariantCulture)


def to_dotnet(value: Any, dotnet_type: Any) -> Any:
    """``value`` as the .NET type ``dotnet_type`` (a ``System.Type``) takes it.

    pythonnet matches only Python's own ``int``, ``float`` and ``bool`` to .NET's
    numeric and Boolean types, and refuses numpy's (``np.int64`` from
    ``ArraySweep``), so the value is converted first. An enum takes its number,
    ``System.Decimal`` goes through :func:`to_dotnet_decimal`.

    Raises:
        TypeError: No conversion to ``dotnet_type``, or an integer type and a
            value that isn't an integer.
    """
    type_name = dotnet_type.FullName
    if dotnet_type.IsEnum:
        from System import Enum

        return Enum.ToObject(dotnet_type, int(value))
    if type_name == "System.Decimal":
        return to_dotnet_decimal(value)
    if type_name in _DOTNET_INTEGER_TYPES:
        return operator.index(value)
    if type_name in _DOTNET_FLOAT_TYPES:
        return float(value)
    if type_name == "System.Boolean":
        return bool(value)
    if type_name == "System.String":
        return str(value)
    raise TypeError(f"no conversion to .NET type {type_name}")


def dotnet_enum_mapping(dotnet_type: Any) -> dict[str, int]:
    """Member name -> value of a .NET enum type, for ``val_mapping``."""
    from System import Enum

    return {
        str(name): int(value)
        for name, value in zip(
            Enum.GetNames(dotnet_type), Enum.GetValues(dotnet_type), strict=True
        )
    }


class _UndefinedNames(dict[int, str]):
    """An inverse ``val_mapping`` that names every number it lacks.

    ``'UNDEFINED_<n>'``, so a value a .NET enum doesn't define still reads, and
    snapshots keep it.
    """

    def __missing__(self, number: int) -> str:
        if isinstance(number, int) and not isinstance(number, bool):
            return f"UNDEFINED_{number}"
        raise KeyError(number)

    def __contains__(self, number: object) -> bool:
        return isinstance(number, int) and not isinstance(number, bool)

    def defines(self, number: int) -> bool:
        """Whether the mapping itself names ``number``."""
        return dict.__contains__(self, number)


def _is_flags_enum(dotnet_type: Any) -> bool:
    """Whether a .NET enum type carries ``[Flags]`` (values combine as bits)."""
    return any(
        attribute.GetType().FullName == "System.FlagsAttribute"
        for attribute in dotnet_type.GetCustomAttributes(False)
    )


def dotnet_find_method(dotnet_type: Any, name: str, parameter_count: int) -> Any:
    """The method ``name`` of ``dotnet_type`` with ``parameter_count`` parameters."""
    candidates = [
        m
        for m in dotnet_type.GetMethods()
        if m.Name == name and len(m.GetParameters()) == parameter_count
    ]
    if not candidates:
        raise AttributeError(
            f"{dotnet_type.FullName} has no method {name} with "
            f"{parameter_count} parameter(s)"
        )
    return candidates[0]


class DotNetParameterMixin(ParameterMixin):
    """Bind a parameter to a member of a .NET object, read on every access.

    Args:
        dotnet_property: Name of a .NET property (read, and written if it has
            a setter).
        dotnet_getter: Name of a .NET method without arguments returning the
            value (instead of a property), e.g. ``'GetBacklash'``.
        dotnet_setter: Name of a .NET method taking the value, e.g.
            ``'SetBacklash'``; or a Python callable taking the parameter's raw
            value (e.g. to start a move), for members whose setting is not a
            plain .NET setter.
        dotnet_read_object: Callable returning the .NET object; default: the
            instrument's ``_dotnet_bound_object``.
        dotnet_write_object: Callable writing a modified object back (settings
            copies); default: the instrument's ``_dotnet_write_bound_object``.
        dotnet_undefined_values: For an enum member: names a source gives for
            values the device reports but the .NET enum doesn't define, readable
            and never settable, e.g. ``{'Undefined': 0}``. Other values the
            mapping lacks read as ``'UNDEFINED_<n>'``, with a logged warning, and
            can't be set either.

    Pass ``set_cmd=False`` to make a writable member read-only. A settable
    ``System.Decimal`` member gets ``max_val_age=0`` unless given, if the root
    instrument sets ``dotnet_decimals_read_back = True``: for an API that rounds
    what is set and reads from memory, such as Kinesis, the cache then reads what
    the API holds, not what was asked. Otherwise qcodes' cache applies,
    since with an API whose reads query the device each cache read would be a query.

    Raises:
        AttributeError: The member or setter does not exist on the object's
            .NET type.
        ValueError: The member's .NET type has no conversion here, or the
            arguments name no member or no object. Not ``TypeError``, which
            qcodes' ``add_parameter`` retries without the keywords, with a
            warning that hides the message.
    """

    _COMPATIBLE_BASES: ClassVar[list[type[ParameterBase]]] = [
        Parameter,
        ParameterWithSetpoints,
    ]
    _INCOMPATIBLE_BASES: ClassVar[list[type[ParameterBase]]] = [DelegateParameter]

    def __init__(
        self,
        *args: Any,
        dotnet_property: str | None = None,
        dotnet_getter: str | None = None,
        dotnet_setter: str | Callable[[Any], None] | None = None,
        dotnet_read_object: Callable[[], Any] | None = None,
        dotnet_write_object: Callable[[Any], None] | None = None,
        dotnet_undefined_values: Mapping[str, int] | None = None,
        **kwargs: Any,
    ) -> None:
        """Arguments as in the class docstring."""
        if (dotnet_property is None) == (dotnet_getter is None):
            raise ValueError("give exactly one of dotnet_property and dotnet_getter")
        instrument = kwargs.get("instrument")
        if dotnet_read_object is None:
            if instrument is None:
                raise ValueError(
                    "a .NET parameter needs dotnet_read_object or an instrument"
                )
            dotnet_read_object = instrument._dotnet_bound_object
        self._dotnet_read_object: Callable[[], Any] = dotnet_read_object
        self._dotnet_write_object: Callable[[Any], None] | None = (
            dotnet_write_object
            or getattr(instrument, "_dotnet_write_bound_object", None)
        )
        self._dotnet_property = dotnet_property
        self._dotnet_getter = dotnet_getter
        self._dotnet_setter = dotnet_setter
        read_only = kwargs.get("set_cmd") is False

        dotnet_type = self._dotnet_read_object().GetType()
        if dotnet_property is not None:
            info = dotnet_type.GetProperty(dotnet_property)
            if info is None:
                raise AttributeError(
                    f"{dotnet_type.FullName} has no property {dotnet_property}"
                )
            value_type = info.PropertyType
            writable = bool(info.CanWrite)
            member = f"{dotnet_type.Name}.{dotnet_property}"
        else:
            assert dotnet_getter is not None
            value_type = dotnet_find_method(dotnet_type, dotnet_getter, 0).ReturnType
            writable = False
            member = f"{dotnet_type.Name}.{dotnet_getter}()"
        if isinstance(dotnet_setter, str):
            dotnet_find_method(dotnet_type, dotnet_setter, 1)
            writable = True
            member += f" / {dotnet_setter}()"
        elif dotnet_setter is not None:
            writable = True
        self._dotnet_value_type = value_type
        self._dotnet_settable = writable and not read_only
        self.dotnet_member = member
        """The bound .NET member.

        For example, ``'KCubeDCServo.GetBacklash() / SetBacklash()'``.
        """

        type_name = value_type.FullName
        if value_type.IsEnum:
            if _is_flags_enum(value_type) and "val_mapping" not in kwargs:
                raise ValueError(
                    f"{member}: {type_name} is a [Flags] enum, whose values "
                    f"combine; pass val_mapping, or bind it as a bit field"
                )
            settable = kwargs.get("val_mapping") or dotnet_enum_mapping(value_type)
            kwargs["val_mapping"] = {**settable, **(dotnet_undefined_values or {})}
        elif (
            self._dotnet_settable
            and "vals" not in kwargs
            and "val_mapping" not in kwargs
        ):
            if type_name == "System.Decimal" or type_name in _DOTNET_FLOAT_TYPES:
                kwargs["vals"] = DecimalNumbers()
            elif type_name in _DOTNET_INTEGER_TYPES:
                kwargs["vals"] = Ints()
            elif type_name == "System.Boolean":
                kwargs["vals"] = Bool()
            elif type_name == "System.String":
                kwargs["vals"] = Strings()
        root = getattr(instrument, "root_instrument", instrument)
        if (
            type_name == "System.Decimal"
            and self._dotnet_settable
            and getattr(root, "dotnet_decimals_read_back", False)
        ):
            kwargs.setdefault("max_val_age", 0)  # the cache reads what the API holds
        if not (
            value_type.IsEnum
            or type_name in _DOTNET_INTEGER_TYPES
            or type_name in _DOTNET_FLOAT_TYPES
            or type_name in ("System.Decimal", "System.Boolean", "System.String")
        ):
            raise ValueError(f"{member}: no conversion for .NET type {type_name}")

        super().__init__(*args, **kwargs)
        if not self._dotnet_settable:
            self._settable = False
        if value_type.IsEnum and dotnet_undefined_values:
            # qcodes' validator from val_mapping takes every name; this one leaves
            # out the extra names, which are read only
            cast(Parameter, self).add_validator(EnumValidator(*settable))
        if value_type.IsEnum:
            parameter = cast(Parameter, self)
            parameter.inverse_val_mapping = _UndefinedNames(
                parameter.inverse_val_mapping or {}
            )
        self._undefined_seen: set[int] = set()

    def _decimal_as_float(self) -> bool:
        return getattr(
            cast(ParameterBase, self).root_instrument, "decimal_as_float", True
        )

    def get_raw(self) -> Any:
        """Read the bound member, converted to a Python value."""
        dotnet_object = self._dotnet_read_object()
        if self._dotnet_property is not None:
            value = getattr(dotnet_object, self._dotnet_property)
        else:
            value = getattr(dotnet_object, cast(str, self._dotnet_getter))()
        return self._to_python(value)

    def set_raw(self, value: Any) -> None:
        """Write ``value`` to the bound member, converted to a .NET value."""
        if callable(self._dotnet_setter):
            self._dotnet_setter(value)
            return
        dotnet_value = self._to_dotnet(value)
        dotnet_object = self._dotnet_read_object()
        if isinstance(self._dotnet_setter, str):
            getattr(dotnet_object, self._dotnet_setter)(dotnet_value)
            return
        setattr(dotnet_object, cast(str, self._dotnet_property), dotnet_value)
        if self._dotnet_write_object is not None:
            self._dotnet_write_object(dotnet_object)

    def _to_python(self, value: Any) -> Any:
        type_name = self._dotnet_value_type.FullName
        if self._dotnet_value_type.IsEnum:
            number = int(value)
            known = cast(_UndefinedNames, cast(Parameter, self).inverse_val_mapping)
            if not known.defines(number) and number not in self._undefined_seen:
                self._undefined_seen.add(number)
                _log.warning(
                    "%s: %s returned %d, which the parameter's mapping doesn't "
                    "name (the .NET enum %s; named: %s); it reads as 'UNDEFINED_%d'",
                    cast(Parameter, self).full_name,
                    self.dotnet_member,
                    number,
                    self._dotnet_value_type.Name,
                    dict(sorted(known.items())),
                    number,
                )
            return number
        if type_name == "System.Decimal":
            return from_dotnet_decimal(value, self._decimal_as_float())
        if type_name in _DOTNET_INTEGER_TYPES:
            return int(value)
        if type_name in _DOTNET_FLOAT_TYPES:
            return float(value)
        if type_name == "System.Boolean":
            return bool(value)
        return str(value)

    def _to_dotnet(self, value: Any) -> Any:
        return to_dotnet(value, self._dotnet_value_type)


class DotNetParameter[ValueT, InstrumentT: InstrumentBase | None](
    DotNetParameterMixin, Parameter[ValueT, InstrumentT]
):
    """A ``Parameter`` bound to a .NET member (see :class:`DotNetParameterMixin`)."""


class DotNetParameterWithSetpoints[ValueT, InstrumentT: InstrumentBase | None](
    DotNetParameterMixin, ParameterWithSetpoints[ValueT, InstrumentT]
):
    """A ``ParameterWithSetpoints`` bound to a .NET member."""


# qcodes' ParameterMixin appends the base class's and the mixins' docstrings to a
# subclass's, with an indented line before an unindented one, which Sphinx's
# docs build rejects. Keep the classes' own docstrings until a qcodes release
# fixes it.
DotNetParameter.__doc__ = (
    "A ``Parameter`` bound to a .NET member (see :class:`DotNetParameterMixin`)."
)
DotNetParameterWithSetpoints.__doc__ = (
    "A ``ParameterWithSetpoints`` bound to a .NET member "
    "(see :class:`DotNetParameterMixin`)."
)


class DotNetObjectModule(InstrumentModule):
    """Submodule for one .NET object, read again on every access.

    Args:
        parent: The instrument or module this belongs to.
        name: Submodule name.
        dotnet_read_object: Callable returning the .NET object, e.g.
            ``lambda: device.Status`` or ``device.GetVelocityParams``.
        dotnet_write_object: For copies: callable writing a modified object
            back, e.g. ``device.SetVelocityParams``. ``None`` if the object
            needs no write-back (read-only, or applied directly).
    """

    def __init__(
        self,
        parent: Any,
        name: str,
        dotnet_read_object: Callable[[], Any],
        dotnet_write_object: Callable[[Any], None] | None = None,
        **kwargs: Any,
    ) -> None:
        """A submodule of ``parent``; arguments as in the class docstring."""
        self._dotnet_read_object = dotnet_read_object
        self._dotnet_write_object = dotnet_write_object
        super().__init__(parent, name, **kwargs)

    def _dotnet_bound_object(self) -> Any:
        """The current .NET object (read again on every call)."""
        return self._dotnet_read_object()

    def _dotnet_write_bound_object(self, dotnet_object: Any) -> None:
        """Write a modified copy back; nothing to do without ``dotnet_write_object``."""
        if self._dotnet_write_object is not None:
            self._dotnet_write_object(dotnet_object)
