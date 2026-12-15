"""Offline HTTPS transport regression mixin; no real sockets or credentials."""
from __future__ import annotations

import io
import os
import ssl
from unittest.mock import patch

from validate_chatgpt_exec_github_claim import ContractError, canonical

TOKENS = ("fixture_source", "fixture_data", "fixture_admin")


def wire(body=b'{}', *, status=b"200 OK", headers=None):
    if headers is None:
        headers = [(b"Content-Type", b"application/json; charset=utf-8"),
                   (b"Content-Length", str(len(body)).encode("ascii"))]
    return (b"HTTP/1.1 " + status + b"\r\n" +
            b"".join(k + b": " + v + b"\r\n" for k, v in headers) +
            b"\r\n" + body)


class FixtureSocket:
    def __init__(self, raw):
        self.stream = io.BytesIO(raw)

    def makefile(self, mode):
        if mode != "rb":
            raise AssertionError("Unexpected response stream mode")
        return self.stream


class FixtureConnection:
    def __init__(self, owner, factory_args, factory_kwargs, responder):
        self.owner = owner
        self.responder = responder
        self.owner.assertEqual(factory_args, ("api.github.com",))
        self.owner.assertEqual(factory_kwargs["timeout"], 15)
        context = factory_kwargs["context"]
        self.owner.assertIsInstance(context, ssl.SSLContext)
        self.owner.assertTrue(context.check_hostname)
        self.owner.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.owner.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.owner.assertIsNone(context.keylog_filename)
        self.closed = False
        self.response = None
        self.request_args = None

    def set_debuglevel(self, level):
        self.owner.assertEqual(level, 0)

    def request(self, method, path, body=None, headers=None):
        self.owner.assertEqual(method, "GET")
        self.owner.assertIsNone(body)
        self.owner.assertEqual(headers["Accept-Encoding"], "identity")
        self.owner.assertEqual(headers["Connection"], "close")
        self.owner.assertNotIn("Host", headers)
        self.request_args = (method, path, body, dict(headers))

    def getresponse(self):
        raw = self.responder(self.request_args)
        if isinstance(raw, Exception):
            raise raw
        self.response = self.response_class(FixtureSocket(raw), method="GET")
        try:
            self.response.begin()
        except Exception:
            self.response.close()
            raise
        return self.response

    def close(self):
        self.closed = True


class ProductionTransportCases:
    def production_readers(self, fixture, ids=(101, 102), tokens=TOKENS):
        from chatgpt_exec_production_rest import create_production_readers
        return create_production_readers(fixture["pins"], ruleset_ids=ids,
                                         source_token=tokens[0], data_token=tokens[1],
                                         admin_token=tokens[2])

    def transport_connections(self, responder):
        connections = []
        def factory(*args, **kwargs):
            connection = FixtureConnection(self, args, kwargs, responder)
            connections.append(connection)
            return connection
        return connections, patch("chatgpt_exec_production_rest.http.client.HTTPSConnection",
                                  side_effect=factory)

    def test_transport_integrates_with_policy_and_approval_binding(self):
        from resolve_chatgpt_exec_production_policy import acquire_production_evidence
        f = self.policy_evidence_fixture()
        readers = self.production_readers(f)
        def responder(request):
            _, path, _, headers = request
            lane = ("source", "data", "admin")[TOKENS.index(
                headers["Authorization"].removeprefix("Bearer "))]
            self.assertIn(path, f[lane])
            return wire(canonical(f[lane][path]))
        connections, mocked = self.transport_connections(responder)
        with mocked, patch.dict(os.environ, {"HTTPS_PROXY": "http://example.invalid:9",
                                              "SSLKEYLOGFILE": str(self.root / "no-keys.log")}):
            pre = acquire_production_evidence(f["pins"], *readers)
            expected = self.production_proposal(pre["policy"], pre["dispatch"])["proposal_sha256"]
            f["source"][f["run_path"] + "/approvals"] = self.production_observation(
                pre["policy"], pre["dispatch"], expected)["reviews"]
            result = acquire_production_evidence(f["pins"], *readers,
                                                 expected_proposal_sha256=expected)
            receipt = self.production_approved(result["policy"], result["dispatch"], expected,
                                                result["before"], result["after"])
        self.assertEqual(receipt["result"], "approval_bound_offline")
        self.assertFalse(receipt["execution_authorized"])
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(len(connections), 56)
        self.assertTrue(all(c.closed and c.response.isclosed() for c in connections))
        self.assertFalse((self.root / "no-keys.log").exists())

    def test_transport_rejects_role_path_and_method_substitution_before_connection(self):
        f = self.policy_evidence_fixture()
        source, data, admin = self.production_readers(f)
        path = f["run_path"]
        data_root = f["data_root"]
        cases = [
            (source, "POST", path, None), (source, "GET", path, {}),
            (source, "GET", "https://api.github.com" + path, None),
            (source, "GET", "//example.invalid" + path, None),
            (source, "GET", path + "?page=2", None),
            (source, "GET", path + "/../approvals", None),
            (source, "GET", path + "%2fapprovals", None),
            (source, "GET", path + "\r\nHost: example.invalid", None),
            (source, "GET", data_root, None), (data, "GET", path, None),
            (data, "GET", data_root + "/rulesets/101", None),
            (admin, "GET", data_root + "/git/ref/heads/chatgpt-requests", None),
            (admin, "GET", data_root + "/rulesets/103", None),
            (admin, "GET", data_root + "/git/refs", None),
        ]
        connections, mocked = self.transport_connections(lambda _: wire())
        with mocked:
            for reader, method, target, body in cases:
                with self.subTest(target=target), self.assertRaises(ContractError):
                    reader(method, target, body)
        self.assertEqual(connections, [])

    def test_transport_rejects_invalid_pins_and_credentials(self):
        f = self.policy_evidence_fixture()
        for ids in ((101, 101), (True, 102), (0, 102), (101, 102, 103), [101, 102]):
            with self.subTest(ids=ids), self.assertRaises(ContractError):
                self.production_readers(f, ids=ids)
        for tokens in (("x", "x", "y"), ("", "b", "c"), ("a\r\nX: z", "b", "c"),
                       ("a b", "b", "c"), (True, "b", "c")):
            with self.subTest(tokens=tokens), self.assertRaises(ContractError):
                self.production_readers(f, tokens=tokens)

    def test_transport_framing_positive_and_negative_controls(self):
        f = self.policy_evidence_fixture()
        source, _, _ = self.production_readers(f)
        path = f["run_path"]
        ct = (b"Content-Type", b"application/json")
        length = (b"Content-Length", b"2")
        chunked = (b"Transfer-Encoding", b"chunked")
        good = (wire(), wire(b"2\r\n{}\r\n0\r\n\r\n", headers=[ct, chunked]))
        for raw in good:
            connections, mocked = self.transport_connections(lambda _: raw)
            with mocked:
                result = source("GET", path)
            self.assertEqual((result.status, result.body, result.complete), (200, b"{}", True))
            self.assertTrue(connections[0].closed and connections[0].response.isclosed())
        bad = [
            wire(status=b"302 Found", headers=[ct, length, (b"Location", b"https://example.invalid/")]),
            wire(status=b"206 Partial Content"),
            wire(status=b"401 Unauthorized"),
            wire(headers=[ct, length, length]), wire(headers=[ct, length, chunked]),
            wire(headers=[ct]), wire(headers=[length]), wire(headers=[ct, length, ct]),
            wire(headers=[ct, length, (b"Link", b'<https://example.invalid>; rel="next"')]),
            wire(headers=[ct, length, (b"Content-Range", b"bytes 0-1/3")]),
            wire(headers=[ct, length, (b"Content-Encoding", b"gzip")]),
            wire(headers=[ct, (b"Content-Length", b"65537")]),
            wire(b"{", headers=[ct, length]),
            wire(b'{"truncated":true}'), wire(b'{"incomplete_results":true}'),
            wire(b'{"id":1,"id":2}'), wire(b'{"x":1e309}'),
            wire(b"2\r\n{}XX0\r\n\r\n", headers=[ct, chunked]),
            wire(b"2\r\n{}\r\n0\r\n", headers=[ct, chunked]),
            wire(b"2;x=1\r\n{}\r\n0\r\n\r\n", headers=[ct, chunked]),
            wire(b"10001\r\n", headers=[ct, chunked]),
        ]
        for index, raw in enumerate(bad):
            connections, mocked = self.transport_connections(lambda _: raw)
            with self.subTest(index=index), mocked, self.assertRaises(ContractError):
                source("GET", path)
            self.assertEqual(len(connections), 1)
            self.assertTrue(connections[0].closed)

    def test_transport_requires_crlf_for_status_and_header_lines(self):
        f = self.policy_evidence_fixture()
        source, _, _ = self.production_readers(f)
        path = f["run_path"]
        valid = b"HTTP/1.1 100 Continue\r\n\r\n" + wire(b"{\n}")
        bad = (
            wire().replace(b"\r\n", b"\n"),
            wire().replace(b"200 OK\r\n", b"200 OK\n"),
            wire().replace(b"application/json; charset=utf-8\r\n",
                           b"application/json; charset=utf-8\n"),
            wire().replace(b"\r\n\r\n", b"\r\n\n"),
            wire().replace(b"200 OK\r\n", b"200 \rOK\r\n"),
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n",
            b"HTTP/1.1 100 Continue\r\nX-Test: ok\n\r\n" + wire(),
        )
        connections, mocked = self.transport_connections(lambda _: valid)
        with mocked:
            self.assertEqual(source("GET", path).body, b"{\n}")
        self.assertTrue(connections[0].closed and connections[0].response.isclosed())
        for raw in bad:
            connections, mocked = self.transport_connections(lambda _: raw)
            with self.subTest(raw=raw), mocked, self.assertRaises(ContractError):
                source("GET", path)
            self.assertTrue(connections[0].closed and connections[0].response.isclosed())

    def test_transport_timeout_and_sensitive_error_do_not_retry_or_echo(self):
        f = self.policy_evidence_fixture()
        source, _, _ = self.production_readers(f)
        for error in (TimeoutError("fixture_source sensitive diagnostic"),
                      ssl.SSLError("fixture_source sensitive diagnostic")):
            connections, mocked = self.transport_connections(lambda _: error)
            with mocked, self.assertRaises(ContractError) as caught:
                source("GET", f["run_path"])
            self.assertNotIn("fixture_source", str(caught.exception))
            self.assertNotIn("sensitive diagnostic", str(caught.exception))
            self.assertEqual(len(connections), 1)
            self.assertTrue(connections[0].closed)

    def test_transport_rejects_unpinned_ruleset_returned_by_api(self):
        from resolve_chatgpt_exec_production_policy import acquire_production_evidence
        f = self.policy_evidence_fixture()
        readers = self.production_readers(f)
        rules = f["data_root"] + "/rulesets?includes_parents=true&per_page=100"
        f["admin"][rules][0]["id"] = 103
        def responder(request):
            _, path, _, headers = request
            lane = ("source", "data", "admin")[TOKENS.index(
                headers["Authorization"].removeprefix("Bearer "))]
            return wire(canonical(f[lane][path]))
        connections, mocked = self.transport_connections(responder)
        with mocked, self.assertRaises(ContractError):
            acquire_production_evidence(f["pins"], *readers)
        self.assertFalse(any(c.request_args[1].endswith("/rulesets/103") for c in connections))

    def test_transport_frozen_endpoint_scope_and_framing_boundaries(self):
        f = self.policy_evidence_fixture()
        source, _, admin = self.production_readers(f)
        original = f["run_path"]
        # Mutating caller-owned configuration must not change any constructed reader.
        f["pins"]["dispatch"]["run_id"] = 99999
        f["pins"]["policy"]["data_repository"] = "example/other-fixture"
        connections, mocked = self.transport_connections(lambda _: wire())
        with mocked:
            self.assertTrue(source("GET", original).complete)
            with self.assertRaises(ContractError):
                source("GET", original.rsplit("/", 1)[0] + "/99999")
            with self.assertRaises(ContractError):
                admin("GET", "/repos/example/other-fixture/rulesets/101")
        self.assertEqual(len(connections), 1)
        ct = (b"Content-Type", b"application/json")
        length = (b"Content-Length", b"2")
        chunked = (b"Transfer-Encoding", b"chunked")
        maximum = b"{}" + b" " * (65536 - 2)
        good = (wire(maximum), wire(b"10000\r\n" + maximum + b"\r\n0\r\n\r\n",
                                    headers=[ct, chunked]))
        for raw in good:
            connections, mocked = self.transport_connections(lambda _: raw)
            with mocked:
                self.assertEqual(source("GET", original).body, maximum)
            self.assertTrue(connections[0].closed)
        bad = (
            wire(maximum + b" "),
            wire(headers=[ct, length, (b"Content-Encoding", b"identity"),
                          (b"Content-Encoding", b"identity")]),
            wire(headers=[ct, length, (b"X-Folded", b"ok\r\n next")]),
            wire(headers=[ct, length, (b"Trailer", b"X-Extra")]),
            wire(headers=[ct, length, (b"X-Large", b"a" * 32769)]),
            wire(b"1\r\n \r\n" * 4097 + b"0\r\n\r\n", headers=[ct, chunked]),
            wire(headers=[(b"Content-Type", b"application/json; charset=utf-16"), length]),
        )
        for index, raw in enumerate(bad):
            connections, mocked = self.transport_connections(lambda _: raw)
            with self.subTest(index=index), mocked, self.assertRaises(ContractError):
                source("GET", original)
            self.assertEqual(len(connections), 1)
            self.assertTrue(connections[0].closed)
