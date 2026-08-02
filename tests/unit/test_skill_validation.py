"""Offline coverage of the intentionally small declarative schema subset."""

from typing import Any
from uuid import uuid4

import pytest

from household_agent.errors import ErrorCode, HouseholdError
from household_agent.skills.validation import compile_object_validator


def _closed_object(properties: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties or {}, "additionalProperties": False}


def test_schema_validator_supports_defs_refs_unions_arrays_and_constraints() -> None:
    schema = _closed_object(
        {
            "identifier": {"$ref": "#/$defs/identifier"},
            "choice": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
            "names": {
                "type": "array",
                "items": {"type": "string", "minLength": 2, "maxLength": 4},
                "minItems": 1,
                "maxItems": 2,
            },
            "ratio": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
            "count": {"type": "integer", "minimum": 0, "maximum": 2, "enum": [0, 2]},
        }
    )
    schema["required"] = ["identifier", "choice", "names", "ratio", "count"]
    schema["$defs"] = {
        "identifier": {"type": "string", "format": "uuid", "pattern": r"[0-9a-f-]{36}"}
    }
    validate = compile_object_validator(schema)
    value = {
        "identifier": str(uuid4()),
        "choice": None,
        "names": ["ok"],
        "ratio": 0.5,
        "count": 2,
    }
    assert validate(value) == value

    for invalid in (
        {**value, "identifier": "not-a-uuid"},
        {**value, "identifier": "-" * 36},
        {**value, "choice": "unsafe"},
        {**value, "names": []},
        {**value, "names": ["x"]},
        {**value, "names": ["ok", "too-long"]},
        {**value, "names": ["ok", "yes", "two"]},
        {**value, "ratio": 0},
        {**value, "ratio": 2},
        {**value, "count": -1},
        {**value, "count": 1},
        {**value, "count": True},
    ):
        with pytest.raises(HouseholdError) as error:
            validate(invalid)
        assert error.value.code is ErrorCode.VALIDATION


@pytest.mark.parametrize(
    ("schema", "maximum_properties"),
    [
        ({"type": "object", "properties": {}, "additionalProperties": False, "not": {}}, 64),
        (
            {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
                "$defs": {"bad": "not-a-schema"},
            },
            64,
        ),
        (
            {
                "type": "object",
                "properties": {"x": {"type": "string"}},
                "additionalProperties": False,
            },
            0,
        ),
        ({"type": "object", "properties": [], "additionalProperties": False}, 64),
        ({"type": "object", "properties": {}, "additionalProperties": False, "required": "x"}, 64),
        ({"type": "object", "properties": {"x": "bad"}, "additionalProperties": False}, 64),
        ({"type": "array", "items": "bad"}, 64),
        ({"type": "array", "items": {"type": "string"}, "contains": {}}, 64),
        ({"anyOf": []}, 64),
        ({"anyOf": ["bad"]}, 64),
        ({"type": "date"}, 64),
        ({"$ref": "#/$defs/missing"}, 64),
        ({"$ref": "https://example.invalid/schema"}, 64),
        ({"$ref": "#/$defs/a/b"}, 64),
    ],
)
def test_schema_compiler_rejects_closed_subset_escapes(
    schema: dict[str, Any], maximum_properties: int
) -> None:
    with pytest.raises(ValueError):
        compile_object_validator(schema, maximum_properties=maximum_properties)


def test_schema_validator_rejects_shape_depth_and_value_boundaries() -> None:
    schema = _closed_object({"text": {"type": "string", "pattern": "[a-z]+"}})
    schema["required"] = ["text"]
    validate = compile_object_validator(schema)
    for invalid in ([], {"unknown": "x"}, {}, {"text": "UPPER"}):
        with pytest.raises(HouseholdError):
            validate(invalid)  # type: ignore[arg-type]

    nested_schema = _closed_object({"child": _closed_object()})
    nested_schema["required"] = ["child"]
    nested_validator = compile_object_validator(nested_schema)
    with pytest.raises(HouseholdError, match="must be an object"):
        nested_validator({"child": []})

    array_validator = compile_object_validator(
        _closed_object({"values": {"type": "array", "items": {"type": "boolean"}}})
    )
    with pytest.raises(HouseholdError, match="must be an array"):
        array_validator({"values": "not-an-array"})

    nested: dict[str, Any] = {"type": "string"}
    for _ in range(8):
        nested = _closed_object({"child": nested})
    with pytest.raises(ValueError, match="nesting"):
        compile_object_validator(nested)

    recursive = _closed_object({"node": {"$ref": "#/$defs/node"}})
    recursive["required"] = ["node"]
    recursive["$defs"] = {
        "node": _closed_object({"next": {"$ref": "#/$defs/node"}})
    }
    recursive["$defs"]["node"]["required"] = ["next"]
    deep_value: dict[str, Any] = {"next": {}}
    for _ in range(8):
        deep_value = {"next": deep_value}
    with pytest.raises(HouseholdError, match="nested too deeply"):
        compile_object_validator(recursive)({"node": deep_value})


def test_schema_validator_rejects_invalid_local_definition_and_anyof_value() -> None:
    schema = _closed_object({"value": {"anyOf": [{"type": "string"}, {"type": "null"}]}})
    schema["required"] = ["value"]
    validate = compile_object_validator(schema)
    with pytest.raises(HouseholdError, match="allowed type"):
        validate({"value": 1})

    invalid_definitions = _closed_object()
    invalid_definitions["$defs"] = {str(index): {"type": "string"} for index in range(33)}
    with pytest.raises(ValueError, match="definitions"):
        compile_object_validator(invalid_definitions)
