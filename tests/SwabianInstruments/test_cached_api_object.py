"""Tests for the cached API object descriptor used by the Time Tagger driver.

These do not need the Time Tagger software: the descriptor only interacts
with QCoDeS parameters on the instance it is attached to.
"""

from typing import Any

import pytest
from qcodes.instrument import Instrument
from qcodes.validators import Ints

from qcodes_contrib_drivers.drivers.SwabianInstruments.private.time_tagger import (
    cached_api_object,
)


class _DummyWithApi(Instrument):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.validated = self.add_parameter("validated", set_cmd=None, vals=Ints())
        self.unvalidated = self.add_parameter("unvalidated", set_cmd=None)
        self.calls = 0

    def _create(self) -> object:
        self.calls += 1
        return object()

    @cached_api_object(required_parameters={"validated"})
    def api(self) -> object:
        return self._create()

    @cached_api_object(required_parameters={"unvalidated"})
    def api_without_validator(self) -> object:
        return self._create()

    @cached_api_object
    def api_without_requirements(self) -> object:
        return self._create()


@pytest.fixture(name="inst")
def _make_inst() -> Any:
    inst = _DummyWithApi("dummy_with_api")
    yield inst
    inst.close()


def test_class_access_returns_descriptor() -> None:
    descriptor = _DummyWithApi.__dict__["api"]
    assert _DummyWithApi.api is descriptor


def test_uninitialized_parameter_raises(inst: Any) -> None:
    with pytest.raises(RuntimeError, match="validated"):
        inst.api
    assert inst.calls == 0


def test_object_is_cached_until_deleted(inst: Any) -> None:
    inst.validated(3)
    first = inst.api
    assert inst.api is first
    assert inst.calls == 1

    del inst.api
    assert inst.api is not first
    assert inst.calls == 2


def test_delete_without_cached_object_is_noop(inst: Any) -> None:
    del inst.api
    assert inst.calls == 0


def test_cannot_be_set(inst: Any) -> None:
    with pytest.raises(AttributeError, match="cannot be set"):
        inst.api = object()


def test_required_parameter_without_validator_warns(inst: Any) -> None:
    with pytest.warns(RuntimeWarning, match="should have a validator"):
        obj = inst.api_without_validator
    assert obj is not None
    assert inst.calls == 1


def test_without_requirements(inst: Any) -> None:
    assert inst.api_without_requirements is inst.api_without_requirements
    assert inst.calls == 1
