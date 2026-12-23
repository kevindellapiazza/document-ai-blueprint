"""Unit tests for the schema.json -> Pydantic converter."""

import pytest

from engine import schema_model as sm


def nullable(t):
    return {"anyOf": [{"type": t}, {"type": "null"}]}


def obj(properties, required=None, **extra):
    node = {"type": "object", "properties": properties, "additionalProperties": False}
    if required is not None:
        node["required"] = required
    node.update(extra)
    return node


# --- accepted schemas and strict validation ----------------------------------------


def test_scalars_nullable_and_required_fields():
    model = sm.build_model(
        obj({"rate": nullable("number"), "n": {"type": "integer"}, "ok": {"type": "boolean"}},
            required=["rate", "n", "ok"])
    )
    assert sm.validate(model, {"rate": 22, "n": 3, "ok": True}) == {
        "rate": 22.0, "n": 3, "ok": True,
    }
    assert sm.validate(model, {"rate": None, "n": 3, "ok": False})["rate"] is None


@pytest.mark.parametrize(
    "data",
    [
        {"rate": "0.22", "n": 3, "ok": True},  # number written as text
        {"rate": True, "n": 3, "ok": True},  # boolean in a number field
        {"rate": 0.22, "n": 3.5, "ok": True},  # float in an integer field
        {"rate": 0.22, "n": 3, "ok": "yes"},
        {"rate": 0.22, "n": 3},  # required field missing
        {"rate": 0.22, "n": 3, "ok": True, "extra": 1},  # unknown field
        [1, 2],
        "text",
    ],
)
def test_strict_validation_rejects(data):
    model = sm.build_model(
        obj({"rate": nullable("number"), "n": {"type": "integer"}, "ok": {"type": "boolean"}},
            required=["rate", "n", "ok"])
    )
    with pytest.raises(sm.FieldValidationError):
        sm.validate(model, data)


def test_validation_message_names_fields_not_values():
    model = sm.build_model(obj({"vat_id": {"type": "string"}}, required=["vat_id"]))
    with pytest.raises(sm.FieldValidationError) as err:
        sm.validate(model, {"vat_id": 123456789})
    assert "vat_id" in str(err.value)
    assert "123456789" not in str(err.value)


def test_optional_field_defaults_to_none():
    model = sm.build_model(obj({"a": {"type": "string"}, "b": {"type": "string"}}, ["a"]))
    assert sm.validate(model, {"a": "x"}) == {"a": "x", "b": None}


def test_enum_array_and_nested_object():
    model = sm.build_model(
        obj(
            {
                "currency": {"type": "string", "enum": ["EUR", "CHF"], "description": "ISO"},
                "lines": {
                    "type": "array",
                    "items": obj({"qty": {"type": "number"}}, required=["qty"]),
                },
            },
            required=["currency", "lines"],
        )
    )
    data = {"currency": "EUR", "lines": [{"qty": 2}]}
    assert sm.validate(model, data) == {"currency": "EUR", "lines": [{"qty": 2.0}]}
    with pytest.raises(sm.FieldValidationError):
        sm.validate(model, {"currency": "USD", "lines": []})
    with pytest.raises(sm.FieldValidationError):
        sm.validate(model, {"currency": "EUR", "lines": [{"qty": 1, "x": 1}]})


def test_keys_that_clash_with_pydantic_names_are_allowed():
    model = sm.build_model(obj({"model_config": {"type": "string"}, "schema": {"type": "string"}},
                               required=["model_config", "schema"]))
    assert sm.validate(model, {"model_config": "a", "schema": "b"}) == {
        "model_config": "a", "schema": "b",
    }


# --- rejected schemas, with a clear message ------------------------------------------


@pytest.mark.parametrize(
    "schema, message",
    [
        ({"type": "array", "items": {"type": "string"}}, 'expected "type": "object"'),
        (obj({"a": {"type": "string"}}, additionalProperties=True), "additionalProperties"),
        ({"type": "object", "properties": {"a": {"type": "string"}}}, "additionalProperties"),
        (obj({}), "non-empty"),
        (obj({"a": {"type": "string"}}, required=["b"]), "unknown properties ['b']"),
        (obj({"a": {"type": ["string", "null"]}}), "a list of types is not supported"),
        (obj({"a": {"type": "number", "minimum": 0}}), "['minimum'] are not supported"),
        (obj({"a": {"type": "string", "maxLength": 5}}), "['maxLength'] are not supported"),
        (obj({"a": {"type": "string", "format": "date"}}), "['format'] are not supported"),
        (obj({"a": {"type": "string", "pattern": "x"}}), "['pattern'] are not supported"),
        (obj({"a": {"$ref": "#/$defs/x"}}), "keywords ['$ref'] are not supported"),
        (obj({"a": {"oneOf": [{"type": "string"}]}}), "keywords ['oneOf'] are not supported"),
        (obj({"a": {"description": "no type"}}), '"type" is required'),
        (obj({"a": {"anyOf": [{"type": "null"}, {"type": "null"}]}}), "not null"),
        (obj({"a": {"anyOf": [{"type": "string"}, {"type": "number"}]}}), "nullable value"),
        (obj({"a": {"anyOf": [{"type": "string"}, {"type": "null"}], "type": "string"}}),
         "cannot be combined with anyOf"),
        (obj({"a": {"type": "string", "enum": [1, 2]}}), "enum must be a non-empty list"),
        (obj({"a": {"type": "array"}}), 'needs "items"'),
        (obj({"a": {"type": "date"}}), "type must be one of"),
        (obj({"a": obj({"b": {"type": "string"}}, additionalProperties=None)}),
         "additionalProperties"),
    ],
)
def test_unsupported_constructs_are_rejected_with_their_path(schema, message):
    with pytest.raises(sm.SchemaError) as err:
        sm.build_model(schema)
    assert message in str(err.value)
    assert "schema.json at $" in str(err.value)


def test_error_path_points_at_the_nested_field():
    schema = obj({"lines": {"type": "array", "items": obj({"qty": {"type": "number",
                                                                   "minimum": 0}})}})
    with pytest.raises(sm.SchemaError, match=r"\$\.lines\.items\.qty"):
        sm.build_model(schema)


def test_limits_count_alternative_types_and_optional_properties_in_nested_objects():
    line = {
        "type": "object",
        "properties": {"amount": nullable("number"), "note": {"type": "string"}},
        "required": ["amount"],
        "additionalProperties": False,
    }
    schema = obj(
        {f"f{i}": nullable("string") for i in range(15)}
        | {"lines": {"type": "array", "items": line}},
        required=[f"f{i}" for i in range(15)] + ["lines"],
    )
    sm.check_limits(schema)  # 16 alternative types, 1 optional: at the limit

    schema["properties"]["f15"] = nullable("string")
    schema["required"].append("f15")
    with pytest.raises(sm.SchemaError, match=r"has 17 values with alternative types") as err:
        sm.check_limits(schema)
    assert "$.lines[].amount" in str(err.value)


def test_limits_reject_more_than_24_optional_properties():
    schema = obj({f"f{i}": {"type": "string"} for i in range(25)}, required=[])
    with pytest.raises(sm.SchemaError, match=r"has 25 optional properties") as err:
        sm.check_limits(schema)
    assert "$.f0" in str(err.value) and "$.f24" in str(err.value)
    del schema["properties"]["f24"]
    sm.check_limits(schema)
