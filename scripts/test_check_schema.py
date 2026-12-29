#!/usr/bin/env python3
"""Tests for schemas/did-document-v1.schema.json and scripts/check_schema.py.

They check that the schema is a draft 2020-12 schema whose `$id` is the URL
it is published at, that it accepts every DID Document the repository
carries and every document the reference resolver builds, that it rejects
each document of REFUSED at the member named there, and that its patterns
hold nothing a validator built on Go's `regexp`, ECMA-262 or Python's `re`
reads differently. python3 standard library only, but for one class:
AgreesWithTheJsonschemaPackage compares validate() with the jsonschema
package on every document of the other tests, and is skipped where the
package is missing.

Run from the repository root: python3 -m unittest discover -s scripts
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import check_schema as cs
import reference_resolver as rr

try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None

SCHEMA = cs.load_schema()
AGENT = "did:opena2a:agent:agent_conformance_test_001"
MCP = "did:opena2a:mcp_server:@modelcontextprotocol/server-filesystem"
DEPRECATED = "did:opena2a:agent:a2a-spec"
REGISTRY = "did:opena2a:registry:registry.example"
# Stand-in keys: 32 bytes counting up from 0, and from 32.
REGISTRY_KEY = rr.ed25519_multibase(bytes(range(32)))
OTHER_KEY = rr.ed25519_multibase(bytes(range(32, 64)))


def registry() -> rr.Registry:
    return rr.Registry.from_json({
        "authority": "registry.example",
        "baseUrl": "https://registry.example",
        "signingKeys": [REGISTRY_KEY],
        "created": "2026-02-15T00:00:00Z",
        "updated": "2026-09-08T00:00:00Z",
        "resources": [
            {"did": AGENT, "subjectKeys": [cs.SAMPLE_KEY, OTHER_KEY], "status": "active",
             "created": "2026-04-12T00:00:00Z", "updated": "2026-09-08T00:00:00Z"},
            {"did": MCP, "created": "2026-02-20T00:00:00Z", "updated": "2026-09-08T00:00:00Z"},
            {"did": DEPRECATED, "status": "deprecated",
             "created": "2026-03-01T00:00:00Z", "updated": "2026-09-08T00:00:00Z"},
        ],
    })


def resolved(did: str) -> dict:
    status, body = registry().resolve(did)
    assert status == 200, (did, status, body)
    return body["didDocument"]


def valid() -> dict:
    """The Section 5 shape with a key where the example has its placeholder."""
    return resolved(AGENT)


def at(document: dict, pointer: str):
    """(container, key) of the value `pointer` names in `document`."""
    parts = [int(p) if p.isdigit() else p for p in pointer.split("/")[1:]]
    node = document
    for part in parts[:-1]:
        node = node[part]
    return node, parts[-1]


def put(pointer: str, value):
    def change(document: dict) -> None:
        node, key = at(document, pointer)
        node[key] = value
    return change


def drop(pointer: str):
    def change(document: dict) -> None:
        node, key = at(document, pointer)
        del node[key]
    return change


KEY = "/verificationMethod/0/publicKeyMultibase"
# What the schema refuses: a name, the change made to valid(), and the JSON
# pointer and keyword of each failure it must report, no more and no fewer.
REFUSED = (
    ("no @context", drop("/@context"), [("", "required")]),
    ("@context a string", put("/@context", "https://www.w3.org/ns/did/v1"), [("/@context", "type")]),
    ("the DID Core context not first",
     put("/@context", ["https://w3id.org/security/suites/ed25519-2020/v1", "https://www.w3.org/ns/did/v1"]),
     [("/@context/0", "const")]),
    ("no ed25519-2020 context", put("/@context", ["https://www.w3.org/ns/did/v1"]), [("/@context", "contains")]),
    ("a context that is not a string",
     put("/@context/1", {"@vocab": "https://w3id.org/security/suites/ed25519-2020/v1"}),
     [("/@context/1", "type"), ("/@context", "contains")]),
    ("a context twice",
     put("/@context", ["https://www.w3.org/ns/did/v1"] + ["https://w3id.org/security/suites/ed25519-2020/v1"] * 2),
     [("/@context/2", "uniqueItems")]),
    ("no id", drop("/id"), [("", "required")]),
    ("an id that is not a string", put("/id", 7), [("/id", "type")]),
    ("an id of another method", put("/id", "did:web:registry.example"), [("/id", "pattern")]),
    ("a percent-encoded id", put("/id", "did:opena2a:mcp_server:%40scope%2Fname"), [("/id", "pattern")]),
    ("an id with a fragment", put("/id", AGENT + "#key-1"), [("/id", "pattern")]),
    ("an id with an uppercase resource type", put("/id", "did:opena2a:Agent:a"), [("/id", "pattern")]),
    ("an id without a resource id", put("/id", "did:opena2a:agent:"), [("/id", "pattern")]),
    ("an id followed by a line break", put("/id", AGENT + "\n"), [("/id", "not")]),
    ("no verificationMethod", drop("/verificationMethod"), [("", "required")]),
    ("an empty verificationMethod", put("/verificationMethod", []), [("/verificationMethod", "minItems")]),
    ("a verification method that is a reference", put("/verificationMethod/0", AGENT + "#key-1"),
     [("/verificationMethod/0", "type")]),
    ("a verification method id without a fragment", put("/verificationMethod/0/id", AGENT),
     [("/verificationMethod/0/id", "pattern")]),
    ("a verification method id that is a bare fragment", put("/verificationMethod/0/id", "#key-1"),
     [("/verificationMethod/0/id", "pattern")]),
    ("a verification method without a type", drop("/verificationMethod/0/type"), [("/verificationMethod/0", "required")]),
    ("a verification method with an empty type", put("/verificationMethod/0/type", ""),
     [("/verificationMethod/0/type", "minLength")]),
    ("a verification method without a controller", drop("/verificationMethod/0/controller"),
     [("/verificationMethod/0", "required")]),
    ("a controller with a fragment", put("/verificationMethod/0/controller", AGENT + "#key-1"),
     [("/verificationMethod/0/controller", "pattern")]),
    ("an Ed25519 key without publicKeyMultibase", drop(KEY), [("/verificationMethod/0", "required")]),
    ("the registry key placeholder", put(KEY, cs.PLACEHOLDER), [(KEY, "pattern")]),
    ("a key one character short", put(KEY, cs.SAMPLE_KEY[:-1]), [(KEY, "pattern")]),
    ("a key one character long", put(KEY, cs.SAMPLE_KEY + "1"), [(KEY, "pattern")]),
    ("a key with a character outside base58btc", put(KEY, cs.SAMPLE_KEY[:-1] + "0"), [(KEY, "pattern")]),
    # Revision 0.1 described the value as base64 after z (Section 5.1).
    ("a base64 key after z", put(KEY, "zPUAXw+hDiVqStwqnTRt+vJyYLM8uxJaMwM1V8Sr0Zgw="), [(KEY, "pattern")]),
    ("a key of another multicodec", put(KEY, "z6LS" + cs.SAMPLE_KEY[4:]), [(KEY, "pattern")]),
    ("a key followed by a line break", put(KEY, cs.SAMPLE_KEY + "\n"), [(KEY, "not")]),
    ("no assertionMethod", drop("/assertionMethod"), [("", "required")]),
    ("an empty assertionMethod", put("/assertionMethod", []), [("/assertionMethod", "minItems")]),
    ("an embedded key under assertionMethod",
     put("/assertionMethod/0", {"id": AGENT + "#registry-key", "type": rr.KEY_TYPE, "controller": REGISTRY,
                                "publicKeyMultibase": REGISTRY_KEY}),
     [("/assertionMethod/0", "type")]),
    ("an embedded key under authentication", put("/authentication/0", {"id": AGENT + "#key-1"}),
     [("/authentication/0", "type")]),
    ("authentication that is one reference, not a list", put("/authentication", AGENT + "#key-1"),
     [("/authentication", "type")]),
    ("an authentication reference without a fragment", put("/authentication/0", AGENT),
     [("/authentication/0", "pattern")]),
    ("an authentication reference twice", put("/authentication/1", AGENT + "#key-1"),
     [("/authentication/1", "uniqueItems")]),
    ("service that is an object", put("/service", {}), [("/service", "type")]),
    ("a service without an id", drop("/service/0/id"), [("/service/0", "required")]),
    ("a service without a type", drop("/service/0/type"), [("/service/0", "required")]),
    ("a service with a list of types", put("/service/0/type", ["TrustLookup"]), [("/service/0/type", "type")]),
    ("a service without an endpoint", drop("/service/0/serviceEndpoint"), [("/service/0", "required")]),
    ("a relative service endpoint", put("/service/0/serviceEndpoint", "/api/v1/trust/query?name=a"),
     [("/service/0/serviceEndpoint", "pattern")]),
    ("a service endpoint holding a space", put("/service/0/serviceEndpoint", "https://registry.example/a b"),
     [("/service/0/serviceEndpoint", "pattern")]),
    ("a service endpoint that is a map", put("/service/0/serviceEndpoint", {"uri": "https://registry.example/"}),
     [("/service/0/serviceEndpoint", "type")]),
    ("created as a date", put("/created", "2026-04-12"), [("/created", "pattern")]),
    ("created without an offset", put("/created", "2026-04-12T00:00:00"), [("/created", "pattern")]),
    ("updated as seconds since the epoch", put("/updated", 1789000000), [("/updated", "type")]),
    ("updated followed by a line break", put("/updated", "2026-09-08T00:00:00Z\n"), [("/updated", "not")]),
)


def add_jwk(document: dict) -> None:
    """The ML-DSA-65 JsonWebKey entry Section 5.3 records the reference deployment serving."""
    document["@context"].append("https://w3id.org/security/jwk/v1")
    document["verificationMethod"].append({
        "id": document["id"] + "#pqc-v1", "type": "JsonWebKey", "controller": document["id"],
        "publicKeyJwk": {"kty": "AKP", "alg": "ML-DSA-65", "pub": "AAAA"}})
    document["assertionMethod"].append(document["id"] + "#pqc-v1")


# What the schema accepts beyond the documents the resolver builds.
ACCEPTED = (
    ("no authentication", drop("/authentication")),
    ("an empty authentication", put("/authentication", [])),
    ("no service", drop("/service")),
    ("an empty service", put("/service", [])),
    ("no created", drop("/created")),
    ("no updated", drop("/updated")),
    ("a member the schema does not name", put("/alsoKnownAs", ["https://registry.example/agents/1"])),
    ("a verification method member the schema does not name", put("/verificationMethod/0/revoked", "2027-01-01T00:00:00Z")),
    ("a service type the specification does not list", put("/service/0/type", "AuditLog")),
    ("a service endpoint over http", put("/service/0/serviceEndpoint", "http://127.0.0.1:8080/api/v1/trust/query")),
    ("a timestamp with a fraction and an offset", put("/created", "2026-04-12T00:00:00.123456+02:00")),
    ("a verification method of another type", add_jwk),
    ("a fragment holding / and @", put("/authentication/0", AGENT + "#keys/a@b")),
)


def failures(document) -> list:
    """(pointer, keyword) for each failure of `document` against the schema."""
    return [tuple(error.split(": ", 2)[:2]) for error in cs.validate(document, SCHEMA)]


class TheSchemaIsPublishable(unittest.TestCase):
    def test_it_is_a_draft_2020_12_schema_whose_id_is_the_url_it_is_published_at(self):
        self.assertEqual(cs.check_schema_header(SCHEMA), [])
        self.assertEqual(SCHEMA["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(SCHEMA["$id"], "https://specs.opena2a.org/schemas/did/did-document-v1.schema.json")

    def test_a_wrong_dialect_or_id_is_reported(self):
        self.assertEqual(len(cs.check_schema_header({"$schema": cs.DIALECT, "$id": cs.ID_BASE + "other.json"})), 1)
        self.assertEqual(len(cs.check_schema_header({"$id": SCHEMA["$id"]})), 1)

    def test_schemas_holds_this_schema_only(self):
        # check_schema.py reads one schema; a second one needs its own documents and tests.
        self.assertEqual(sorted(p.name for p in cs.SCHEMA.parent.glob("*.json")), [cs.SCHEMA.name])

    def test_the_file_ends_with_one_line_feed_and_holds_no_carriage_return(self):
        data = cs.SCHEMA.read_bytes()
        self.assertTrue(data.endswith(b"}\n"))
        self.assertNotIn(b"\r", data)

    def test_every_ref_resolves_and_every_def_is_used(self):
        refs = set()

        def walk(node):
            if isinstance(node, dict):
                if isinstance(node.get("$ref"), str):
                    refs.add(node["$ref"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(SCHEMA)
        for ref in refs:
            cs.resolve_ref(ref, SCHEMA)
        self.assertEqual(refs, {f"#/$defs/{name}" for name in SCHEMA["$defs"]})


def patterns(node, where: str = "") -> list:
    """(pointer, subschema) for each subschema that holds a string `pattern`."""
    found = []
    if isinstance(node, dict):
        if isinstance(node.get("pattern"), str):
            found.append((where, node))
        for key, value in node.items():
            found += patterns(value, f"{where}/{key}")
    elif isinstance(node, list):
        for n, value in enumerate(node):
            found += patterns(value, f"{where}/{n}")
    return found


class Patterns(unittest.TestCase):
    def test_each_compiles_and_holds_no_lookaround_and_no_escape_but_a_dot_or_a_line_feed(self):
        # Go's regexp refuses a lookaround group and a \u escape, and the engines differ on \d, \s and \w.
        self.assertTrue(patterns(SCHEMA))
        for where, sub in patterns(SCHEMA):
            with self.subTest(where):
                re.compile(sub["pattern"])
                self.assertEqual(re.findall(r"\(\?(?!:)", sub["pattern"]), [])
                self.assertLessEqual(set(re.findall(r"\\(.)", sub["pattern"], re.S)), {".", "n"})

    def test_each_that_ends_with_a_dollar_sits_beside_a_not_that_rejects_a_line_break(self):
        anchored = [(where, sub) for where, sub in patterns(SCHEMA) if sub["pattern"].endswith("$")]
        self.assertEqual(len(anchored), 5)
        for where, sub in anchored:
            with self.subTest(where):
                self.assertTrue(sub["pattern"].startswith("^"))
                self.assertEqual(sub.get("not"), {"type": "string", "pattern": "\\n"})

    def test_no_did_pattern_reads_as_a_did_to_the_syntax_checks(self):
        # check_did_syntax.py and the family check did-example-forms read JSON files for
        # did:opena2a strings; a pattern passes them as a template, by the bracket after the prefix.
        text = cs.SCHEMA.read_text(encoding="utf-8")
        for match in re.finditer(r"did:opena2a:[^\s`\"'),;|<>\\]+", text):
            with self.subTest(match.group()):
                self.assertTrue(re.search(r"[{}<>\[\]]|:$|\.\.\.", match.group()))

    def test_the_key_pattern_admits_every_ed25519_key_and_what_it_admits_is_48_characters(self):
        key = SCHEMA["$defs"]["verificationMethod"]["then"]["properties"]["publicKeyMultibase"]
        samples = [bytes(32), bytes([255]) * 32, bytes(range(32)), bytes([255]) + bytes(31), bytes(31) + bytes([1])]
        samples += [bytes([(n * 37 + i * 11) % 256 for i in range(32)]) for n in range(200)]
        for raw in samples:
            value = rr.ed25519_multibase(raw)
            self.assertEqual(len(value), 48)
            self.assertEqual(cs.validate(value, key), [], raw.hex())
        # A multicodec whose first byte is not 0xed does not begin z6Mk.
        for prefix in (b"\xec\x01", b"\xee\x01"):
            for raw in (bytes(32), bytes([255]) * 32):
                self.assertNotEqual(cs.validate("z" + rr.base58btc_encode(prefix + raw), key), [], prefix.hex())

    def test_the_key_pattern_does_not_decode_the_key(self):
        # 34 bytes that begin 0xed00 also encode to z6Mk and 44 characters, so the pattern
        # admits them: the schema's description leaves the decoding to the checker, and
        # the reference resolver's decoder refuses them.
        key = SCHEMA["$defs"]["verificationMethod"]["then"]["properties"]["publicKeyMultibase"]
        value = "z" + rr.base58btc_encode(b"\xed\x00" + bytes(32))
        self.assertEqual(cs.validate(value, key), [])
        with self.assertRaises(ValueError):
            rr.ed25519_key(value)
        self.assertIn("a publicKeyMultibase decodes to 0xed01 followed by 32 bytes", SCHEMA["description"])


class AcceptsTheDocumentsOfTheRepository(unittest.TestCase):
    def test_check_schema_passes(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cs.main([]), 0, out.getvalue())
        self.assertRegex(out.getvalue(), r"^\d+ documents match schemas/did-document-v1\.schema\.json, ")

    def test_it_reads_the_section_5_example_every_example_and_every_vector(self):
        names = [name for name, _ in cs.documents()]
        files = sorted(p.relative_to(cs.ROOT).as_posix() for p in cs.EXAMPLES.rglob("*.json"))
        vectors = sorted(f"{p.relative_to(cs.ROOT).as_posix()} didDocument" for p in cs.VECTORS.glob("*.json"))
        self.assertTrue(files and vectors)
        self.assertEqual(sorted(names), sorted(["did-method-opena2a.md Section 5"] + files + vectors))

    def test_a_document_as_written_fails_at_its_placeholder_and_nowhere_else(self):
        for name, document in cs.documents():
            with self.subTest(name):
                held = cs.placeholders(document)
                self.assertEqual(failures(document), [(pointer, "pattern") for pointer in held])
                self.assertEqual(failures(cs.with_sample_key(document)), [])

    def test_the_placeholder_is_what_the_section_5_example_carries(self):
        example = cs.section_5_example()
        self.assertEqual(cs.placeholders(example), ["/verificationMethod/1/publicKeyMultibase"])
        self.assertEqual(example["verificationMethod"][0]["publicKeyMultibase"], cs.SAMPLE_KEY)

    def test_a_failure_elsewhere_in_a_document_with_a_placeholder_is_reported(self):
        document = cs.section_5_example()
        del document["assertionMethod"]
        document["verificationMethod"][0]["publicKeyMultibase"] = "z6Mk"
        self.assertEqual(cs.check_document("example", document, SCHEMA), [
            "example: : required: assertionMethod is missing",
            "example: /verificationMethod/0/publicKeyMultibase: pattern: does not match ^z6Mk[1-9A-HJ-NP-Za-km-z]{44}$",
            "example: with a key in place of the placeholder: : required: assertionMethod is missing",
            "example: with a key in place of the placeholder: /verificationMethod/0/publicKeyMultibase: pattern: "
            "does not match ^z6Mk[1-9A-HJ-NP-Za-km-z]{44}$",
        ])

    def test_main_exits_1_naming_a_document_that_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "examples" / "conformance").mkdir(parents=True)
            (root / "vectors").mkdir()
            (root / cs.SPEC.name).write_text(cs.SPEC.read_text(encoding="utf-8"), encoding="utf-8")
            document = valid()
            del document["id"]
            (root / "examples" / "agent.json").write_text(json.dumps(document), encoding="utf-8")
            docs = cs.documents(root)
            self.assertEqual([name for name, _ in docs], ["did-method-opena2a.md Section 5", "examples/agent.json"])
            self.assertEqual(cs.check_document(*docs[1], SCHEMA), ["examples/agent.json: : required: id is missing"])


class AcceptsWhatTheReferenceResolverBuilds(unittest.TestCase):
    def test_each_document(self):
        for did in (AGENT, MCP, DEPRECATED, REGISTRY):
            with self.subTest(did):
                self.assertEqual(failures(resolved(did)), [])

    def test_the_deactivated_document_has_no_service_and_the_keyless_one_no_authentication(self):
        self.assertNotIn("service", resolved(DEPRECATED))
        self.assertNotIn("authentication", resolved(MCP))

    def test_a_resolution_result_is_not_a_did_document(self):
        status, result = registry().resolve(AGENT)
        self.assertEqual(status, 200)
        self.assertEqual(sorted(set(failures(result))), [("", "required")])


class Refuses(unittest.TestCase):
    def test_the_document_the_changes_are_made_to_is_accepted(self):
        self.assertEqual(failures(valid()), [])

    def test_each_refused_document_at_the_member_named(self):
        for name, change, expected in REFUSED:
            with self.subTest(name):
                document = valid()
                change(document)
                self.assertEqual(sorted(failures(document)), sorted(expected))

    def test_names_are_distinct(self):
        names = [entry[0] for entry in REFUSED + ACCEPTED]
        self.assertEqual(len(names), len(set(names)))

    def test_what_is_not_an_object(self):
        for value in ([], "did:opena2a:agent:a", 1, None, True):
            with self.subTest(value=value):
                self.assertEqual(failures(value), [("", "type")])

    def test_each_accepted_document(self):
        for name, change in ACCEPTED:
            with self.subTest(name):
                document = valid()
                before = copy.deepcopy(document)
                change(document)
                self.assertNotEqual(document, before)
                self.assertEqual(failures(document), [])


@unittest.skipUnless(Draft202012Validator, "the 'jsonschema' package is required (pip install jsonschema)")
class AgreesWithTheJsonschemaPackage(unittest.TestCase):
    def package_failures(self, document) -> list:
        """(pointer, keyword) per failure the package reports, a repeated item named as validate() names it."""
        found = []
        for error in Draft202012Validator(SCHEMA).iter_errors(document):
            where = "".join("/" + cs.pointer_escape(str(part)) for part in error.absolute_path)
            if error.validator == "uniqueItems":
                items = error.instance
                where += "".join(f"/{n}" for n, item in enumerate(items) if any(cs.same(item, o) for o in items[:n]))
            found.append((where, error.validator))
        return sorted(found)

    def test_the_schema_is_valid_under_its_dialect(self):
        Draft202012Validator.check_schema(SCHEMA)

    def test_every_document_of_these_tests(self):
        cases = []
        for name, change, *_ in REFUSED + ACCEPTED:
            document = valid()
            change(document)
            cases.append((name, document))
        for name, document in cs.documents():
            cases += [(name, document), (f"{name} with a key", cs.with_sample_key(document))]
        cases += [(did, resolved(did)) for did in (AGENT, MCP, DEPRECATED, REGISTRY)]
        cases += [("a resolution result", registry().resolve(AGENT)[1])]
        cases += [(repr(value), value) for value in ([], "did:opena2a:agent:a", 1, None, True)]
        for name, document in cases:
            with self.subTest(name):
                self.assertEqual(sorted(failures(document)), self.package_failures(document))


class Validator(unittest.TestCase):
    def test_it_reads_every_keyword_the_schema_uses(self):
        def keywords(node, found):
            if isinstance(node, dict):
                found.update(node)
                for key, value in node.items():
                    if key in ("properties", "$defs"):
                        for sub in value.values():
                            keywords(sub, found)
                    elif key in ("items", "contains", "not", "if", "then"):
                        keywords(value, found)
                    elif key == "prefixItems":
                        for sub in value:
                            keywords(sub, found)
            return found

        used = keywords(SCHEMA, set())
        self.assertLessEqual(used, cs.KEYWORDS | cs.ANNOTATIONS)
        # Each keyword validate() reads is in the schema, so REFUSED exercises it.
        self.assertEqual(cs.KEYWORDS - used, set())

    def test_it_refuses_a_keyword_it_does_not_read(self):
        for schema in ({"additionalProperties": False}, {"properties": {"a": {"maxLength": 3}}},
                       {"items": {"enum": [1]}}, {"then": {}}, {"type": "text"}, {"$ref": "other.json"},
                       {"$ref": "#/$defs/missing"}, 7):
            with self.subTest(schema=schema):
                with self.assertRaises(cs.SchemaError):
                    cs.validate({"a": "abcd"} if schema != {"items": {"enum": [1]}} else [1], schema)

    def test_json_equality(self):
        self.assertTrue(cs.same({"a": [1, "x"], "b": None}, {"b": None, "a": [1.0, "x"]}))
        for a, b in ((True, 1), (0, False), ("1", 1), ([1, 2], [2, 1]), ({"a": 1}, {"a": 1, "b": 1}), ([], {}),
                     (None, False), ([1], 1)):
            with self.subTest(a=a, b=b):
                self.assertFalse(cs.same(a, b))
        self.assertEqual(cs.validate([1, True, 1.0], {"uniqueItems": True}), ["/2: uniqueItems: the item repeats an earlier one"])
        self.assertEqual(cs.validate(True, {"const": 1}), [": const: expected 1"])

    def test_booleans_and_if_without_then(self):
        self.assertEqual(cs.validate(1, True), [])
        self.assertEqual(cs.validate(1, False), [": false schema: no value is accepted"])
        self.assertEqual(cs.validate(1, {"if": {"type": "integer"}}), [])
        self.assertEqual(cs.validate(1, {"if": {"type": "integer"}, "then": {"const": 2}}), [": const: expected 2"])
        self.assertEqual(cs.validate("a", {"if": {"type": "integer"}, "then": {"const": 2}}), [])

    def test_a_member_name_is_escaped_in_the_pointer(self):
        schema = {"properties": {"a/b~c": {"type": "string"}}}
        self.assertEqual(cs.validate({"a/b~c": 1}, schema), ["/a~1b~0c: type: expected string"])


if __name__ == "__main__":
    unittest.main()
