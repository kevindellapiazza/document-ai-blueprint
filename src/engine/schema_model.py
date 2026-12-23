"""Turn a pack's schema.json into a Pydantic model that validates model answers.

The same schema is sent to Bedrock as the structured-output format, so only the
JSON Schema constructs that both Bedrock structured outputs and this converter
support are accepted. Anything else is rejected when the pack loads, with the
path of the problem, so a pack author sees at once what to change.

Supported:
- "type": "object" with "properties", optional "required", and
  "additionalProperties": false (mandatory on every object)
- "type": "string" (optionally with "enum": a list of strings), "number",
  "integer", "boolean", "null"
- "type": "array" with "items"
- a nullable value: "anyOf": [<one supported schema>, {"type": "null"}]
- "description" anywhere (documentation for the model; not checked)

Bedrock structured outputs also limit, per request, how many values may have
alternative types (anyOf, such as "string or null": at most 16) and how many
properties may be optional (not in "required": at most 24). check_limits()
rejects a schema above either limit when the pack loads. Nested objects add to
an internal limit too, so a schema can still be refused below these numbers.

Validation is strict: a number written as text ("0.22") or a boolean in a number
field is rejected, never converted. An integer is accepted in a "number" field.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

SUPPORTED_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")
_SCALARS = {"string": str, "number": float, "integer": int, "boolean": bool, "null": type(None)}
_ALLOWED_KEYS = {
    "object": {"type", "description", "properties", "required", "additionalProperties"},
    "array": {"type", "description", "items"},
    "string": {"type", "description", "enum"},
    "number": {"type", "description"},
    "integer": {"type", "description"},
    "boolean": {"type", "description"},
    "null": {"type", "description"},
}
_STRICT = ConfigDict(strict=True, extra="forbid")

# Per-request limits of Bedrock structured outputs (Claude models up to 5.5).
MAX_UNION_PARAMETERS = 16
MAX_OPTIONAL_PARAMETERS = 24


class SchemaError(ValueError):
    """The schema uses a construct that is not supported."""


class FieldValidationError(ValueError):
    """A model answer does not match the pack schema."""


def _fail(path: str, message: str):
    raise SchemaError(f"schema.json at {path}: {message}")


def _annotation(node: Any, path: str, name_hint: str):
    """Return the Python type for one schema node, checking it on the way."""
    if not isinstance(node, dict):
        _fail(path, "expected a JSON object describing a value")
    if "anyOf" in node:
        return _nullable(node, path, name_hint)
    json_type = _checked_type(node, path)
    if json_type == "object":
        return build_model(node, path, name_hint)
    if json_type == "array":
        if "items" not in node:
            _fail(path, 'an array needs "items"')
        return list[_annotation(node["items"], f"{path}.items", f"{name_hint}Item")]
    if json_type == "string" and "enum" in node:
        return _enum(node["enum"], path)
    return _SCALARS[json_type]


def _nullable(node: dict, path: str, name_hint: str):
    """A nullable value: "anyOf": [<schema>, {"type": "null"}]."""
    extra = set(node) - {"anyOf", "description"}
    if extra:
        _fail(path, f"keywords {sorted(extra)} cannot be combined with anyOf")
    options = node["anyOf"]
    if (
        not isinstance(options, list)
        or len(options) != 2
        or {"type": "null"} not in options
    ):
        _fail(
            path,
            'anyOf is supported only for a nullable value: '
            '[<schema>, {"type": "null"}]',
        )
    other = options[0] if options[1] == {"type": "null"} else options[1]
    if other == {"type": "null"}:
        _fail(path, "anyOf needs one schema that is not null")
    return _annotation(other, f"{path}.anyOf", name_hint) | None


def _checked_type(node: dict, path: str) -> str:
    """Return the node's "type" after checking it and the keywords next to it."""
    json_type = node.get("type")
    unsupported_keywords = sorted(
        k for k in node if k in {"$ref", "$defs", "allOf", "oneOf", "not", "const"}
    )
    if unsupported_keywords:
        _fail(path, f"keywords {unsupported_keywords} are not supported")
    if json_type is None:
        _fail(path, f'"type" is required (one of {list(SUPPORTED_TYPES)})')
    if isinstance(json_type, list):
        _fail(
            path,
            'a list of types is not supported; for a nullable value use '
            '"anyOf": [<schema>, {"type": "null"}]',
        )
    if json_type not in SUPPORTED_TYPES:
        _fail(path, f"type must be one of {list(SUPPORTED_TYPES)}, got {json_type!r}")
    unsupported = set(node) - _ALLOWED_KEYS[json_type]
    if unsupported:
        _fail(
            path,
            f"keywords {sorted(unsupported)} are not supported for type {json_type!r}; "
            f"allowed: {sorted(_ALLOWED_KEYS[json_type])}",
        )
    return json_type


def _enum(values: Any, path: str):
    if not values or not isinstance(values, list) or not all(
        isinstance(v, str) for v in values
    ):
        _fail(path, "enum must be a non-empty list of strings")
    return Literal[tuple(values)]


def build_model(node: dict, path: str = "$", name: str = "Fields") -> type[BaseModel]:
    """Return a strict Pydantic model for an object schema."""
    if not isinstance(node, dict) or node.get("type") != "object":
        _fail(path, 'expected "type": "object"')
    unsupported = set(node) - _ALLOWED_KEYS["object"]
    if unsupported:
        _fail(path, f"keywords {sorted(unsupported)} are not supported for type 'object'")
    if node.get("additionalProperties") is not False:
        _fail(path, '"additionalProperties": false is required on every object')
    properties = node.get("properties")
    if not isinstance(properties, dict) or not properties:
        _fail(path, '"properties" must be a non-empty object')
    required = node.get("required", [])
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        _fail(path, '"required" must be a list of property names')
    unknown = set(required) - set(properties)
    if unknown:
        _fail(path, f'"required" names unknown properties {sorted(unknown)}')

    fields = {}
    for i, (key, child) in enumerate(properties.items()):
        annotation = _annotation(child, f"{path}.{key}", f"{name}_{key}")
        # Python names are generated, the JSON key is the alias: any key is allowed,
        # even one that clashes with a Pydantic attribute.
        if key in required:
            fields[f"f{i}"] = (annotation, Field(alias=key))
        else:
            fields[f"f{i}"] = (annotation | None, Field(default=None, alias=key))
    return create_model(name, __config__=_STRICT, **fields)


def check_limits(schema: dict) -> None:
    """Reject a schema above the structured-output limits, naming the fields.

    Call it on a schema that build_model() accepted."""
    unions: list[str] = []
    optional: list[str] = []
    _collect(schema, "$", unions, optional)
    if len(unions) > MAX_UNION_PARAMETERS:
        raise SchemaError(
            f"schema.json has {len(unions)} values with alternative types (anyOf), "
            f"more than the {MAX_UNION_PARAMETERS} that structured outputs accept "
            f"in one request: {', '.join(unions)}"
        )
    if len(optional) > MAX_OPTIONAL_PARAMETERS:
        raise SchemaError(
            f"schema.json has {len(optional)} optional properties (not in \"required\"), "
            f"more than the {MAX_OPTIONAL_PARAMETERS} that structured outputs accept "
            f"in one request: {', '.join(optional)}"
        )


def _collect(node: dict, path: str, unions: list[str], optional: list[str]) -> None:
    """Add the paths of anyOf values and optional properties under `node`."""
    if "anyOf" in node:
        unions.append(path)
        for option in node["anyOf"]:
            _collect(option, path, unions, optional)
    elif node.get("type") == "object":
        required = node.get("required", [])
        for key, child in node["properties"].items():
            if key not in required:
                optional.append(f"{path}.{key}")
            _collect(child, f"{path}.{key}", unions, optional)
    elif node.get("type") == "array":
        _collect(node["items"], f"{path}[]", unions, optional)


def validate(model: type[BaseModel], data: Any) -> dict:
    """Return the validated data as a plain dict, or raise FieldValidationError."""
    try:
        return model.model_validate(data).model_dump(by_alias=True)
    except ValidationError as e:
        # Field paths and error types only: no document values in the message.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '$'}: {err['type']}"
            for err in e.errors()
        )
        raise FieldValidationError(f"answer does not match the schema ({problems})") from e
