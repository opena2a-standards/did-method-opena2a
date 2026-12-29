#!/usr/bin/env python3
"""Validate the repository's DID Documents against schemas/did-document-v1.schema.json.

The schema is the machine-readable form of the DID Document structure of
Section 5 of the specification, published so that a checker can vendor it at
a pinned commit. This script validates against it every DID Document the
repository carries: the documents under examples/ and examples/conformance/,
the Section 5 example of the specification, and the `didDocument` of each
resolution vector under vectors/.

The Section 5 example and the documents under examples/ carry a placeholder
where the issuing registry's key goes, PLACEHOLDER below, which is not a key
and which the schema rejects (Section 5.1 gives the form of a key). Each
document is validated twice: as written, where the only failures allowed are
at a `publicKeyMultibase` that holds the placeholder, and with SAMPLE_KEY in
the placeholder's place, where no failure is allowed.

validate() reads the keywords of JSON Schema draft 2020-12 that the schema
uses, listed in KEYWORDS and ANNOTATIONS, and raises SchemaError on any
other, so a keyword it does not read cannot pass unnoticed. It evaluates
`pattern` with `re.search`, as the jsonschema package does. Exit 1 on any
failure. python3 standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schemas" / "did-document-v1.schema.json"
SPEC = ROOT / "did-method-opena2a.md"
EXAMPLES = ROOT / "examples"
VECTORS = ROOT / "vectors"
DIALECT = "https://json-schema.org/draft/2020-12/schema"
ID_BASE = "https://specs.opena2a.org/schemas/did/"

# What the Section 5 example and examples/ carry where the registry key goes.
PLACEHOLDER = "z6Mk<base58btc of 0xed01 || registry Ed25519 public key>"
# The publicKeyMultibase of the RFC 8032 Section 7.1 Test 2 public key, the
# TEST-ONLY subject key of the Section 5 example, put where the placeholder is.
SAMPLE_KEY = "z6MkiaMbhXHNA4eJVCCj8dbzKzTgYDKf6crKgHVHid1F1WCT"

ANNOTATIONS = frozenset({"$schema", "$id", "$defs", "title", "description", "format", "examples"})
KEYWORDS = frozenset({
    "$ref", "type", "const", "pattern", "minLength", "not", "if", "then", "required", "properties",
    "prefixItems", "items", "contains", "minItems", "uniqueItems",
})
TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


class SchemaError(Exception):
    """The schema holds something validate() does not read."""


def same(a, b) -> bool:
    """JSON equality: true and 1 differ, and member order does not count."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return False
    return type(a) is type(b) and a == b or \
        all(isinstance(v, (int, float)) for v in (a, b)) and a == b


def pointer_escape(member: str) -> str:
    return member.replace("~", "~0").replace("/", "~1")


def resolve_ref(ref: str, root: dict) -> dict:
    if not ref.startswith("#/"):
        raise SchemaError(f"$ref {ref!r} is not a pointer into this schema")
    node = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise SchemaError(f"$ref {ref!r} points at nothing")
        node = node[part]
    return node


def validate(instance, schema, root=None, at: str = "") -> list:
    """Return one line per failure of `instance` against `schema`: the JSON pointer of the
    value that fails ("" for the whole instance), the keyword, and what was expected."""
    root = schema if root is None else root
    if schema is True:
        return []
    if schema is False:
        return [f"{at}: false schema: no value is accepted"]
    if not isinstance(schema, dict):
        raise SchemaError(f"a schema is an object or a boolean, not {schema!r}")
    unknown = sorted(schema.keys() - KEYWORDS - ANNOTATIONS)
    if unknown:
        raise SchemaError(f"validate() does not read the keyword(s) {', '.join(unknown)}")
    if "then" in schema and "if" not in schema:
        raise SchemaError("then without if")

    errors = []

    def fail(keyword: str, expected: str, where: str = at) -> None:
        errors.append(f"{where}: {keyword}: {expected}")

    if "$ref" in schema:
        errors += validate(instance, resolve_ref(schema["$ref"], root), root, at)
    if "type" in schema:
        if schema["type"] not in TYPES:
            raise SchemaError(f"type {schema['type']!r}")
        if not TYPES[schema["type"]](instance):
            fail("type", f"expected {schema['type']}")
    if "const" in schema and not same(instance, schema["const"]):
        fail("const", f"expected {json.dumps(schema['const'])}")
    if "not" in schema and not validate(instance, schema["not"], root, at):
        fail("not", f"the value matches {json.dumps(schema['not'])}")
    if "if" in schema and not validate(instance, schema["if"], root, at):
        errors += validate(instance, schema.get("then", True), root, at)

    if isinstance(instance, str):
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            fail("pattern", f"does not match {schema['pattern']}")
        if "minLength" in schema and len(instance) < schema["minLength"]:
            fail("minLength", f"shorter than {schema['minLength']}")

    if isinstance(instance, dict):
        for member in schema.get("required", []):
            if member not in instance:
                fail("required", f"{member} is missing")
        for member, sub in schema.get("properties", {}).items():
            if member in instance:
                errors += validate(instance[member], sub, root, f"{at}/{pointer_escape(member)}")

    if isinstance(instance, list):
        prefix = schema.get("prefixItems", [])
        for n, (item, sub) in enumerate(zip(instance, prefix)):
            errors += validate(item, sub, root, f"{at}/{n}")
        if "items" in schema:
            for n, item in enumerate(instance[len(prefix):], len(prefix)):
                errors += validate(item, schema["items"], root, f"{at}/{n}")
        if "contains" in schema and all(validate(item, schema["contains"], root, at) for item in instance):
            fail("contains", f"no item matches {json.dumps(schema['contains'])}")
        if "minItems" in schema and len(instance) < schema["minItems"]:
            fail("minItems", f"fewer than {schema['minItems']} item(s)")
        if schema.get("uniqueItems"):
            for n, item in enumerate(instance):
                if any(same(item, other) for other in instance[:n]):
                    fail("uniqueItems", "the item repeats an earlier one", f"{at}/{n}")
    return errors


def load_schema(path: Path = SCHEMA) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def section_5_example(spec: Path = SPEC) -> dict:
    """The DID Document under Section 5 of the specification."""
    lines = spec.read_text(encoding="utf-8").splitlines()
    try:
        start = lines.index("## 5. DID Document structure")
        opening = lines.index("```json", start)
        closing = lines.index("```", opening + 1)
    except ValueError:
        raise SystemExit(f"{spec.name}: no json block under '## 5. DID Document structure'")
    return json.loads("\n".join(lines[opening + 1:closing]))


def documents(root: Path = ROOT) -> list:
    """(name, DID Document) for each document the repository carries."""
    found = [(f"{SPEC.name} Section 5", section_5_example(root / SPEC.name))]
    for path in sorted((root / "examples").glob("*.json")) + sorted((root / "examples" / "conformance").glob("*.json")):
        found.append((path.relative_to(root).as_posix(), json.loads(path.read_text(encoding="utf-8"))))
    for path in sorted((root / "vectors").glob("*.json")):
        vector = json.loads(path.read_text(encoding="utf-8"))
        document = vector.get("resolutionResult", {}).get("didDocument") if isinstance(vector, dict) else None
        if not isinstance(document, dict):
            raise SystemExit(f"{path.relative_to(root).as_posix()}: no resolutionResult.didDocument object")
        found.append((f"{path.relative_to(root).as_posix()} didDocument", document))
    return found


def placeholders(document) -> list:
    """The JSON pointer of each verificationMethod entry's publicKeyMultibase that holds PLACEHOLDER."""
    methods = document.get("verificationMethod") if isinstance(document, dict) else None
    return [f"/verificationMethod/{n}/publicKeyMultibase"
            for n, method in enumerate(methods if isinstance(methods, list) else [])
            if isinstance(method, dict) and method.get("publicKeyMultibase") == PLACEHOLDER]


def with_sample_key(document: dict) -> dict:
    """A copy of `document` with SAMPLE_KEY wherever placeholders() finds PLACEHOLDER."""
    copy = json.loads(json.dumps(document))
    for pointer in placeholders(copy):
        copy["verificationMethod"][int(pointer.split("/")[2])]["publicKeyMultibase"] = SAMPLE_KEY
    return copy


def check_document(name: str, document: dict, schema: dict) -> list:
    """Failures of `document` other than at the placeholder, and any failure once a key replaces it."""
    held = placeholders(document)
    problems = [f"{name}: {error}" for error in validate(document, schema)
                if error.split(": ", 1)[0] not in held]
    if held:
        problems += [f"{name}: with a key in place of the placeholder: {error}"
                     for error in validate(with_sample_key(document), schema)]
    return problems


def check_schema_header(schema: dict, path: Path = SCHEMA) -> list:
    problems = []
    if schema.get("$schema") != DIALECT:
        problems.append(f"{path.name}: $schema is not {DIALECT}")
    if schema.get("$id") != ID_BASE + path.name:
        problems.append(f"{path.name}: $id is not {ID_BASE}{path.name}")
    return problems


def main(argv: list | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.split("\n\n")[0]).parse_args(argv)
    schema = load_schema()
    problems = check_schema_header(schema)
    docs = documents()
    with_placeholder = 0
    for name, document in docs:
        problems += check_document(name, document, schema)
        with_placeholder += bool(placeholders(document))
    for problem in problems:
        print(f"FAIL  {problem}")
    if problems:
        print(f"{len(docs)} documents, {len(problems)} failures")
        return 1
    print(f"{len(docs)} documents match schemas/{SCHEMA.name}, "
          f"{with_placeholder} of them once a key replaces the registry key placeholder")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SchemaError as exc:
        print(f"schemas/{SCHEMA.name}: {exc}", file=sys.stderr)
        sys.exit(2)
