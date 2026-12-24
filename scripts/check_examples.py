#!/usr/bin/env python3
"""Check the DID Documents under examples/ against the 0.2 shape.

examples/ holds one document per resource type the reference deployment
serves, plus the registry self-DID. examples/conformance/ holds identifiers
that the conformance suites carry and the deployment does not serve. Offline,
this checks the file set, the 0.2 shape (Section 5) and the service endpoint
encoding the deployment emits. `--live` also resolves each DID against the
reference deployment. A 200 reply is read in both shapes Section 4.2 gives
it: a DID resolution result, whose `didDocument` member is the document and
whose `didDocumentMetadata` is its metadata, or the bare DID Document, which
has no metadata. A resolution result must name the registry in
`didDocumentMetadata.issuingRegistry` (Section 3.5), and one that reports
`deactivated` true (Section 4.4) is reported as deactivated, its services
and keys not compared; a bare document is accepted without metadata, as the
Implementation status note of Section 3.5 records the deployment returning
it. A top-level document must answer 200 with the same `id` and `service`. A
top-level DID whose resource-id holds "/" or "@" is also resolved in its
percent-encoded form (Section 3.1.1), which must answer 200 with the same
document, as the Implementation status note of Section 4.2 records; the two
documents are compared, not their metadata, where the encoded reply may
carry `canonicalId`. A top-level document's keys must have the layout the
Implementation status notes of Sections 5.1 and 5.3 record for the
deployment, each registry-controlled Ed25519 key carrying the registry's
`#signing-key` value. A conformance document must answer 404, and so must
each registry DID the Implementation status note of Section 4.2 lists, none
of them the registry's self-identifier; the DID that the not-found note of
Section 8.4 names must answer 404 with the body that note records. python3
standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
CONFORMANCE = EXAMPLES / "conformance"
RESOURCE_TYPES = ROOT / "registries" / "resource-types.json"
BASE = "https://api.oa2a.org"
REGISTRY_DID = "did:opena2a:registry:opena2a.org"
CONTEXT = ["https://www.w3.org/ns/did/v1", "https://w3id.org/security/suites/ed25519-2020/v1"]
# Registered types the reference deployment resolves (measured 2026-10-11;
# authority and publisher DIDs answer 404).
SERVED = ("agent", "mcp_server", "ai_tool", "llm", "skill")
# The deployment catalogues agents under the deprecated alias a2a_agent
# (Section 3.2) and puts that type in trust-lookup and badge URLs; its trust
# lookup answers 404 for type=agent.
CATALOG_TYPE = {"agent": "a2a_agent"}
# Spec Section 8.4 records the deployment's 404 reply to this DID, which it
# has no record of; `--live` compares the reply with not_found_body().
NOT_FOUND_DID = "did:opena2a:agent:agent_conformance_test_001"
SPEC = "did-method-opena2a.md"
# Registry DIDs other than the self-identifier that the deployment has not
# registered. Section 4.2 requires 404 for each, and its Implementation status
# note records 404 for these (measured 2026-10-21; on 2026-10-11 the first three
# answered 200 with the registry's own DID Document).
UNREGISTERED_REGISTRIES = (
    "did:opena2a:registry:evil.test",
    "did:opena2a:registry:example.com",
    "did:opena2a:registry:api.oa2a.org",
    "did:opena2a:registry:OPENA2A.ORG",
    "did:opena2a:registry:OpenA2A.org",
    "did:opena2a:registry:opena2a.org.",
)
DID_RE = re.compile(r"^did:opena2a:([a-z][a-z_]*):([A-Za-z0-9._/@:-]+)$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
ED25519 = "Ed25519VerificationKey2020"
JWK_CONTEXT = "https://w3id.org/security/jwk/v1"


def deployment_keys(did: str) -> dict:
    """The key layout the reference deployment serves for `did`, as key_layout() reads it.

    Spec Section 5.1 (Implementation status) records the resource layout: one
    registry key, under both relationships. Section 5.3 records the registry
    layout: #signing-key and #key-v1 with the same Ed25519 key material,
    #pqc-v1 an ML-DSA-65 JsonWebKey, the jwk/v1 context, #signing-key alone
    under authentication and all three under assertionMethod.
    """
    if did == REGISTRY_DID:
        return {
            "@context": CONTEXT + [JWK_CONTEXT],
            "verificationMethod": [
                ("#signing-key", ED25519, did),
                ("#key-v1", ED25519, did),
                ("#pqc-v1", "JsonWebKey", did, "AKP", "ML-DSA-65"),
            ],
            "authentication": ["#signing-key"],
            "assertionMethod": ["#signing-key", "#key-v1", "#pqc-v1"],
        }
    return {
        "@context": CONTEXT,
        "verificationMethod": [("#registry-key", ED25519, REGISTRY_DID)],
        "authentication": ["#registry-key"],
        "assertionMethod": ["#registry-key"],
    }


def key_layout(doc: dict) -> dict:
    """The contexts, each verification method's fragment, type and controller
    (and a JWK's kty and alg), and each relationship's fragments; no key values."""
    did = doc.get("id", "")

    def fragment(ref):
        return ref[len(did):] if isinstance(ref, str) and ref.startswith(did + "#") else ref

    def entry(vm):
        if not isinstance(vm, dict):
            return vm
        found = (fragment(vm.get("id")), vm.get("type"), vm.get("controller"))
        jwk = vm.get("publicKeyJwk")
        return found + (jwk.get("kty"), jwk.get("alg")) if isinstance(jwk, dict) else found

    def each(field, read):
        value = doc.get(field, [])
        return [read(v) for v in value] if isinstance(value, list) else value

    return {
        "@context": doc.get("@context"),
        "verificationMethod": each("verificationMethod", entry),
        "authentication": each("authentication", fragment),
        "assertionMethod": each("assertionMethod", fragment),
    }


def describe(value) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(describe(v) for v in value) + "]"
    if isinstance(value, tuple):
        return " ".join(str(v) for v in value)
    return str(value)


def check_live_keys(name: str, live: dict) -> list:
    did = live.get("id", "")
    section = "5.3" if did == REGISTRY_DID else "5.1"
    got, want = key_layout(live), deployment_keys(did)
    return [f"{name}: live {field} {describe(got[field])} differs from the layout spec Section {section} "
            f"records for the deployment, {describe(want[field])}"
            for field in want if got[field] != want[field]]


def check_live_key_values(live_docs: list) -> list:
    """Each registry-controlled Ed25519 key must carry the registry's #signing-key value.

    A verificationMethod that is not a list of objects is left to check_live_keys.
    """
    def methods(doc):
        value = doc.get("verificationMethod", [])
        return [vm for vm in value if isinstance(vm, dict)] if isinstance(value, list) else []

    registry = next((live for _, live in live_docs if live.get("id") == REGISTRY_DID), None)
    if registry is None:
        return []
    signing_id = f"{REGISTRY_DID}#signing-key"
    signing = next((vm.get("publicKeyMultibase") for vm in methods(registry) if vm.get("id") == signing_id), None)
    if not signing:
        return []
    problems = []
    for name, live in live_docs:
        section = "5.3" if live.get("id") == REGISTRY_DID else "5.1"
        for vm in methods(live):
            if vm.get("id") == signing_id:
                continue
            if vm.get("controller") == REGISTRY_DID and vm.get("type") == ED25519 \
                    and vm.get("publicKeyMultibase") != signing:
                problems.append(f"{name}: {vm.get('id')} does not carry the key {signing_id} carries "
                                f"(spec Section {section})")
    return problems


def percent_encoded(did: str) -> str:
    """`did` with "/" and "@" in its resource-id percent-encoded, the percent-encoded
    serialization of Section 3.1.1. A DID that DID_RE does not match is returned as is."""
    m = DID_RE.match(did)
    if not m:
        return did
    rtype, rid = m.groups()
    return f"did:opena2a:{rtype}:{quote(rid, safe=':')}"


def resolution_result(body) -> tuple:
    """Return (document, metadata, problem) for the parsed body of a 200 reply.

    Section 4.2 gives the reply two shapes. A body with a `didDocument` member
    is a DID resolution result: the document is that member and the metadata
    its `didDocumentMetadata`, {} when the result has none. Any other object is
    the bare DID Document, and its metadata is None. problem says what the
    reply carries where a JSON object belongs, as the words that follow
    "answered 200 with"; document and metadata are then None.
    """
    if not isinstance(body, dict):
        return None, None, "a body that is not a JSON object"
    if "didDocument" not in body:
        return body, None, None
    document, metadata = body["didDocument"], body.get("didDocumentMetadata", {})
    for member, value in (("didDocument", document), ("didDocumentMetadata", metadata)):
        if not isinstance(value, dict):
            return None, None, f"a resolution result whose {member} is not a JSON object"
    return document, metadata, None


def check_live_metadata(name: str, did: str, metadata: dict) -> tuple:
    """Return (problems, deactivated) for the `didDocumentMetadata` of the resolution result for `did`.

    Section 3.5: `issuingRegistry` is the registry's self-identifier, the
    comparison check_vectors.py makes for each vector. Section 4.4: a result
    that reports `deactivated` true carries a document without active services,
    so the caller does not compare that document's services or keys.
    """
    problems = []
    issuer = metadata.get("issuingRegistry")
    if issuer != REGISTRY_DID:
        found = "absent" if "issuingRegistry" not in metadata else json.dumps(issuer)
        problems.append(f"{name}: didDocumentMetadata.issuingRegistry is {found}, expected {REGISTRY_DID} "
                        f"(spec Section 3.5)")
    deactivated = metadata.get("deactivated") is True
    if deactivated:
        problems.append(f"{name}: {did} resolved as deactivated (didDocumentMetadata.deactivated is true), "
                        f"where an example names a DID that resolves as active (spec Section 4.4)")
    return problems, deactivated


def check_live_encoded(name: str, did: str, live: dict) -> list:
    """The percent-encoded form of `did` must resolve to `live`, the document `did` resolved to.

    Section 3.1.2: a resolver decodes before lookup, so both forms resolve to one
    DID Document, whose id is the canonical form. A DID with nothing to encode
    is not requested again. The reply is a bare document or a resolution result,
    whatever shape `live` came in, and the documents alone are compared:
    Section 4.2 lets the encoded reply carry `didDocumentMetadata.canonicalId`.
    """
    encoded = percent_encoded(did)
    if encoded == did:
        return []
    status, other, error = resolve(encoded)
    if error:
        return [f"{name}: {encoded}: {error}"]
    if status != 200:
        return [f"{name}: {encoded} answered {status}, expected 200 and the document {did} resolved to "
                f"(spec Sections 3.1.2 and 4.2)"]
    other, _, problem = resolution_result(other)
    if problem:
        return [f"{name}: {encoded} answered 200 with {problem}"]
    missing = object()
    differ = sorted(k for k in live.keys() | other.keys() if live.get(k, missing) != other.get(k, missing))
    if differ:
        return [f"{name}: {encoded} resolved to a document that differs from the one {did} resolved to "
                f"in {', '.join(differ)} (spec Section 3.1.2)"]
    return []


def service_endpoints(did: str, rtype: str, rid: str) -> list:
    # Query values are fully escaped; the badge path segment keeps "@" and ":"
    # and escapes "/", as the deployment emits them.
    return [
        {"id": f"{did}#trust-lookup", "type": "TrustLookup",
         "serviceEndpoint": f"{BASE}/api/v1/trust/query?name={quote(rid, safe='')}&type={rtype}"},
        {"id": f"{did}#trust-proof", "type": "TrustProof",
         "serviceEndpoint": f"{BASE}/api/v1/trust/proof?did={quote(did, safe='')}"},
        {"id": f"{did}#badge", "type": "TrustBadge",
         "serviceEndpoint": f"{BASE}/badge/{rtype}/{quote(rid, safe='@:')}"},
    ]


def check_doc(name: str, doc: dict, registered: set, expect_type: str | None, served: bool) -> list:
    problems = []
    did = doc.get("id", "")
    m = DID_RE.match(did)
    if not m:
        return [f"{name}: id {did!r} is not a did:opena2a DID (Section 3.1)"]
    rtype, rid = m.groups()
    if expect_type and rtype != expect_type:
        problems.append(f"{name}: id {did} has resource type {rtype}, expected {expect_type}")
    if rtype not in registered:
        problems.append(f"{name}: resource type {rtype} is not registered (Section 3.2)")
    if doc.get("@context") != CONTEXT:
        problems.append(f"{name}: @context differs from the Section 5 contexts")
    for field in ("created", "updated"):
        if not TIME_RE.match(str(doc.get(field, ""))):
            problems.append(f"{name}: {field} is not an RFC 3339 UTC timestamp")

    vms = {}
    for vm in doc.get("verificationMethod", []):
        vid = vm.get("id", "")
        vms[vid] = vm
        if not vid.startswith(did + "#"):
            problems.append(f"{name}: verification method {vid} is not a fragment of {did}")
        if vm.get("type") != "Ed25519VerificationKey2020":
            problems.append(f"{name}: {vid} type is {vm.get('type')}, expected Ed25519VerificationKey2020")
        if not str(vm.get("publicKeyMultibase", "")).startswith("z6Mk"):
            problems.append(f"{name}: {vid} publicKeyMultibase does not begin z6Mk (Section 5.1)")
    auth = doc.get("authentication", [])
    assertion = doc.get("assertionMethod", [])

    if rtype == "registry":
        key = f"{did}#signing-key"
        if list(vms) != [key] or vms[key].get("controller") != did:
            problems.append(f"{name}: expected one key {key} controlled by {did} (Section 5.3)")
        if auth != [key] or assertion != [key]:
            problems.append(f"{name}: {key} must be the only authentication and assertionMethod entry")
        return problems

    key = f"{did}#registry-key"
    if assertion != [key] or vms.get(key, {}).get("controller") != REGISTRY_DID:
        problems.append(f"{name}: assertionMethod must list only {key}, controlled by {REGISTRY_DID}")
    for ref in auth:
        if ref == key or vms.get(ref, {}).get("controller") != did:
            problems.append(f"{name}: authentication entry {ref} is not a subject key controlled by {did}")
    for vid, vm in vms.items():
        if vid != key and vid not in auth:
            problems.append(f"{name}: verification method {vid} is under neither relationship")
    catalog = CATALOG_TYPE.get(rtype, rtype) if served else rtype
    if doc.get("service") != service_endpoints(did, catalog, rid):
        problems.append(f"{name}: service endpoints differ from the deployment's encoding")
    return problems


def resolve(did: str) -> tuple:
    """Return (status, document, error); error is set when no HTTP status was received.

    document is the parsed body, of an error reply as well, and None when the
    body is not JSON (an HTML error page, for example).
    """
    req = urllib.request.Request(f"{BASE}/api/v1/did/{did}",
                                 headers={"User-Agent": "did-method-opena2a/check-examples"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            try:
                document = json.load(resp)
            except ValueError:
                # JSONDecodeError, and UnicodeDecodeError for a body that is not UTF-8.
                document = None
            return resp.status, document, None
    except urllib.error.HTTPError as err:
        # The error is also the response. Its body is read for the not-found
        # check (Section 8.4); then it is closed so its body is released.
        try:
            document = json.load(err)
        except (ValueError, OSError):
            document = None
        finally:
            err.close()
        return err.code, document, None
    except OSError as err:
        # URLError (DNS failure, refused connection), TimeoutError and other
        # socket errors: report the reason instead of a traceback.
        return None, None, f"request failed: {getattr(err, 'reason', err)}"


def not_found_body(rtype: str, rid: str) -> dict:
    """Spec Section 8.4: the body of the deployment's 404 reply to a DID it has no record of."""
    return {"error": f"resource not found: {rtype}/{rid}"}


def check_not_found(did: str) -> list:
    """Spec Section 8.4: `did` answers 404 with the body the section records."""
    status, body, error = resolve(did)
    if error:
        return [f"spec Section 8.4: {did}: {error}"]
    expected = not_found_body(*DID_RE.match(did).groups())
    want = json.dumps(expected, separators=(",", ":"))
    if status != 404:
        return [f"spec Section 8.4: {did} answered {status}, where the section records 404 with {want}"]
    if not isinstance(body, dict):
        return [f"spec Section 8.4: {did} answered 404 with a body that is not a JSON object, "
                f"where the section records {want}"]
    if body != expected:
        got = json.dumps(body, separators=(",", ":"))
        return [f"spec Section 8.4: {did} answered 404 with {got}, where the section records {want}"]
    return []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true", help="also resolve each DID against the reference deployment")
    args = ap.parse_args()
    registered = {row["Resource type"] for row in json.loads(RESOURCE_TYPES.read_text(encoding="utf-8"))["rows"]}
    problems = []

    want = {f"{t}.json" for t in ("registry",) + SERVED}
    have = {p.name for p in EXAMPLES.glob("*.json")}
    for missing in sorted(want - have):
        problems.append(f"examples/{missing}: missing (one example per served resource type)")
    for extra in sorted(have - want):
        problems.append(f"examples/{extra}: not a served resource type; move it to examples/conformance/")

    docs = []
    for path in sorted(EXAMPLES.glob("*.json")):
        docs.append((path, json.loads(path.read_text(encoding="utf-8")), True))
    for path in sorted(CONFORMANCE.glob("*.json")):
        docs.append((path, json.loads(path.read_text(encoding="utf-8")), False))
    for path, doc, served in docs:
        name = str(path.relative_to(ROOT))
        problems += check_doc(name, doc, registered, path.stem if served else None, served)

    if args.live:
        live_docs = []
        for path, doc, served in docs:
            name = str(path.relative_to(ROOT))
            status, live, error = resolve(doc["id"])
            if error:
                problems.append(f"{name}: {doc['id']}: {error}")
                continue
            if not served:
                if status != 404:
                    problems.append(f"{name}: {doc['id']} answered {status}; it is served, move it to examples/")
                continue
            if status != 200:
                problems.append(f"{name}: {doc['id']} answered {status}, expected 200")
                continue
            live, metadata, problem = resolution_result(live)
            if problem:
                problems.append(f"{name}: {doc['id']} answered 200 with {problem}")
            elif live.get("id") != doc["id"]:
                problems.append(f"{name}: resolved id {live.get('id')} differs from {doc['id']}")
            else:
                if metadata is not None:
                    found, deactivated = check_live_metadata(name, doc["id"], metadata)
                    problems += found
                    if deactivated:
                        continue
                if live.get("service") != doc.get("service"):
                    problems.append(f"{name}: service endpoints differ from the live document")
                problems += check_live_keys(name, live)
                problems += check_live_encoded(name, doc["id"], live)
                live_docs.append((name, live))
        problems += check_live_key_values(live_docs)
        problems += check_not_found(NOT_FOUND_DID)
        for did in UNREGISTERED_REGISTRIES:
            status, live, error = resolve(did)
            if error:
                problems.append(f"{SPEC}: {did}: {error}")
            elif status != 404:
                live = resolution_result(live)[0]
                document = f" with the document of {live['id']}" if live is not None and "id" in live else ""
                problems.append(f"{SPEC}: {did} answered {status}{document}, expected 404 (Section 4.2)")

    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        return 1
    served_n = sum(1 for _, _, s in docs if s)
    print(f"examples match: {served_n} served, {len(docs) - served_n} conformance"
          + (", resolved against the reference deployment" if args.live else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
