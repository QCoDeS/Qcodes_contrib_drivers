"""Copy of ``HP/private/int_flag_parsers.py``: change all copies together.

They're kept in sync by hand until the helper moves to qcodes core.

Map bit-field registers to lists of bit names.

Registers are status bytes, event registers and enable masks; this is in the spirit of
``qcodes.parameters.create_on_off_val_mapping``.

Define the register's bits as an :class:`enum.IntFlag`, the settable bits as
a constant right below it, and spread the result of
:func:`create_int_flag_parsers` into ``add_parameter``::

    class StatusByte(IntFlag, boundary=STRICT):
        MESSAGE_AVAILABLE = 1 << 4
        REQUEST_SERVICE = 1 << 6

    SERVICE_REQUEST_ENABLE_SETTABLE = StatusByte.MESSAGE_AVAILABLE

    self.add_parameter('status', get_cmd='*STB?',
                       **create_int_flag_parsers(StatusByte))
    self.add_parameter(
        'status_mask', get_cmd='*SRE?', set_cmd='*SRE {}',
        **create_int_flag_parsers(
            StatusByte, settable=SERVICE_REQUEST_ENABLE_SETTABLE))

``settable`` decides what can be set:

* not given: decode only, every set is rejected;
* a combination of bits: an allow-list, only these bits can be set;
* the flag class itself: all bits the class defines can be set.

The parameter then

* accepts only a list of bit names (e.g. from a YAML config; ``[]`` clears
  all bits), so what is set has the same shape as what is read, also in the
  cache and the snapshot; ints and flags are rejected, convert them with
  :func:`int_flag_names` (or ``[StatusByte.X.name]``);
* returns a list of bit names in bit order, so dataset snapshots stay
  readable; bits the class does not define are returned as ``'BIT_<n>'``,
  never dropped;
* lists the settable names in ``param.vals``, and rejects unknown names
  and non-settable bits before anything is sent.

Bit names are the class's single-bit members only; multi-bit aliases (e.g.
``ANY_ERROR = A | B``) are not accepted as input. The behaviour does not
depend on the ``IntFlag``'s ``boundary`` setting.
"""

from __future__ import annotations

from enum import IntFlag
from functools import reduce
from operator import or_
from typing import Any

from qcodes.validators import Nothing, Validator


def _single_bit_names(flag_type: type[IntFlag]) -> dict[int, str]:
    """Bit value -> name, for the class's canonical single-bit members."""
    return {
        int(member): member.name
        for member in flag_type
        if member.name is not None and int(member).bit_count() == 1
    }


def _bit_numbers(value: int) -> list[int]:
    return [n for n in range(value.bit_length()) if value >> n & 1]


def _register_value(raw: Any) -> int:
    """Instrument reply to int; accepts '37', ' 37' and '+3.700000E+01'."""
    try:
        return int(raw)
    except ValueError:
        value = float(raw)
        if not value.is_integer():
            raise ValueError(f"register value is not an integer: {raw!r}") from None
        return int(value)


def int_flag_names(flag_type: type[IntFlag], value: int) -> list[str]:
    """Return the names of the bits set in ``value``, in bit order (bit 0 first).

    Bits that ``flag_type`` does not define are returned as ``'BIT_<n>'``,
    so nothing the instrument reports is lost (e.g. in a snapshot).

    Args:
        flag_type: The ``IntFlag`` defining the register's bits.
        value: The register value, e.g. ``int`` of the instrument's reply, or a
            ``flag_type`` value.

    Raises:
        TypeError: ``value`` is a ``bool``, a float, or a flag of another class.
        ValueError: ``value`` is negative, which no register holds.
    """
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or (isinstance(value, IntFlag) and not isinstance(value, flag_type))
    ):
        raise TypeError(
            f"a register value is an int or a {flag_type.__name__}, got {value!r}"
        )
    if value < 0:
        raise ValueError(f"a register value isn't negative, got {value}")
    names = _single_bit_names(flag_type)
    return [names.get(1 << n, f"BIT_{n}") for n in _bit_numbers(int(value))]


class IntFlagNames(Validator[Any]):
    """Validator for a settable bit-field register.

    It accepts only a list of bit names (see :meth:`to_int`).

    Args:
        flag_type: The ``IntFlag`` defining the register's bits.
        settable: Allow-list of the bits that may be set (a combination of
            ``flag_type`` bits), or ``flag_type`` itself for all defined bits.
            Defined bits outside it are read-only through this register.
    """

    def __init__(
        self,
        flag_type: type[IntFlag],
        settable: IntFlag | type[IntFlag],
    ) -> None:
        """The validator; arguments as in the class docstring."""
        self._flag_type = flag_type
        self._names = _single_bit_names(flag_type)
        self._defined = reduce(or_, self._names, 0)
        if settable is flag_type:
            self._settable = self._defined
        elif isinstance(settable, flag_type):
            self._settable = int(settable) & self._defined
        else:
            raise TypeError(
                f"settable must be a {flag_type.__name__} value or the class "
                f"{flag_type.__name__} itself, got {settable!r}"
            )
        # Lists of names, as validate() takes; not bare names.
        names = self.names
        self._valid_values = ([], names[:1]) if names else ([],)

    @property
    def names(self) -> list[str]:
        """Names of the settable bits."""
        return int_flag_names(self._flag_type, self._settable)

    def to_int(self, value: Any) -> int:
        """Convert a list of bit names to the register value it stands for.

        Args:
            value: A list of bit names, e.g. from a YAML config:
                ``['MESSAGE_AVAILABLE']``; ``[]`` clears all bits.

        Raises:
            TypeError: For anything but a list of strings. Ints and flags are
                not accepted, so the cached value (and the snapshot) is always
                a list of names, as a get returns; convert them with
                ``int_flag_names(flag_type, value)``.
            ValueError: For an unknown bit name.
        """
        if not isinstance(value, list):
            hint = (
                f", e.g. [{value!r}]"
                if isinstance(value, str)
                else f"; convert with int_flag_names({self._flag_type.__name__}, value)"
                if isinstance(value, int)
                else ""
            )
            raise TypeError(
                f"bit names must be given as a list{hint}, got "
                f"{type(value).__name__} {value!r}"
            )
        if not all(isinstance(name, str) for name in value):
            raise TypeError(
                f"a list of bit names must contain only strings, got {value!r}"
            )
        bits = {name: bit for bit, name in self._names.items()}
        unknown = [name for name in value if name not in bits]
        if unknown:
            raise ValueError(
                f"unknown {self._flag_type.__name__} bit(s) {unknown}; "
                f"valid: {list(bits)}"
            )
        return reduce(or_, (bits[name] for name in value), 0)

    def to_raw(self, value: Any) -> int:
        """Convert a validated ``value`` to the int sent to the instrument."""
        return self.to_int(value)

    def validate(self, value: Any, context: str = "") -> None:
        """Raise unless ``value`` is a list of names of settable bits."""
        raw = self.to_int(value)  # names only, so no undefined bits
        read_only = raw & ~self._settable
        if read_only:
            raise ValueError(
                f"read-only bits cannot be set: "
                f"{int_flag_names(self._flag_type, read_only)}; {context}"
            )

    def __repr__(self) -> str:
        """The flag class and the bit names."""
        return f"<IntFlagNames {self._flag_type.__name__}: {self.names}>"


def create_int_flag_parsers(
    flag_type: type[IntFlag],
    settable: IntFlag | type[IntFlag] | None = None,
) -> dict[str, Any]:
    """Return ``vals``, ``get_parser`` and (for settable registers) ``set_parser``.

    They're for a bit-field parameter, to be spread into ``add_parameter``.

    Args:
        flag_type: The ``IntFlag`` defining the register's bits.
        settable: ``None`` (default) for a register that is only read: every
            set is rejected. A combination of ``flag_type`` bits as an
            allow-list, or ``flag_type`` itself to allow all defined bits.
    """
    parsers: dict[str, Any] = {
        "get_parser": lambda raw: int_flag_names(flag_type, _register_value(raw)),
    }
    if settable is None:
        parsers["vals"] = Nothing(f"{flag_type.__name__} register is read-only")
    else:
        vals = IntFlagNames(flag_type, settable)
        parsers["vals"] = vals
        parsers["set_parser"] = vals.to_raw
    return parsers
