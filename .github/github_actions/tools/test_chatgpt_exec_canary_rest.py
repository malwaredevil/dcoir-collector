#!/usr/bin/env python3
"""Offline tests of the isolated canary REST transport and claim-object builder."""
from __future__ import annotations

import base64
import copy
import json
from unittest.mock import patch
import unittest

import test_chatgpt_exec_canary_preparation as prep
import test_chatgpt_exec_github_claim as fixtures

SOURCE = "/repos/" + fixtures.SOURCE
DATA = "/repos/" + prep.DATA
RUN = SOURCE + "/actions/runs/" + str(fixtures.RUN)
TOKEN = "synthetic-token-never-real"


class FakeResponse:
    def __init__(self, status=200, raw=b'{"ok":true}', headers=None):
        self.status = status
        self.raw = raw
        self.headers = headers if headers is not None else [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Content-Length", str(len(raw))),
        ]

    def close(self):
        pass

    def getheaders(self):
        return self.headers

    def read(self, n):
        return self.raw[:n]


class RestTests(unittest.TestCase):
    def call(self, role, method, path, body=None, response=None, fail=None):
        from chatgpt_exec_canary_rest import CanaryRest
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value = response or FakeResponse()
            if fail:
                connection.getresponse.side_effect = fail
            result = CanaryRest(role, TOKEN)(method, path, body)
            self.assertEqual(factory.call_count, 1)
            self.assertEqual(factory.call_args.args, ("api.github.com",))
            self.assertTrue(factory.call_args.kwargs["context"].check_hostname)
            self.assertEqual(connection.request.call_count, 1)
            self.assertEqual(connection.request.call_args.args[:2], (method, path))
            self.assertEqual(connection.request.call_args.kwargs["headers"]["Authorization"],
                             "Bearer " + TOKEN)
            connection.close.assert_called_once()
            return result

    def reject(self, role, method, path, body=None, response=None, fail=None, calls=0):
        from chatgpt_exec_canary_rest import CanaryRest, ContractError
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value = response or FakeResponse()
            if fail:
                connection.getresponse.side_effect = fail
            with self.assertRaises(ContractError) as error:
                CanaryRest(role, TOKEN)(method, path, body)
            self.assertEqual(connection.request.call_count, calls)
            self.assertNotIn(TOKEN, str(error.exception))
            self.assertNotIn(TOKEN, repr(error.exception))
            self.assertIsNone(error.exception.__cause__)

    def test_exact_repository_bound_reads(self):
        for suffix in ("/branches/chatgpt-reports",
                       "/rulesets?includes_parents=true&per_page=100", "/rulesets/123"):
            for role in ("claim", "data_read"):
                self.assertEqual(self.call(role, "GET", DATA + suffix), (200, {"ok": True}))
            self.reject("source", "GET", DATA + suffix)
        for suffix in ("/branches/main", "/rulesets", "/rulesets/0",
                       "/rulesets?per_page=100", "/rulesets/123?x=1"):
            self.reject("data_read", "GET", DATA + suffix)
        self.assertEqual(self.call("source", "GET", RUN), (200, {"ok": True}))
        contents = SOURCE + "/contents/.github/workflows/manual-chatgpt-exec-claim-canary.yml?ref="
        self.assertEqual(self.call("source", "GET", contents + "a"*40), (200, {"ok": True}))
        for path in (contents + "main", contents + "a"*40 + "&x=1",
                     contents.replace("manual-chatgpt-exec-claim-canary", "other") + "a"*40):
            self.reject("source", "GET", path)
        self.reject("data_read", "GET", contents + "a"*40)
        self.assertEqual(self.call("source", "GET", RUN + "/approvals",
                                   response=FakeResponse(raw=b"[]")), (200, []))
        self.assertEqual(self.call("data_read", "GET", DATA + "/git/trees/" + "a"*40
                                   + "?recursive=1"), (200, {"ok": True}))
        self.assertEqual(self.call("claim", "GET", DATA + "/git/ref/tags/chatgpt-exec-claims/"
                                   + "a"*64, response=FakeResponse(404)), (404, {}))

    def test_route_and_method_boundaries(self):
        for role, method, path, body in [
            ("source", "GET", DATA, None),
            ("source", "GET", RUN + "?x=1", None),
            ("source", "GET", RUN + "/../../secrets", None),
            ("source", "GET", "https://api.github.com" + RUN, None),
            ("source", "POST", RUN + "/approvals", {}),
            ("data_read", "POST", DATA + "/git/blobs", {}),
            ("claim", "GET", SOURCE, None),
            ("claim", "PATCH", DATA + "/git/refs/heads/main", {}),
            ("claim", "DELETE", DATA + "/git/refs/tags/chatgpt-exec-claims/" + "a"*64, None),
            ("claim", "GET", DATA + "/git/ref/heads/main", None),
            ("claim", "GET", DATA + "/git/ref/heads/chatgpt-requests", {}),
            ("claim", "POST", DATA + "/git/refs", {"ref": "refs/heads/main", "sha": "a"*40}),
            ("claim", "POST", DATA + "/git/trees",
             {"tree": [{"path":"unrelated", "mode":"100644","type":"blob","sha":"a"*40}]}),
            ("claim", "POST", DATA + "/git/commits",
             {"message":"ChatGPT Exec claim","tree":"a"*40,"parents":["b"*40]}),
        ]:
            with self.subTest(role=role, method=method, path=path):
                self.reject(role, method, path, body)

    def test_claim_post_is_once_and_uncertainty_is_redacted(self):
        body = {"ref": "refs/tags/chatgpt-exec-claims/" + "a"*64, "sha": "b"*40}
        self.assertEqual(self.call("claim", "POST", DATA + "/git/refs", body,
                                   response=FakeResponse(201)), (201, {"ok": True}))
        self.reject("claim", "POST", DATA + "/git/refs", body,
                    fail=TimeoutError(TOKEN), calls=1)
        self.reject("claim", "POST", DATA + "/git/refs", body,
                    response=FakeResponse(302, headers=[("Location", "https://example.test")]),
                    calls=1)

    def test_incomplete_ambiguous_or_oversize_responses_fail_closed(self):
        for raw, headers in [
            (b'{"ok":true}', [("Content-Type","application/json"),("Content-Length","99")]),
            (b'{"ok":true}', [("Content-Type","application/json"),("Content-Length","11"),
                              ("Content-Length","11")]),
            (b'{}', [("Content-Type","application/json"),("Content-Length","2"),
                      ("Transfer-Encoding","chunked")]),
            (b'{}', [("Content-Type","application/json"),("Content-Length","2"),
                      ("Content-Encoding","gzip")]),
            (b'{}', [("Content-Type","application/json"),("Content-Length","2"),
                      ("Link",'<next>; rel="next"')]),
            (b'{}', [("Content-Type","application/json")]),
            (b'{}', [("Content-Type","application/json"),("Content-Length","999999999")]),
            (b'{}', [("Content-Type","text/html"),("Content-Length","2")]),
        ]:
            with self.subTest(headers=headers):
                self.reject("source", "GET", RUN, response=FakeResponse(raw=raw, headers=headers),
                            calls=1)
        for raw in [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1}garbage', b'null', b'\xff']:
            with self.subTest(raw=raw):
                self.reject("source", "GET", RUN, response=FakeResponse(raw=raw), calls=1)


    def test_real_http_chunk_framing_and_nonfinite_numbers(self):
        import http.client
        import io

        class Socket:
            def __init__(self, raw):
                self.raw = raw

            def makefile(self, *args, **kwargs):
                return io.BytesIO(self.raw)

        def response(raw):
            prefix = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                      b"Transfer-Encoding: chunked\r\n\r\n")
            result = http.client.HTTPResponse(Socket(prefix + raw))
            result.begin()
            return result

        for raw in (
            b"2\r\n{}\r\n",
            b"2\r\n{}\r\n0\r\n",
            b"2\r\n{}xx0\r\n\r\n",
            b"2\r\n{}\r\n0\r\nX-Extra: value\r\n\r\n",
            b"b\r\n{\"x\":1e999}\r\n0\r\n\r\n",
        ):
            with self.subTest(raw=raw):
                self.reject("source", "GET", RUN, response=response(raw), calls=1)
        self.assertEqual(self.call("source", "GET", RUN,
                                   response=response(b"1\r\n{\r\n1\r\n}\r\n0\r\n\r\n")),
                         (200, {}))

    def test_invalid_token_and_role_never_open_connection(self):
        from chatgpt_exec_canary_rest import CanaryRest, ContractError
        with patch("chatgpt_exec_canary_rest.http.client.HTTPSConnection") as factory:
            for role, token in [("admin", TOKEN), ("claim", ""), ("claim", "x\r\ny"),
                                ("source", " x"), ("source", None)]:
                with self.subTest(role=role):
                    with self.assertRaises(ContractError):
                        CanaryRest(role, token)
            factory.assert_not_called()


class MockObjects(prep.MockPreparation):
    def __init__(self):
        super().__init__()
        from prepare_chatgpt_exec_canary import prepare_canary
        from validate_chatgpt_exec_github_claim import normalize_approval
        from resolve_chatgpt_exec_canary_policy import destination_protection_digest
        from test_canary_destination_protection import DestinationMock
        self.protection_api = DestinationMock()
        self.protection_digest = destination_protection_digest(
            self.policy["data_repository_id"], self.protection_api, admin=True)
        self.protection_api.hide_bypass = True
        self.prepared = prepare_canary(self.policy, prep.REQUEST, prep.COMMIT,
                                      fixtures.RUN, 1, self.policy["source_sha"],
                                      super().source_api, super().data_api)
        self.reviews = [{
            "state": "approved",
            "comment": "approve-chatgpt-exec sha256:" + self.prepared["approval_sha256"]
                       + " protection sha256:" + self.protection_digest,
            "user": {"id": self.policy["reviewer_id"], "type": "User"},
            "environments": [{"id": self.policy["environment_id"]}],
        }]
        self.receipt = normalize_approval(self.policy, self.prepared["request"],
                                          self.run, self.reviews)
        self.receipt_bytes = fixtures.canonical(self.receipt)
        self.claim_blob = fixtures.git_oid("blob", self.receipt_bytes)
        self.claim_tree = fixtures.git_oid("tree", b"100644 claim.json\0" +
                                           bytes.fromhex(self.claim_blob))
        self.claim_commit = "e"*40
        self.posts = []
        self.failure = None
        self.tamper = False

    def source_api(self, method, path, body=None):
        if path == RUN + "/approvals":
            assert method == "GET" and body is None
            return 200, copy.deepcopy(self.reviews)
        return super().source_api(method, path, body)

    def data_api(self, method, path, body=None):
        if method == "GET" and (path.startswith(DATA + "/rulesets")
                                or path == DATA + "/branches/chatgpt-reports"):
            return self.protection_api(method, path, body)
        if method == "POST":
            self.posts.append((path, copy.deepcopy(body)))
            if self.failure == len(self.posts):
                return 409, {}
            if path == DATA + "/git/blobs":
                assert body == {"content": base64.b64encode(self.receipt_bytes).decode("ascii"),
                                "encoding": "base64"}
                return 201, {"sha": self.claim_blob}
            if path == DATA + "/git/trees":
                assert body == {"tree": [{"path": "claim.json", "mode": "100644",
                                         "type": "blob", "sha": self.claim_blob}]}
                return 201, {"sha": self.claim_tree}
            if path == DATA + "/git/commits":
                assert body == {"message": "ChatGPT Exec claim", "tree": self.claim_tree,
                                "parents": []}
                return 201, {"sha": self.claim_commit}
            raise AssertionError("Unexpected mutation: " + path)
        if path == DATA + "/git/commits/" + self.claim_commit:
            return 200, {"sha": self.claim_commit, "tree": {"sha": self.claim_tree},
                         "parents": [], "message": "wrong" if self.tamper else "ChatGPT Exec claim"}
        if path == DATA + "/git/trees/" + self.claim_tree:
            return 200, {"sha": self.claim_tree, "truncated": False, "tree": [
                {"path": "claim.json", "mode": "100644", "type": "blob",
                 "sha": self.claim_blob, "size": len(self.receipt_bytes)}]}
        if path == DATA + "/git/blobs/" + self.claim_blob:
            return 200, {"sha": self.claim_blob, "encoding": "base64",
                         "size": len(self.receipt_bytes),
                         "content": base64.b64encode(self.receipt_bytes).decode("ascii")}
        return super().data_api(method, path, body)


class ObjectTests(unittest.TestCase):
    def create(self, m, request=None):
        from create_chatgpt_exec_canary_claim import create_claim_commit
        return create_claim_commit(m.policy, request or m.prepared["request"],
                                   m.policy["source_sha"], m.source_api, m.data_api)

    def test_exact_root_claim_object_only_no_reference(self):
        m = MockObjects()
        self.assertEqual(self.create(m), m.claim_commit)
        self.assertEqual([p.rsplit("/", 1)[-1] for p, _ in m.posts],
                         ["blobs", "trees", "commits"])

    def test_rejects_bad_approval_or_prepared_request_before_mutation(self):
        from validate_chatgpt_exec_github_claim import ContractError
        m = MockObjects()
        m.reviews[0]["comment"] += "wrong"
        with self.assertRaises(ContractError):
            self.create(m)
        self.assertEqual(m.posts, [])
        m = MockObjects()
        request = dict(m.prepared["request"], request_sha256="0"*64)
        with self.assertRaises(ContractError):
            self.create(m, request)
        self.assertEqual(m.posts, [])

    def test_mutation_failure_is_not_retried_and_readback_is_required(self):
        from validate_chatgpt_exec_github_claim import ContractError
        for fail in (1, 2, 3):
            m = MockObjects()
            m.failure = fail
            with self.assertRaises(ContractError):
                self.create(m)
            self.assertEqual(len(m.posts), fail)
        m = MockObjects()
        m.tamper = True
        with self.assertRaises(ContractError):
            self.create(m)
        self.assertEqual(len(m.posts), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
