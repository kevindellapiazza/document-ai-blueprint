"""Pack loader: read a use-case pack from disk and check it before any document.

A pack folder holds everything that is specific to one use case:

    packs/<name>/
      pack.yaml        extractor, model alias, prompt and schema files,
                       reference tables, preprocessing steps, rules (in order),
                       decision criteria, summary columns of the record
      schema.json      fields to extract (JSON Schema, structured-output subset);
                       the engine adds the request for evidence around it
      prompt.md        instructions for Claude
      rules.py         checks, declared by name in RULES with the fields and
                       reference tables they use; optional normalize()
      reference/*.csv  reference tables

Packs are found under PACKS_DIR: the repository's packs/ folder locally and in
tests, the packs Lambda layer (/opt/python) in AWS. Every problem is reported when the
pack loads, with the pack name and the file, so a broken pack never reaches a
document.
"""

import csv
import importlib.util
import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import yaml
from pydantic import BaseModel

from engine import evidence, record, schema_model
from engine.decision import DecisionPolicy
from engine.extract.base import PREPROCESSING_STEPS, ExtractionTask, PreprocessingStep
from engine.extract.registry import EXTRACTOR_NAMES

# Repository packs/ folder, used when PACKS_DIR is not set (tests, local runs).
DEFAULT_PACKS_DIR = Path(__file__).resolve().parents[2] / "packs"

REQUIRED_KEYS = {"name", "extractor", "model_alias", "system_prompt", "rules"}
OPTIONAL_KEYS = {
    "description", "prompt", "schema", "reference", "preprocessing", "decision",
    "summary_columns",
}
PACK_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class PackError(ValueError):
    """The pack is missing, incomplete or invalid."""


RULE_KEYS = {"check", "fields", "reference"}
DECISION_KEYS = {"required_fields", "reject_rules"}


@dataclass(frozen=True)
class Skip:
    """Returned by a rule that does not apply to this document."""

    reason: str


@dataclass(frozen=True)
class OutOfScope:
    """Returned by a rule when the document is outside what the pack can judge
    (for example a region without reference data). The document goes to review,
    never to rejected."""

    reason: str


@dataclass(frozen=True)
class RuleContext:
    """What a rule can see besides the fields it declared."""

    reference: Mapping[str, list[dict]]  # the declared reference tables, rows as dicts
    failures: list[str] = field(default_factory=list)  # reasons from earlier rules

    def skip(self, reason: str) -> Skip:
        return Skip(reason)

    def out_of_scope(self, reason: str) -> OutOfScope:
        return OutOfScope(reason)


@dataclass(frozen=True)
class Rule:
    """One check from rules.py, with the fields and reference tables it declares."""

    name: str
    check: Callable[[dict, RuleContext], "list[str] | Skip | OutOfScope"]
    fields: tuple[str, ...]
    reference: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleResult:
    """The outcome of one rule, with its reasons and the data it used."""

    rule: str
    outcome: str  # "passed", "failed", "skipped" or "out_of_scope"
    # failed: what is wrong; skipped and out_of_scope: why; passed: empty
    reasons: tuple[str, ...]
    inputs: dict  # {"fields": {name: value}, "reference": [table names]}


def failure_reasons(results: list[RuleResult]) -> list[str]:
    """All reasons of the failed rules, in order (empty = no check failed).
    Skipped and out-of-scope rules are not failures, so later rules still run."""
    return [reason for r in results if r.outcome == "failed" for reason in r.reasons]


@dataclass(frozen=True)
class Pack:
    name: str
    path: Path
    extractor: str
    model_alias: str
    task: ExtractionTask
    answer_model: type[BaseModel]  # fields + evidence, as sent to the model
    rules: tuple[Rule, ...]
    reference: Mapping[str, list[dict]]
    decision_policy: DecisionPolicy
    preprocessing: tuple[PreprocessingStep, ...] = ()
    # Fields copied into their own record columns: (name, JSON Schema type).
    summary_columns: tuple[tuple[str, str], ...] = ()
    normalizer: Callable[[dict], dict] | None = None
    rules_module: ModuleType | None = None  # the pack's rules.py, once loaded

    def read_answer(self, data) -> tuple[dict, dict]:
        """Validate a model answer; return (fields, evidence per field).

        The fields are checked against schema.json and normalized; the evidence
        carries the same final values. Raises FieldValidationError."""
        answer = schema_model.validate(self.answer_model, data)
        fields = self.normalize(answer["fields"])
        return fields, evidence.build(fields, answer["evidence"])

    def normalize(self, fields: dict) -> dict:
        return self.normalizer(fields) if self.normalizer else fields

    def run_rules(self, fields: dict) -> list[RuleResult]:
        """Run the rules in the order of pack.yaml, one result per rule.

        Each rule sees only the fields and reference tables it declared, so the
        inputs in its result are exactly the data it used."""
        results: list[RuleResult] = []
        for rule in self.rules:
            used = {name: fields.get(name) for name in rule.fields}
            ctx = RuleContext(
                reference={t: self.reference[t] for t in rule.reference},
                failures=failure_reasons(results),
            )
            results.append(self._result(rule, rule.check(used, ctx), used))
        return results

    def _result(self, rule: Rule, returned, used: dict) -> RuleResult:
        inputs = {"fields": used, "reference": list(rule.reference)}
        if isinstance(returned, Skip):
            return RuleResult(rule.name, "skipped", (returned.reason,), inputs)
        if isinstance(returned, OutOfScope):
            return RuleResult(rule.name, "out_of_scope", (returned.reason,), inputs)
        if not isinstance(returned, list) or not all(isinstance(r, str) for r in returned):
            raise PackError(
                f"pack {self.name!r}: rule {rule.name!r} must return a list of reasons, "
                "ctx.skip(reason) or ctx.out_of_scope(reason), "
                f"got {type(returned).__name__}"
            )
        outcome = "failed" if returned else "passed"
        return RuleResult(rule.name, outcome, tuple(returned), inputs)


def packs_dir() -> Path:
    return Path(os.environ.get("PACKS_DIR") or DEFAULT_PACKS_DIR)


def load_pack(name: str, root: Path | None = None) -> Pack:
    """Load and check the pack called `name` under `root` (default: PACKS_DIR)."""
    path = _pack_path(name, root)

    def fail(message: str):
        raise PackError(f"pack {name!r}: {message}")

    def pack_file(relative, what) -> Path:
        return _pack_file(path, relative, what, fail)

    manifest = _read_manifest(path / "pack.yaml", fail)
    _check_manifest(manifest, name, fail)
    schema_path = pack_file(manifest.get("schema", "schema.json"), "schema")
    schema, answer_model = _load_schema(schema_path, fail)
    prompt_path = pack_file(manifest.get("prompt", "prompt.md"), "prompt")
    instructions = _load_instructions(prompt_path, fail)
    reference = _load_reference(manifest.get("reference") or {}, pack_file, fail)
    preprocessing = _preprocessing_steps(manifest.get("preprocessing") or [], fail)
    rules, normalizer, module = _load_rules(
        name, path, manifest["rules"], set(schema["properties"]), set(reference), fail
    )
    policy = _decision_policy(
        manifest.get("decision"), list(schema["properties"]), manifest["rules"], fail
    )
    summary = _summary_columns(manifest.get("summary_columns", []), schema, fail)

    return Pack(
        name=name,
        path=path,
        extractor=manifest["extractor"],
        model_alias=manifest["model_alias"],
        task=ExtractionTask(
            system=manifest["system_prompt"].strip(),
            instructions=f"{instructions.rstrip()}\n\n{evidence.INSTRUCTION}",
            schema=evidence.request_schema(schema),
            model_alias=manifest["model_alias"],
        ),
        answer_model=answer_model,
        rules=rules,
        reference=reference,
        decision_policy=policy,
        preprocessing=preprocessing,
        summary_columns=summary,
        normalizer=normalizer,
        rules_module=module,
    )


def _pack_path(name, root: Path | None) -> Path:
    if not isinstance(name, str) or not PACK_NAME_PATTERN.match(name):
        raise PackError(f"invalid pack name {name!r}: use lower-case letters, digits and _")
    path = Path(root or packs_dir()) / name
    manifest_path = path / "pack.yaml"
    if not manifest_path.is_file():
        raise PackError(f"pack {name!r}: {manifest_path} not found")
    return path


def _read_manifest(manifest_path: Path, fail) -> dict:
    with open(manifest_path, encoding="utf-8") as f:
        try:
            manifest = yaml.safe_load(f)
        except yaml.YAMLError as e:
            fail(f"pack.yaml is not valid YAML: {e}")
    if not isinstance(manifest, dict):
        fail("pack.yaml must contain a mapping")
    return manifest


def _check_manifest(manifest: dict, name: str, fail) -> None:
    missing = REQUIRED_KEYS - set(manifest)
    if missing:
        fail(f"pack.yaml is missing {sorted(missing)}")
    unknown = set(manifest) - REQUIRED_KEYS - OPTIONAL_KEYS
    if unknown:
        fail(f"pack.yaml has unknown keys {sorted(unknown)}")
    if manifest["name"] != name:
        fail(f"pack.yaml name {manifest['name']!r} does not match the folder name")
    if manifest["extractor"] not in EXTRACTOR_NAMES:
        fail(f"extractor must be one of {list(EXTRACTOR_NAMES)}, got {manifest['extractor']!r}")
    for key in ("model_alias", "system_prompt"):
        if not isinstance(manifest[key], str) or not manifest[key].strip():
            fail(f"{key} must be a non-empty string")


def _pack_file(path: Path, relative, what, fail) -> Path:
    if not isinstance(relative, str) or not relative:
        fail(f"{what}: expected a file name")
    file_path = (path / relative).resolve()
    if path.resolve() not in file_path.parents:
        fail(f"{what}: {relative!r} must be inside the pack folder")
    if not file_path.is_file():
        fail(f"{what}: file {relative!r} not found")
    return file_path


def _load_schema(schema_path: Path, fail) -> tuple[dict, type[BaseModel]]:
    """The pack's fields schema, and the Pydantic model for the whole answer
    (fields + evidence) built from it."""
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        fail(f"{schema_path.name} is not valid JSON: {e}")
    try:
        schema_model.build_model(schema)  # errors name paths inside schema.json
        # The engine adds evidence without alternative types or optional
        # properties, so the limits can be checked on schema.json alone.
        schema_model.check_limits(schema)
    except schema_model.SchemaError as e:
        fail(str(e))
    return schema, schema_model.build_model(evidence.request_schema(schema), name="Answer")


def _load_instructions(prompt_path: Path, fail) -> str:
    instructions = prompt_path.read_text(encoding="utf-8")
    if not instructions.strip():
        fail("prompt file is empty")
    return instructions


def _load_rules(name: str, path: Path, rule_names, field_names, table_names, fail):
    """Rules: Python code from the pack folder, declared by name in RULES."""
    if not isinstance(rule_names, list) or not all(isinstance(r, str) for r in rule_names):
        fail("rules must be a list of rule names")
    module = _load_rules_module(name, path / "rules.py", fail) if rule_names else None
    registry = getattr(module, "RULES", None) if module else {}
    if module is not None and not isinstance(registry, dict):
        fail("rules.py must define RULES, a dict of rule name -> declaration")
    unknown_rules = [r for r in rule_names if r not in registry]
    if unknown_rules:
        fail(f"rules {unknown_rules} are listed in pack.yaml but not defined in RULES")
    normalizer = getattr(module, "normalize", None) if module else None
    rules = tuple(
        _rule(r, registry[r], field_names, table_names, fail) for r in rule_names
    )
    return rules, normalizer, module


def _rule(rule_name: str, entry, field_names, table_names, fail) -> Rule:
    """Check one RULES entry: {"check": function, "fields": [...], "reference": [...]}."""
    what = f"rule {rule_name!r} in rules.py"
    if not isinstance(entry, dict) or not callable(entry.get("check")):
        fail(f'{what}: expected {{"check": <function>, "fields": [...], "reference": [...]}}')
    unknown = set(entry) - RULE_KEYS
    if unknown:
        fail(f"{what}: unknown keys {sorted(unknown)}")
    fields = _names(entry.get("fields"), f"{what}: fields", fail)
    reference = _names(entry.get("reference", []), f"{what}: reference", fail)
    missing_fields = [f for f in fields if f not in field_names]
    if missing_fields:
        fail(f"{what}: fields {missing_fields} are not in schema.json")
    missing_tables = [t for t in reference if t not in table_names]
    if missing_tables:
        fail(f"{what}: reference tables {missing_tables} are not in pack.yaml")
    return Rule(rule_name, entry["check"], fields, reference)


def _decision_policy(entry, field_names: list, rule_names: list, fail) -> DecisionPolicy:
    """The decision section of pack.yaml. Missing: every field is required and no
    rule can reject, so the pack can only approve or send to review."""
    if entry is None:
        return DecisionPolicy(required_fields=tuple(field_names))
    if not isinstance(entry, dict):
        fail("decision must be a mapping with required_fields and reject_rules")
    unknown = set(entry) - DECISION_KEYS
    if unknown:
        fail(f"decision has unknown keys {sorted(unknown)}")
    required = _names(entry.get("required_fields", field_names), "decision: required_fields", fail)
    reject = _names(entry.get("reject_rules", []), "decision: reject_rules", fail)
    missing_fields = [f for f in required if f not in field_names]
    if missing_fields:
        fail(f"decision: required_fields {missing_fields} are not in schema.json")
    missing_rules = [r for r in reject if r not in rule_names]
    if missing_rules:
        fail(f"decision: reject_rules {missing_rules} are not in the rules list")
    return DecisionPolicy(required_fields=required, reject_rules=reject)


def _summary_columns(value, schema: dict, fail) -> tuple[tuple[str, str], ...]:
    """Top-level scalar fields of schema.json copied into their own record columns,
    with their JSON Schema type (a nullable field counts as its non-null type)."""
    names = _names(value, "summary_columns", fail)
    if len(set(names)) != len(names):
        fail("summary_columns has duplicate names")
    columns = []
    for name in names:
        if name not in schema["properties"]:
            fail(f"summary_columns: {name!r} is not in schema.json")
        if name in record.RESERVED_COLUMNS:
            fail(f"summary_columns: {name!r} is a reserved record column name")
        json_type = _scalar_type(schema["properties"][name])
        if json_type not in record.SUMMARY_COLUMN_TYPES:
            fail(
                f"summary_columns: {name!r} must be a string, number, integer or "
                f"boolean field, got {json_type!r}"
            )
        columns.append((name, json_type))
    return tuple(columns)


def _scalar_type(node: dict):
    """The JSON Schema type of a field; for "anyOf": [<schema>, null], the other type."""
    if "anyOf" in node:
        others = [o for o in node["anyOf"] if o.get("type") != "null"]
        node = others[0] if others else {}
    return node.get("type")


def _names(value, what: str, fail) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        fail(f"{what} must be a list of names")
    return tuple(value)


def _load_reference(entries, pack_file, fail) -> dict[str, list[dict]]:
    if not isinstance(entries, dict):
        fail("reference must map table names to CSV files")
    tables = {}
    for table, relative in entries.items():
        csv_path = pack_file(relative, f"reference table {table!r}")
        with open(csv_path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            fail(f"reference table {table!r} ({relative}) has no rows")
        tables[table] = rows
    return tables


def _preprocessing_steps(names, fail) -> tuple[PreprocessingStep, ...]:
    if not isinstance(names, list):
        fail("preprocessing must be a list of step names")
    unknown = [n for n in names if n not in PREPROCESSING_STEPS]
    if unknown:
        fail(
            f"unknown preprocessing steps {unknown}; "
            f"available: {sorted(PREPROCESSING_STEPS) or 'none yet'}"
        )
    return tuple(PREPROCESSING_STEPS[n] for n in names)


def _load_rules_module(pack_name: str, rules_path: Path, fail):
    if not rules_path.is_file():
        fail("rules are listed in pack.yaml but rules.py is missing")
    spec = importlib.util.spec_from_file_location(f"pack_rules_{pack_name}", rules_path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        fail(f"rules.py could not be loaded: {type(e).__name__}: {e}")
    return module
