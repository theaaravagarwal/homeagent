"""Small, closed JSON-Schema subset for declarative extension arguments.

This intentionally rejects advanced schema features instead of partially interpreting them.
Local definitions and simple unions are supported because Pydantic emits them for optional and
enum fields.
"""

import re
from collections.abc import Callable
from typing import Any
from uuid import UUID

from household_agent.errors import ErrorCode, HouseholdError

_SUPPORTED_KEYS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "pattern",
    "format",
    "description",
    "title",
    "default",
    "$defs",
    "$ref",
    "anyOf",
}


def compile_object_validator(
    schema: dict[str, Any], *, maximum_properties: int = 64
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    _validate_schema(schema, root=schema, depth=0, maximum_properties=maximum_properties)

    def validate(value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict):
            _invalid("tool arguments must be an object")
        _validate_value(value, schema, root=schema, path="$", depth=0)
        return dict(value)

    return validate


def _validate_schema(
    schema: dict[str, Any], *, root: dict[str, Any], depth: int, maximum_properties: int
) -> None:
    if depth > 7:
        raise ValueError("tool schema nesting exceeds seven levels")
    unsupported = set(schema) - _SUPPORTED_KEYS
    if unsupported:
        raise ValueError(f"unsupported JSON Schema keys: {sorted(unsupported)}")
    definitions = schema.get("$defs", {})
    if definitions:
        if depth != 0 or not isinstance(definitions, dict) or len(definitions) > 32:
            raise ValueError("invalid JSON Schema definitions")
        for child in definitions.values():
            if not isinstance(child, dict):
                raise ValueError("JSON Schema definitions must be objects")
            _validate_schema(
                child, root=root, depth=depth + 1, maximum_properties=maximum_properties
            )
    if "$ref" in schema:
        _resolve_reference(str(schema["$ref"]), root)
        return
    alternatives = schema.get("anyOf")
    if alternatives is not None:
        if not isinstance(alternatives, list) or not 1 <= len(alternatives) <= 4:
            raise ValueError("anyOf must contain one to four schemas")
        for child in alternatives:
            if not isinstance(child, dict):
                raise ValueError("anyOf choices must be objects")
            _validate_schema(
                child, root=root, depth=depth + 1, maximum_properties=maximum_properties
            )
        return
    schema_type = schema.get("type")
    if schema_type not in {"object", "array", "string", "integer", "number", "boolean", "null"}:
        raise ValueError(f"unsupported JSON Schema type: {schema_type}")
    if schema_type == "object":
        properties = schema.get("properties", {})
        if not isinstance(properties, dict) or len(properties) > maximum_properties:
            raise ValueError("invalid or oversized properties map")
        if schema.get("additionalProperties", False) is not False:
            raise ValueError("declarative tool schemas must forbid additional properties")
        required = schema.get("required", [])
        if not isinstance(required, list) or not set(required).issubset(properties):
            raise ValueError("required fields must exist in properties")
        for child in properties.values():
            if not isinstance(child, dict):
                raise ValueError("property schemas must be objects")
            _validate_schema(
                child, root=root, depth=depth + 1, maximum_properties=maximum_properties
            )
    if schema_type == "array":
        items = schema.get("items")
        if not isinstance(items, dict):
            raise ValueError("array schemas require an items schema")
        _validate_schema(items, root=root, depth=depth + 1, maximum_properties=maximum_properties)


def _validate_value(
    value: Any,
    schema: dict[str, Any],
    *,
    root: dict[str, Any],
    path: str,
    depth: int,
) -> None:
    if depth > 7:
        _invalid(f"{path} is nested too deeply")
    if "$ref" in schema:
        _validate_value(
            value,
            _resolve_reference(str(schema["$ref"]), root),
            root=root,
            path=path,
            depth=depth + 1,
        )
        return
    if "anyOf" in schema:
        for alternative in schema["anyOf"]:
            try:
                _validate_value(value, alternative, root=root, path=path, depth=depth + 1)
                return
            except HouseholdError:
                continue
        _invalid(f"{path} does not match any allowed type")
    expected = schema["type"]
    if expected == "object":
        if not isinstance(value, dict):
            _invalid(f"{path} must be an object")
        properties = schema.get("properties", {})
        unknown = set(value) - set(properties)
        if unknown:
            _invalid(f"{path} contains unknown fields: {sorted(unknown)}")
        missing = set(schema.get("required", [])) - set(value)
        if missing:
            _invalid(f"{path} is missing required fields: {sorted(missing)}")
        for key, child in value.items():
            _validate_value(
                child,
                properties[key],
                root=root,
                path=f"{path}.{key}",
                depth=depth + 1,
            )
        return
    if expected == "array":
        if not isinstance(value, list):
            _invalid(f"{path} must be an array")
        if len(value) < int(schema.get("minItems", 0)):
            _invalid(f"{path} has too few items")
        if len(value) > int(schema.get("maxItems", 100)):
            _invalid(f"{path} has too many items")
        for index, child in enumerate(value):
            _validate_value(
                child,
                schema["items"],
                root=root,
                path=f"{path}[{index}]",
                depth=depth + 1,
            )
        return
    valid = {
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
        "null": value is None,
    }[expected]
    if not valid:
        _invalid(f"{path} must be {expected}")
    if "enum" in schema and value not in schema["enum"]:
        _invalid(f"{path} is not an allowed value")
    if isinstance(value, str):
        if len(value) < int(schema.get("minLength", 0)):
            _invalid(f"{path} is too short")
        if len(value) > int(schema.get("maxLength", 8192)):
            _invalid(f"{path} is too long")
        if schema.get("pattern") and not re.fullmatch(str(schema["pattern"]), value):
            _invalid(f"{path} does not match its required pattern")
        if schema.get("format") == "uuid":
            try:
                UUID(value)
            except ValueError:
                _invalid(f"{path} must be a UUID")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            _invalid(f"{path} is below its minimum")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            _invalid(f"{path} must be above its exclusive minimum")
        if "maximum" in schema and value > schema["maximum"]:
            _invalid(f"{path} is above its maximum")


def _resolve_reference(reference: str, root: dict[str, Any]) -> dict[str, Any]:
    prefix = "#/$defs/"
    if not reference.startswith(prefix):
        raise ValueError("only local JSON Schema definition references are supported")
    name = reference.removeprefix(prefix)
    if not name or "/" in name or "~" in name:
        raise ValueError("invalid local JSON Schema reference")
    definitions = root.get("$defs", {})
    target = definitions.get(name) if isinstance(definitions, dict) else None
    if not isinstance(target, dict):
        raise ValueError("JSON Schema reference does not exist")
    return target


def _invalid(message: str) -> None:
    raise HouseholdError(ErrorCode.VALIDATION, message, status_code=422)
