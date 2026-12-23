"""Pack loader: read a use-case pack from disk and check it before any document.

A pack folder holds everything that is specific to one use case:

    packs/<name>/
      pack.yaml        extractor, model alias, prompt and schema files,
                       reference tables, preprocessing steps, rules (in order)
      schema.json      fields to extract (JSON Schema, structured-output subset)
      prompt.md        instructions for Claude
      rules.py         checks, registered by name in RULES; optional normalize()
      reference/*.csv  reference tables

Packs are found under PACKS_DIR: the repository's packs/ folder locally and in
tests, the packs Lambda layer (/opt) in AWS. Every problem is reported when the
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

from engine import schema_model
from engine.extract.base import PREPROCESSING_STEPS, ExtractionTask, PreprocessingStep
from engine.extract.registry import EXTRACTOR_NAMES

# Repository packs/ folder, used when PACKS_DIR is not set (tests, local runs).
DEFAULT_PACKS_DIR = Path(__file__).resolve().parents[2] / "packs"

REQUIRED_KEYS = {"name", "extractor", "model_alias", "system_prompt", "rules"}
OPTIONAL_KEYS = {"description", "prompt", "schema", "reference", "preprocessing"}
PACK_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class PackError(ValueError):
    """The pack is missing, incomplete or invalid."""


@dataclass(frozen=True)
class RuleContext:
    """What a rule can see besides the fields."""

    reference: Mapping[str, list[dict]]  # reference tables by name, rows as dicts
    failures: list[str] = field(default_factory=list)  # reasons from earlier rules


Rule = Callable[[dict, RuleContext], list[str]]


@dataclass(frozen=True)
class Pack:
    name: str
    path: Path
    extractor: str
    model_alias: str
    task: ExtractionTask
    fields_model: type[BaseModel]
    rules: tuple[tuple[str, Rule], ...]
    reference: Mapping[str, list[dict]]
    preprocessing: tuple[PreprocessingStep, ...] = ()
    normalizer: Callable[[dict], dict] | None = None
    rules_module: ModuleType | None = None  # the pack's rules.py, once loaded

    def validate_fields(self, data) -> dict:
        """Check a model answer against schema.json. Raises FieldValidationError."""
        return schema_model.validate(self.fields_model, data)

    def normalize(self, fields: dict) -> dict:
        return self.normalizer(fields) if self.normalizer else fields

    def run_rules(self, fields: dict) -> list[str]:
        """Run the rules in order; return all failure reasons (empty = passed)."""
        ctx = RuleContext(reference=self.reference)
        for _, rule in self.rules:
            ctx.failures.extend(rule(fields, ctx))
        return list(ctx.failures)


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
    schema, fields_model = _load_schema(schema_path, fail)
    prompt_path = pack_file(manifest.get("prompt", "prompt.md"), "prompt")
    instructions = _load_instructions(prompt_path, fail)
    reference = _load_reference(manifest.get("reference") or {}, pack_file, fail)
    preprocessing = _preprocessing_steps(manifest.get("preprocessing") or [], fail)
    rules, normalizer, module = _load_rules(name, path, manifest["rules"], fail)

    return Pack(
        name=name,
        path=path,
        extractor=manifest["extractor"],
        model_alias=manifest["model_alias"],
        task=ExtractionTask(
            system=manifest["system_prompt"].strip(),
            instructions=instructions,
            schema=schema,
            model_alias=manifest["model_alias"],
        ),
        fields_model=fields_model,
        rules=rules,
        reference=reference,
        preprocessing=preprocessing,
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
    """The structured-output format, and the Pydantic model built from it."""
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        fail(f"{schema_path.name} is not valid JSON: {e}")
    try:
        fields_model = schema_model.build_model(schema)
    except schema_model.SchemaError as e:
        fail(str(e))
    return schema, fields_model


def _load_instructions(prompt_path: Path, fail) -> str:
    instructions = prompt_path.read_text(encoding="utf-8")
    if not instructions.strip():
        fail("prompt file is empty")
    return instructions


def _load_rules(name: str, path: Path, rule_names, fail):
    """Rules: Python code from the pack folder, registered by name in RULES."""
    if not isinstance(rule_names, list) or not all(isinstance(r, str) for r in rule_names):
        fail("rules must be a list of rule names")
    module = _load_rules_module(name, path / "rules.py", fail) if rule_names else None
    registry = getattr(module, "RULES", None) if module else {}
    if module is not None and not isinstance(registry, dict):
        fail("rules.py must define RULES, a dict of rule name -> function")
    unknown_rules = [r for r in rule_names if r not in registry]
    if unknown_rules:
        fail(f"rules {unknown_rules} are listed in pack.yaml but not defined in RULES")
    normalizer = getattr(module, "normalize", None) if module else None
    rules = tuple((r, registry[r]) for r in rule_names)
    return rules, normalizer, module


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
