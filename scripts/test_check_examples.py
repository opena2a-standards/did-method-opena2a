#!/usr/bin/env python3
"""Tests for check_examples.py. python3 standard library only.

Run from the repository root: python3 -m unittest discover -s scripts
"""
from __future__ import annotations

import contextlib
import io
import json
import socket
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import check_examples


def run_live(side_effect) -> tuple:
    """Run `check_examples.py --live` with every request raising, or answered by, `side_effect`."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", ["check_examples.py", "--live"]), \
            mock.patch("urllib.request.urlopen", side_effect=side_effect), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = check_examples.main()
    return status, out.getvalue(), err.getvalue()


class Response(io.BytesIO):
    """A 200 response whose body is the given bytes."""

    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def answer(body: bytes):
    return lambda *args, **kwargs: Response(body)


class LiveNetworkErrors(unittest.TestCase):
    def assert_reported(self, error: BaseException, reason: str) -> None:
        status, out, err = run_live(error)
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("examples/agent.json: did:opena2a:", err)
        self.assertIn(f"request failed: {reason}", err)
        self.assertNotIn("answered", err)

    def test_refused_connection_is_reported_not_raised(self):
        self.assert_reported(urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")),
                             "[Errno 61] Connection refused")

    def test_dns_failure_is_reported_not_raised(self):
        self.assert_reported(urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided")),
                             "[Errno 8] nodename nor servname provided")

    def test_timeout_is_reported_not_raised(self):
        self.assert_reported(TimeoutError("timed out"), "timed out")

    def test_http_error_is_still_reported_as_a_status(self):
        error = urllib.error.HTTPError("https://api.oa2a.org/", 404, "Not Found", None, io.BytesIO(b""))
        status, _, err = run_live(error)
        self.assertEqual(status, 1)
        self.assertIn("answered 404, expected 200", err)
        self.assertNotIn("request failed", err)
        self.assertNotIn("examples/conformance/", err)


class LiveBodyNotJson(unittest.TestCase):
    def assert_reported(self, body: bytes) -> None:
        status, out, err = run_live(answer(body))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("examples/agent.json: did:opena2a:agent:", err)
        self.assertIn("answered 200 with a body that is not a JSON object", err)
        # A conformance DID that answers 200 is reported as served, whatever the body.
        self.assertIn("examples/conformance/agent.json: did:opena2a:agent:agent_conformance_test_001 "
                      "answered 200; it is served", err)

    def test_html_body_is_reported_not_raised(self):
        self.assert_reported(b"<html>")

    def test_body_that_is_not_utf8_is_reported_not_raised(self):
        self.assert_reported(b"\x80<html>")

    def test_json_array_body_is_reported_not_raised(self):
        self.assert_reported(b"[]")


REGISTRY = check_examples.REGISTRY_DID
ED25519 = "Ed25519VerificationKey2020"
SIGNING = "z6Mk-FAKE-registry-signing-key"


def deployment() -> dict:
    """DID -> the document a deployment with the layout spec Sections 5.1 and 5.3 record returns.

    Each served example keeps its id and service; its keys take the deployment's
    layout. Key values are fake; the conformance DIDs are left out, so they answer 404.
    """
    served = {}
    for path in sorted(check_examples.EXAMPLES.glob("*.json")):
        example = json.loads(path.read_text(encoding="utf-8"))
        did = example["id"]
        if did == REGISTRY:
            doc = {
                "@context": check_examples.CONTEXT + ["https://w3id.org/security/jwk/v1"],
                "id": did,
                "verificationMethod": [
                    {"id": f"{did}#signing-key", "type": ED25519, "controller": did, "publicKeyMultibase": SIGNING},
                    {"id": f"{did}#key-v1", "type": ED25519, "controller": did, "publicKeyMultibase": SIGNING},
                    {"id": f"{did}#pqc-v1", "type": "JsonWebKey", "controller": did,
                     "publicKeyJwk": {"kty": "AKP", "alg": "ML-DSA-65", "pub": "FAKE-ML-DSA-65"}},
                ],
                "authentication": [f"{did}#signing-key"],
                "assertionMethod": [f"{did}#signing-key", f"{did}#key-v1", f"{did}#pqc-v1"],
            }
        else:
            key = f"{did}#registry-key"
            doc = {
                "@context": check_examples.CONTEXT,
                "id": did,
                "verificationMethod": [
                    {"id": key, "type": ED25519, "controller": REGISTRY, "publicKeyMultibase": SIGNING},
                ],
                "authentication": [key],
                "assertionMethod": [key],
            }
        doc["service"] = example["service"]
        served[did] = doc
    return served


def not_found(did: str) -> bytes:
    """The body of the deployment's 404 reply to `did`, as spec Section 8.4 records it."""
    _, _, rtype, rid = did.split(":", 3)
    return json.dumps({"error": f"resource not found: {rtype}/{rid}"}).encode("utf-8")


def serve(documents: dict, bodies: dict | None = None):
    """Answer each resolution request with its DID's document, or 404 for a DID not in `documents`.

    A 404 reply carries the body `bodies` gives for its DID, or the one spec Section 8.4 records.
    """
    def respond(request, *args, **kwargs):
        # The requested DID is percent-decoded before the lookup, as spec Section 3.1.2
        # requires of a resolver, so its encoded and unescaped forms answer with one document.
        did = unquote(request.full_url.split("/api/v1/did/", 1)[1])
        if did not in documents:
            body = (bodies or {}).get(did, not_found(did))
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, io.BytesIO(body))
        return Response(json.dumps(documents[did]).encode("utf-8"))
    return respond


class LiveEncodedForm(unittest.TestCase):
    """A served DID whose resource-id holds "/" or "@" is also resolved percent-encoded (spec Section 3.1.1)."""

    MCP = "did:opena2a:mcp_server:@modelcontextprotocol/server-filesystem"
    LLM = "did:opena2a:llm:nvidia/Gemma-4-31B-IT-NVFP4"
    MCP_ENCODED = "did:opena2a:mcp_server:%40modelcontextprotocol%2Fserver-filesystem"
    LLM_ENCODED = "did:opena2a:llm:nvidia%2FGemma-4-31B-IT-NVFP4"

    def answer_encoded(self, respond_encoded):
        """Answer an encoded request with `respond_encoded`, every other one as the deployment does."""
        respond = serve(deployment())

        def side_effect(request, *args, **kwargs):
            if "%" in request.full_url:
                return respond_encoded(request)
            return respond(request, *args, **kwargs)
        return side_effect

    def test_each_did_with_slash_or_at_is_requested_encoded_once(self):
        requested = []
        respond = serve(deployment())

        def record(request, *args, **kwargs):
            requested.append(request.full_url.split("/api/v1/did/", 1)[1])
            return respond(request, *args, **kwargs)

        status, out, err = run_live(record)
        self.assertEqual(err, "")
        self.assertEqual(status, 0)
        self.assertEqual(out, "examples match: 6 served, 2 conformance, resolved against the reference deployment\n")
        self.assertEqual([did for did in requested if "%" in did], [self.LLM_ENCODED, self.MCP_ENCODED])
        # Each served DID is requested once unescaped, so one with nothing to encode is
        # not requested again; a DID another check resolves again is not counted here.
        served = sorted(deployment())
        self.assertEqual(sorted(did for did in requested if did in served), served)

    def test_an_encoded_form_answered_404_is_reported(self):
        # A resolver that does not decode, as spec Section 4.2 recorded for the
        # reference deployment on 2026-10-11.
        def answer_404(request):
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, io.BytesIO(b""))

        status, out, err = run_live(self.answer_encoded(answer_404))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), [
            f"examples/llm.json: {self.LLM_ENCODED} answered 404, expected 200 and the document "
            f"{self.LLM} resolved to (spec Sections 3.1.2 and 4.2)",
            f"examples/mcp_server.json: {self.MCP_ENCODED} answered 404, expected 200 and the document "
            f"{self.MCP} resolved to (spec Sections 3.1.2 and 4.2)",
        ])

    def test_an_encoded_form_resolved_to_another_document_is_reported(self):
        # A resolver that decodes for the lookup and returns the requested DID as the id.
        documents = deployment()
        documents[self.LLM_ENCODED] = documents[self.LLM]
        documents[self.MCP_ENCODED] = dict(documents[self.MCP], id=self.MCP_ENCODED)

        def look_up_as_requested(request):
            return Response(json.dumps(documents[request.full_url.split("/api/v1/did/", 1)[1]]).encode("utf-8"))

        status, out, err = run_live(self.answer_encoded(look_up_as_requested))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), [
            f"examples/mcp_server.json: {self.MCP_ENCODED} resolved to a document that differs from the "
            f"one {self.MCP} resolved to in id (spec Section 3.1.2)",
        ])

    def test_an_encoded_form_answered_with_a_body_that_is_not_json_is_reported(self):
        status, out, err = run_live(self.answer_encoded(lambda request: Response(b"<html>")))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), [
            f"examples/llm.json: {self.LLM_ENCODED} answered 200 with a body that is not a JSON object",
            f"examples/mcp_server.json: {self.MCP_ENCODED} answered 200 with a body that is not a JSON object",
        ])

    def test_a_network_error_on_an_encoded_form_is_reported_not_raised(self):
        def refuse(request):
            raise urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))

        status, out, err = run_live(self.answer_encoded(refuse))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), [
            f"examples/llm.json: {self.LLM_ENCODED}: request failed: [Errno 61] Connection refused",
            f"examples/mcp_server.json: {self.MCP_ENCODED}: request failed: [Errno 61] Connection refused",
        ])


class LiveKeys(unittest.TestCase):
    MCP = "did:opena2a:mcp_server:@modelcontextprotocol/server-filesystem"

    def run_against(self, documents: dict) -> tuple:
        return run_live(serve(documents))

    def assert_only_problem(self, documents: dict, *expected: str) -> None:
        status, out, err = self.run_against(documents)
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), list(expected))

    def test_the_recorded_deployment_layout_passes(self):
        status, out, err = self.run_against(deployment())
        self.assertEqual(err, "")
        self.assertEqual(status, 0)
        self.assertEqual(out, "examples match: 6 served, 2 conformance, resolved against the reference deployment\n")

    def test_a_registry_document_with_one_key_is_reported(self):
        documents = deployment()
        registry = documents[REGISTRY]
        registry["@context"] = check_examples.CONTEXT
        registry["verificationMethod"] = registry["verificationMethod"][:1]
        registry["assertionMethod"] = [f"{REGISTRY}#signing-key"]
        status, _, err = self.run_against(documents)
        self.assertEqual(status, 1)
        self.assertIn("examples/registry.json: live verificationMethod "
                      f"[#signing-key {ED25519} {REGISTRY}] differs from the layout spec Section 5.3 records "
                      f"for the deployment, [#signing-key {ED25519} {REGISTRY}, #key-v1 {ED25519} {REGISTRY}, "
                      f"#pqc-v1 JsonWebKey {REGISTRY} AKP ML-DSA-65]", err)
        self.assertIn("examples/registry.json: live assertionMethod [#signing-key] differs from the layout "
                      "spec Section 5.3 records for the deployment, [#signing-key, #key-v1, #pqc-v1]", err)
        self.assertIn("examples/registry.json: live @context", err)
        self.assertEqual(len(err.splitlines()), 3)

    def test_a_registry_key_under_authentication_twice_is_reported(self):
        documents = deployment()
        documents[REGISTRY]["authentication"] = list(documents[REGISTRY]["assertionMethod"])
        self.assert_only_problem(
            documents,
            "examples/registry.json: live authentication [#signing-key, #key-v1, #pqc-v1] differs from the "
            "layout spec Section 5.3 records for the deployment, [#signing-key]")

    def test_a_pqc_key_with_another_algorithm_is_reported(self):
        documents = deployment()
        documents[REGISTRY]["verificationMethod"][2]["publicKeyJwk"]["alg"] = "ML-DSA-44"
        status, _, err = self.run_against(documents)
        self.assertEqual(status, 1)
        self.assertIn(f"examples/registry.json: live verificationMethod [#signing-key {ED25519} {REGISTRY}, "
                      f"#key-v1 {ED25519} {REGISTRY}, #pqc-v1 JsonWebKey {REGISTRY} AKP ML-DSA-44] differs", err)

    def test_a_resource_document_in_the_target_shape_is_reported(self):
        # A resolver that publishes a subject key (the Section 5 shape) makes the
        # Section 5.1 note stale.
        documents = deployment()
        doc = documents[self.MCP]
        doc["verificationMethod"].insert(0, {"id": f"{self.MCP}#key-1", "type": ED25519, "controller": self.MCP,
                                             "publicKeyMultibase": "z6Mk-FAKE-subject-key"})
        doc["authentication"] = [f"{self.MCP}#key-1"]
        self.assert_only_problem(
            documents,
            f"examples/mcp_server.json: live verificationMethod [#key-1 {ED25519} {self.MCP}, #registry-key "
            f"{ED25519} {REGISTRY}] differs from the layout spec Section 5.1 records for the deployment, "
            f"[#registry-key {ED25519} {REGISTRY}]",
            "examples/mcp_server.json: live authentication [#key-1] differs from the layout spec "
            "Section 5.1 records for the deployment, [#registry-key]")

    def test_a_resource_registry_key_that_is_not_the_signing_key_is_reported(self):
        documents = deployment()
        documents[self.MCP]["verificationMethod"][0]["publicKeyMultibase"] = "z6Mk-FAKE-other-key"
        self.assert_only_problem(
            documents,
            f"examples/mcp_server.json: {self.MCP}#registry-key does not carry the key "
            f"{REGISTRY}#signing-key carries (spec Section 5.1)")

    def test_a_key_v1_that_is_not_the_signing_key_is_reported(self):
        documents = deployment()
        documents[REGISTRY]["verificationMethod"][1]["publicKeyMultibase"] = "z6Mk-FAKE-other-key"
        self.assert_only_problem(
            documents,
            f"examples/registry.json: {REGISTRY}#key-v1 does not carry the key "
            f"{REGISTRY}#signing-key carries (spec Section 5.3)")

    def test_a_verification_method_that_is_not_a_list_is_reported_not_raised(self):
        documents = deployment()
        documents[self.MCP]["verificationMethod"] = documents[self.MCP]["verificationMethod"][0]
        status, _, err = self.run_against(documents)
        self.assertEqual(status, 1)
        self.assertIn("examples/mcp_server.json: live verificationMethod {'id': ", err)
        self.assertEqual(len(err.splitlines()), 1)

    def test_service_and_keys_are_both_reported(self):
        documents = deployment()
        documents[self.MCP]["service"] = documents[self.MCP]["service"][:1]
        documents[self.MCP]["assertionMethod"] = []
        self.assert_only_problem(
            documents,
            "examples/mcp_server.json: service endpoints differ from the live document",
            "examples/mcp_server.json: live assertionMethod [] differs from the layout spec Section 5.1 "
            "records for the deployment, [#registry-key]")


class LiveNotFoundBody(unittest.TestCase):
    DID = check_examples.NOT_FOUND_DID
    RECORDED = '{"error":"resource not found: agent/agent_conformance_test_001"}'

    def assert_only_problem(self, bodies: dict, expected: str) -> None:
        status, out, err = run_live(serve(deployment(), bodies))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), [expected])

    def test_another_body_is_reported(self):
        # The body the deployment returned on 2026-10-12, which did not name the resource.
        self.assert_only_problem(
            {self.DID: b'{"error":"package not found: registry package not found"}'},
            f'spec Section 8.4: {self.DID} answered 404 with '
            f'{{"error":"package not found: registry package not found"}}, where the section records {self.RECORDED}')

    def test_a_body_that_is_not_json_is_reported(self):
        self.assert_only_problem(
            {self.DID: b"<html>"},
            f"spec Section 8.4: {self.DID} answered 404 with a body that is not a JSON object, "
            f"where the section records {self.RECORDED}")

    def test_a_served_did_is_reported(self):
        documents = deployment()
        documents[self.DID] = {"id": self.DID}
        status, _, err = run_live(serve(documents))
        self.assertEqual(status, 1)
        self.assertIn(f"spec Section 8.4: {self.DID} answered 200, where the section records 404 with "
                      f"{self.RECORDED}", err)


class NotFoundBodyDocumentation(unittest.TestCase):
    """Spec Section 8.4 records the reply `--live` compares, for the DID it compares."""

    def test_section_8_4_records_the_body_the_live_check_compares(self):
        spec = (check_examples.ROOT / "did-method-opena2a.md").read_text(encoding="utf-8")
        section = spec.split("\n### 8.4 ", 1)[1].split("\n### ", 1)[0]
        did = check_examples.NOT_FOUND_DID
        for rtype, rid in (("<type>", "<id>"), did.split(":", 3)[2:]):
            body = json.dumps(check_examples.not_found_body(rtype, rid), separators=(",", ":"))
            self.assertIn(f"`{body}`", section)
        self.assertIn(f"`curl -s https://api.oa2a.org/api/v1/did/{did}`", section)


# The registry DIDs the spec Section 4.2 implementation status note records the
# deployment answering with 404; none of them is its self-identifier.
NOTED_REGISTRIES = (
    "did:opena2a:registry:evil.test",
    "did:opena2a:registry:example.com",
    "did:opena2a:registry:api.oa2a.org",
    "did:opena2a:registry:OPENA2A.ORG",
    "did:opena2a:registry:OpenA2A.org",
    "did:opena2a:registry:opena2a.org.",
)


def requested_did(request) -> str:
    return request.full_url.split("/api/v1/did/", 1)[1]


class LiveUnregisteredRegistries(unittest.TestCase):
    def test_each_noted_registry_did_is_resolved(self):
        requested = []
        respond = serve(deployment())

        def record(request, *args, **kwargs):
            requested.append(requested_did(request))
            return respond(request, *args, **kwargs)

        status, _, err = run_live(record)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual([did for did in requested if did in NOTED_REGISTRIES], list(NOTED_REGISTRIES))

    def test_one_answered_with_the_registry_document_is_reported(self):
        # The substitution the deployment served for registry:evil.test on 2026-10-11.
        for did in NOTED_REGISTRIES:
            with self.subTest(did=did):
                documents = deployment()
                documents[did] = documents[REGISTRY]
                status, out, err = run_live(serve(documents))
                self.assertEqual(status, 1)
                self.assertEqual(out, "")
                self.assertEqual(err.splitlines(), [
                    f"did-method-opena2a.md: {did} answered 200 with the document of {REGISTRY}, "
                    "expected 404 (Section 4.2)"])

    def test_one_answered_200_with_a_body_that_is_not_a_document_is_reported(self):
        respond = serve(deployment())

        def answer_evil_test(request, *args, **kwargs):
            if requested_did(request) == NOTED_REGISTRIES[0]:
                return Response(b"<html>")
            return respond(request, *args, **kwargs)

        status, _, err = run_live(answer_evil_test)
        self.assertEqual(status, 1)
        self.assertEqual(err.splitlines(), [
            f"did-method-opena2a.md: {NOTED_REGISTRIES[0]} answered 200, expected 404 (Section 4.2)"])

    def test_one_answered_with_another_error_status_is_reported(self):
        respond = serve(deployment())

        def fail_example_com(request, *args, **kwargs):
            if requested_did(request) == NOTED_REGISTRIES[1]:
                raise urllib.error.HTTPError(request.full_url, 500, "Internal Server Error", None, io.BytesIO(b""))
            return respond(request, *args, **kwargs)

        status, _, err = run_live(fail_example_com)
        self.assertEqual(status, 1)
        self.assertEqual(err.splitlines(), [
            f"did-method-opena2a.md: {NOTED_REGISTRIES[1]} answered 500, expected 404 (Section 4.2)"])

    def test_a_network_error_is_reported_not_raised(self):
        respond = serve(deployment())

        def time_out_registries(request, *args, **kwargs):
            if requested_did(request) in NOTED_REGISTRIES:
                raise TimeoutError("timed out")
            return respond(request, *args, **kwargs)

        status, _, err = run_live(time_out_registries)
        self.assertEqual(status, 1)
        self.assertEqual(err.splitlines(), [f"did-method-opena2a.md: {did}: request failed: timed out"
                                            for did in NOTED_REGISTRIES])


def wrapped(document, **metadata) -> dict:
    """The DID resolution result of spec Section 4.2 for `document`, naming the registry as its issuer.

    `metadata` adds to `didDocumentMetadata`, or replaces `issuingRegistry`; None leaves a member out.
    """
    members = dict({"issuingRegistry": REGISTRY}, **metadata)
    return {"didDocument": document,
            "didResolutionMetadata": {"contentType": "application/did+ld+json"},
            "didDocumentMetadata": {k: v for k, v in members.items() if v is not None}}


class LiveResolutionResult(unittest.TestCase):
    """A 200 reply is a bare DID Document or a DID resolution result (spec Section 4.2); both are read."""

    AGENT = json.loads((check_examples.EXAMPLES / "agent.json").read_text(encoding="utf-8"))["id"]
    SKILL = json.loads((check_examples.EXAMPLES / "skill.json").read_text(encoding="utf-8"))["id"]
    MCP = "did:opena2a:mcp_server:@modelcontextprotocol/server-filesystem"
    LLM = "did:opena2a:llm:nvidia/Gemma-4-31B-IT-NVFP4"
    PASSED = "examples match: 6 served, 2 conformance, resolved against the reference deployment\n"

    def assert_passes(self, side_effect) -> None:
        status, out, err = run_live(side_effect)
        self.assertEqual(err, "")
        self.assertEqual(status, 0)
        self.assertEqual(out, self.PASSED)

    def assert_only_problems(self, documents: dict, *expected: str) -> None:
        status, out, err = run_live(serve(documents))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), list(expected))

    def test_every_served_did_answered_with_a_resolution_result_passes(self):
        self.assert_passes(serve({did: wrapped(doc) for did, doc in deployment().items()}))

    def test_two_resolution_results_and_four_bare_documents_pass(self):
        # One of the two has a percent-encoded form, and the registry document,
        # whose #signing-key the key comparison reads, is the other.
        documents = deployment()
        for did in (REGISTRY, self.MCP):
            documents[did] = wrapped(documents[did])
        self.assertEqual(sum(1 for reply in documents.values() if "didDocument" in reply), 2)
        self.assertEqual(len(documents), 6)
        self.assert_passes(serve(documents))

    def test_a_resolution_result_with_no_document_metadata_is_asked_for_its_issuing_registry(self):
        documents = deployment()
        documents[self.AGENT] = {"didDocument": documents[self.AGENT]}
        self.assert_only_problems(
            documents,
            f"examples/agent.json: didDocumentMetadata.issuingRegistry is absent, expected {REGISTRY} "
            "(spec Section 3.5)")

    def test_an_issuing_registry_that_is_absent_or_another_registry_is_reported_once_each(self):
        # The mcp_server reply answers the percent-encoded request as well; it is reported once.
        documents = deployment()
        documents[self.AGENT] = wrapped(documents[self.AGENT], issuingRegistry=None)
        documents[self.MCP] = wrapped(documents[self.MCP], issuingRegistry="did:opena2a:registry:evil.test")
        self.assert_only_problems(
            documents,
            f"examples/agent.json: didDocumentMetadata.issuingRegistry is absent, expected {REGISTRY} "
            "(spec Section 3.5)",
            'examples/mcp_server.json: didDocumentMetadata.issuingRegistry is "did:opena2a:registry:evil.test", '
            f"expected {REGISTRY} (spec Section 3.5)")

    def test_an_issuing_registry_that_is_not_a_string_is_reported_not_raised(self):
        documents = deployment()
        documents[self.SKILL] = wrapped(documents[self.SKILL], issuingRegistry=[REGISTRY])
        self.assert_only_problems(
            documents,
            f'examples/skill.json: didDocumentMetadata.issuingRegistry is ["{REGISTRY}"], expected {REGISTRY} '
            "(spec Section 3.5)")

    def test_a_deactivated_document_is_reported_once_and_its_service_and_keys_are_not_compared(self):
        # Spec Section 4.4: a deactivated document advertises no services. This one
        # has no keys under either relationship as well.
        documents = deployment()
        document = documents[self.AGENT]
        del document["service"]
        document["authentication"] = document["assertionMethod"] = []
        documents[self.AGENT] = wrapped(document, deactivated=True)
        status, out, err = run_live(serve(documents))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertNotIn("service endpoints differ", err)
        self.assertEqual(err.splitlines(), [
            f"examples/agent.json: {self.AGENT} resolved as deactivated (didDocumentMetadata.deactivated is true), "
            "where an example names a DID that resolves as active (spec Section 4.4)"])

    def test_a_deactivated_document_with_a_percent_encoded_form_is_reported_once(self):
        documents = deployment()
        document = documents[self.LLM]
        del document["service"]
        documents[self.LLM] = wrapped(document, deactivated=True)
        self.assert_only_problems(
            documents,
            f"examples/llm.json: {self.LLM} resolved as deactivated (didDocumentMetadata.deactivated is true), "
            "where an example names a DID that resolves as active (spec Section 4.4)")

    def test_a_deactivated_document_from_another_registry_is_reported_for_both(self):
        documents = deployment()
        documents[self.AGENT] = wrapped(documents[self.AGENT], issuingRegistry=None, deactivated=True)
        self.assert_only_problems(
            documents,
            f"examples/agent.json: didDocumentMetadata.issuingRegistry is absent, expected {REGISTRY} "
            "(spec Section 3.5)",
            f"examples/agent.json: {self.AGENT} resolved as deactivated (didDocumentMetadata.deactivated is true), "
            "where an example names a DID that resolves as active (spec Section 4.4)")

    def test_a_resolution_result_that_reports_deactivated_false_is_compared_as_an_active_one(self):
        documents = deployment()
        document = documents[self.AGENT]
        document["service"] = document["service"][:1]
        documents[self.AGENT] = wrapped(document, deactivated=False)
        self.assert_only_problems(documents, "examples/agent.json: service endpoints differ from the live document")

    def test_the_comparisons_of_a_bare_document_run_on_the_document_of_a_resolution_result(self):
        documents = deployment()
        document = documents[self.MCP]
        document["service"] = document["service"][:1]
        document["assertionMethod"] = []
        document["verificationMethod"][0]["publicKeyMultibase"] = "z6Mk-FAKE-other-key"
        self.assert_only_problems(
            {did: wrapped(doc) for did, doc in documents.items()},
            "examples/mcp_server.json: service endpoints differ from the live document",
            "examples/mcp_server.json: live assertionMethod [] differs from the layout spec Section 5.1 "
            "records for the deployment, [#registry-key]",
            f"examples/mcp_server.json: {self.MCP}#registry-key does not carry the key "
            f"{REGISTRY}#signing-key carries (spec Section 5.1)")

    def test_a_resolution_result_for_another_did_is_reported_by_the_id_of_its_document(self):
        documents = deployment()
        documents[self.AGENT] = wrapped(documents[self.SKILL])
        self.assert_only_problems(
            documents, f"examples/agent.json: resolved id {self.SKILL} differs from {self.AGENT}")

    def answer_encoded(self, documents: dict, encoded_reply):
        """Answer a percent-encoded request with `encoded_reply` of its DID's document, every other from `documents`."""
        respond = serve(documents)
        bare = deployment()

        def side_effect(request, *args, **kwargs):
            if "%" in request.full_url:
                did = unquote(request.full_url.split("/api/v1/did/", 1)[1])
                return Response(json.dumps(encoded_reply(did, bare[did])).encode("utf-8"))
            return respond(request, *args, **kwargs)
        return side_effect

    def test_an_encoded_form_answered_with_a_resolution_result_that_adds_canonical_id_passes(self):
        # Spec Section 4.2: for a percent-encoded request the registry MAY report the
        # canonical id in didDocumentMetadata.canonicalId, so the two replies differ there.
        def with_canonical_id(did, document):
            return wrapped(document, canonicalId=did)

        for name, documents in (("resolution results", {did: wrapped(doc) for did, doc in deployment().items()}),
                                ("bare documents", deployment())):
            with self.subTest(unescaped=name):
                requested = []
                respond = self.answer_encoded(documents, with_canonical_id)

                def record(request, *args, **kwargs):
                    requested.append(request.full_url)
                    return respond(request, *args, **kwargs)

                self.assert_passes(record)
                self.assertEqual(sum(1 for url in requested if "%" in url), 2)

    def test_an_encoded_form_whose_resolution_result_holds_another_document_is_reported(self):
        def with_requested_id(did, document):
            return wrapped(dict(document, id=check_examples.percent_encoded(did)), canonicalId=did)

        status, out, err = run_live(self.answer_encoded(
            {did: wrapped(doc) for did, doc in deployment().items()}, with_requested_id))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), [
            f"examples/{stem}.json: {check_examples.percent_encoded(did)} resolved to a document that differs "
            f"from the one {did} resolved to in id (spec Section 3.1.2)"
            for stem, did in (("llm", self.LLM), ("mcp_server", self.MCP))])

    def test_an_encoded_form_whose_did_document_is_not_an_object_is_reported_not_raised(self):
        status, out, err = run_live(self.answer_encoded(deployment(), lambda did, document: wrapped("<html>")))
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.splitlines(), [
            f"examples/{stem}.json: {check_examples.percent_encoded(did)} answered 200 with a resolution result "
            "whose didDocument is not a JSON object"
            for stem, did in (("llm", self.LLM), ("mcp_server", self.MCP))])

    def test_a_did_document_that_is_not_an_object_is_reported_not_raised(self):
        for value in (None, "<html>", [], 7, True):
            with self.subTest(didDocument=value):
                documents = deployment()
                documents[self.AGENT] = wrapped(value)
                self.assert_only_problems(
                    documents,
                    f"examples/agent.json: {self.AGENT} answered 200 with a resolution result whose didDocument "
                    "is not a JSON object")

    def test_document_metadata_that_is_not_an_object_is_reported_not_raised(self):
        for value in (None, "active", [], 7, True):
            with self.subTest(didDocumentMetadata=value):
                documents = deployment()
                documents[self.AGENT] = dict(wrapped(documents[self.AGENT]), didDocumentMetadata=value)
                self.assert_only_problems(
                    documents,
                    f"examples/agent.json: {self.AGENT} answered 200 with a resolution result whose "
                    "didDocumentMetadata is not a JSON object")

    def test_an_unregistered_registry_answered_with_a_resolution_result_names_the_id_of_its_document(self):
        documents = deployment()
        documents[NOTED_REGISTRIES[0]] = wrapped(documents[REGISTRY])
        self.assert_only_problems(
            documents,
            f"did-method-opena2a.md: {NOTED_REGISTRIES[0]} answered 200 with the document of {REGISTRY}, "
            "expected 404 (Section 4.2)")

    def test_an_unregistered_registry_answered_with_a_did_document_that_is_not_an_object_is_reported(self):
        documents = deployment()
        documents[NOTED_REGISTRIES[0]] = wrapped(None)
        self.assert_only_problems(
            documents,
            f"did-method-opena2a.md: {NOTED_REGISTRIES[0]} answered 200, expected 404 (Section 4.2)")


class ResolutionResultFunction(unittest.TestCase):
    """resolution_result() gives the document, its metadata (None for a bare document) and a problem."""

    def test_a_bare_document_has_no_metadata(self):
        document = {"id": REGISTRY, "didDocumentMetadata": {"issuingRegistry": REGISTRY}}
        self.assertEqual(check_examples.resolution_result(document), (document, None, None))

    def test_a_resolution_result_gives_its_document_and_document_metadata(self):
        document, metadata = {"id": REGISTRY}, {"issuingRegistry": REGISTRY}
        self.assertEqual(check_examples.resolution_result({"didDocument": document, "didDocumentMetadata": metadata}),
                         (document, metadata, None))

    def test_a_resolution_result_without_document_metadata_gives_empty_metadata(self):
        self.assertEqual(check_examples.resolution_result({"didDocument": {"id": REGISTRY}}),
                         ({"id": REGISTRY}, {}, None))

    def test_a_body_that_is_not_an_object_is_a_problem(self):
        for body in (None, [], "text", 7):
            with self.subTest(body=body):
                self.assertEqual(check_examples.resolution_result(body),
                                 (None, None, "a body that is not a JSON object"))


if __name__ == "__main__":
    unittest.main()
