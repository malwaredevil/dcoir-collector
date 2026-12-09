#!/usr/bin/env python3
"""Offline exact-ID download tests using the real HTTP parser and ZIP verifier."""
from __future__ import annotations

import hashlib
import http.client
import io
import unittest
from unittest.mock import patch

import test_chatgpt_exec_canary_archive as archives
from validate_chatgpt_exec_github_claim import ContractError

TOKEN = "synthetic-source-token"
HOST = "productionresultssa14.blob.core.windows.net"
TARGET = "/actions-results/run-id/workflow-job-run-id/artifacts/example.zip?sig=synthetic%2Fsignature&se=2026-12-04"
LOCATION = "https://" + HOST + TARGET
ENDPOINT = "/repos/malwaredevil/dcoir-collector/actions/artifacts/7000/zip"


class FakeSocket:
    def __init__(self, raw):
        self.raw = raw

    def makefile(self, mode):
        return io.BytesIO(self.raw)


def response(status=200, headers=(), body=b""):
    raw = (f"HTTP/1.1 {status} Test\r\n" +
           "".join(f"{key}: {value}\r\n" for key, value in headers) +
           "\r\n").encode("ascii") + body
    result = http.client.HTTPResponse(FakeSocket(raw))
    result.begin()
    return result


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.raw = archives.make_zip(archives.SEED.items())
        self.artifact = archives.metadata(archives.NAMES[0], self.raw)

    def downloader(self):
        try:
            from download_chatgpt_exec_canary_archive import download_verified_archive
        except ModuleNotFoundError as exc:
            if exc.name != "download_chatgpt_exec_canary_archive":
                raise
            self.fail("Exact artifact download helper is not implemented")
        return download_verified_archive

    def run_download(self, *, artifact=None, token=TOKEN, first=None, second=None,
                     request_id=archives.REQUEST, reject=False, calls=2):
        downloader = self.downloader()
        first = first if first is not None else response(
            302, [("Location", LOCATION), ("Content-Length", "0")])
        second = second if second is not None else self.blob()
        with patch("download_chatgpt_exec_canary_archive.http.client.HTTPSConnection") as factory:
            from unittest.mock import Mock
            api, storage = Mock(), Mock()
            api.getresponse.return_value = first
            if isinstance(second, Exception):
                storage.getresponse.side_effect = second
            else:
                storage.getresponse.return_value = second
            factory.side_effect = [api, storage]
            args = (self.artifact if artifact is None else artifact, request_id, token)
            if reject:
                with self.assertRaises(ContractError) as error:
                    downloader(*args)
                self.assertNotIn(TOKEN, str(error.exception))
                self.assertNotIn("synthetic%2Fsignature", str(error.exception))
                self.assertIsNone(error.exception.__cause__)
                value = None
            else:
                value = downloader(*args)
            self.assertEqual(factory.call_count, calls)
            if calls >= 1:
                api.request.assert_called_once()
                self.assertEqual(api.request.call_args.args[:2], ("GET", ENDPOINT))
                self.assertEqual(api.request.call_args.kwargs["headers"]["Authorization"],
                                 "Bearer " + token)
                self.assertEqual(factory.call_args_list[0].args, ("api.github.com",))
                self.assertTrue(factory.call_args_list[0].kwargs["context"].check_hostname)
                api.close.assert_called_once()
            if calls == 2:
                storage.request.assert_called_once()
                self.assertEqual(storage.request.call_args.args[:2], ("GET", TARGET))
                headers = storage.request.call_args.kwargs["headers"]
                self.assertNotIn("authorization", {k.lower() for k in headers})
                self.assertNotIn("cookie", {k.lower() for k in headers})
                self.assertNotIn(TOKEN, repr(storage.request.call_args))
                self.assertEqual(factory.call_args_list[1].args, (HOST,))
                self.assertTrue(factory.call_args_list[1].kwargs["context"].check_hostname)
                storage.close.assert_called_once()
            return value

    def blob(self, raw=None, headers=None, status=200):
        raw = self.raw if raw is None else raw
        headers = [("Content-Type", "application/zip"),
                   ("Content-Length", str(len(raw)))] if headers is None else headers
        return response(status, headers, raw)

    def test_exact_id_download_returns_only_verified_files(self):
        self.assertEqual(self.run_download(), archives.SEED)
        self.assertEqual(self.run_download(second=self.blob(headers=[
            ("Content-Type", "application/octet-stream"),
            ("Content-Length", str(len(self.raw)))])), archives.SEED)

    def test_invalid_metadata_or_token_never_contacts_network(self):
        for key, value in (("id", True), ("id", 0), ("id", "7000"),
                           ("name", "unexpected"), ("expired", True),
                           ("digest", "bad"), ("size_in_bytes", True),
                           ("size_in_bytes", 0), ("size_in_bytes", 16*1024*1024+1)):
            with self.subTest(key=key):
                self.run_download(artifact=dict(self.artifact, **{key:value}), reject=True, calls=0)
        for token in ("", "injected\r\nX-Header: test", None):
            self.run_download(token=token, reject=True, calls=0)
        self.run_download(request_id="../escape", reject=True, calls=0)

    def test_rejects_nonredirect_expired_and_duplicate_location(self):
        for first in (response(200, [("Content-Length", "0")]),
                      response(410, [("Content-Length", "0")]),
                      response(307, [("Location", LOCATION), ("Content-Length", "0")]),
                      response(302, [("Content-Length", "0")]),
                      response(302, [("Location", LOCATION), ("Location", LOCATION),
                                     ("Content-Length", "0")])):
            self.run_download(first=first, reject=True, calls=1)

    def test_rejects_redirect_outside_narrow_storage_scope(self):
        for location in (
            "http://"+HOST+TARGET, "https://evil.example"+TARGET,
            "https://"+HOST+".evil.example"+TARGET,
            "https://"+HOST+"@evil.example"+TARGET,
            "https://evil.example@"+HOST+TARGET,
            "https://"+HOST+":443"+TARGET, "https://127.0.0.1"+TARGET,
            "https://otheraccount.blob.core.windows.net"+TARGET,
            "https://"+HOST+"/other-container/abc.zip?sig=synthetic",
            "https://"+HOST+"/actions-results/../abc.zip?sig=synthetic",
            "https://"+HOST+"/actions-results/%2e%2e/abc.zip?sig=synthetic",
            "https://"+HOST+"/actions-results/run/abc.zip",
            "https://"+HOST+TARGET+"#fragment",
            "https://"+HOST+TARGET+"&token="+TOKEN,
            "https://"+HOST+TARGET+"&token=synthetic%2Dsource%2Dtoken",
            "https://"+HOST+TARGET+"&x=%GG",
            "//"+HOST+TARGET, "/actions-results/abc.zip?sig=synthetic",
        ):
            with self.subTest(location=location):
                self.run_download(first=response(302,[("Location",location),
                                  ("Content-Length","0")]), reject=True,calls=1)

    def test_rejects_second_redirect_and_partial_or_ambiguous_body(self):
        size = str(len(self.raw))
        for status, headers in (
            (302,[("Location", LOCATION),("Content-Length","0")]),
            (206,[("Content-Length",size),("Content-Type","application/zip"),
                  ("Content-Range","bytes 0-99/100")]),
            (200,[("Content-Length",size),("Content-Type","application/zip"),
                  ("Content-Range","bytes 0-99/100")]),
            (200,[("Content-Length",size),("Content-Length",size),
                  ("Content-Type","application/zip")]),
            (200,[("Content-Length",size),("Transfer-Encoding","chunked"),
                  ("Content-Type","application/zip")]),
            (200,[("Content-Length",size),("Content-Encoding","gzip"),
                  ("Content-Type","application/zip")]),
            (200,[("Content-Type","application/zip")]),
            (200,[("Content-Length",size),("Content-Type","text/html")]),
            (200,[("Content-Length",str(len(self.raw)+1)),("Content-Type","application/zip")]),
        ):
            with self.subTest(status=status, headers=headers):
                self.run_download(second=self.blob(status=status,headers=headers),reject=True)

    def test_wrong_bytes_short_body_and_timeout_fail_without_retry(self):
        size = str(len(self.raw))
        changed = bytearray(self.raw)
        changed[10] ^= 1
        self.run_download(second=self.blob(bytes(changed)), reject=True)
        self.run_download(second=self.blob(self.raw[:-1],headers=[
            ("Content-Type","application/zip"),("Content-Length",size)]),reject=True)
        self.run_download(second=TimeoutError(TOKEN+" "+LOCATION),reject=True)

    def test_malformed_headers_cannot_hide_conflicting_framing(self):
        for status, headers, body, calls in (
            (302, [("Location", LOCATION), ("Content-Length", "0")], b"", 1),
            (200, [("Content-Type", "application/zip"),
                   ("Content-Length", str(len(self.raw)))], self.raw, 2),
        ):
            raw = (f"HTTP/1.1 {status} Test\r\n" +
                   "".join(f"{key}: {value}\r\n" for key, value in headers) +
                   "invalid-header\r\nContent-Length: 1\r\n\r\n").encode("ascii") + body
            malformed = http.client.HTTPResponse(FakeSocket(raw))
            malformed.begin()
            self.assertTrue(malformed.headers.defects)
            with self.subTest(status=status):
                if calls == 1:
                    self.run_download(first=malformed, reject=True, calls=1)
                else:
                    self.run_download(second=malformed, reject=True)

    def test_duplicate_or_empty_signed_parameter_names_are_rejected(self):
        for suffix in ("&se=another", "&%73e=another", "&sig=another",
                       "&=value", "&%00=value"):
            with self.subTest(suffix=suffix):
                first = response(302, [("Location", LOCATION+suffix),
                                      ("Content-Length", "0")])
                self.run_download(first=first, reject=True, calls=1)

    def test_correct_archive_digest_does_not_authorize_unexpected_member(self):
        raw = archives.make_zip(list(archives.SEED.items())+[("../evil",b"x")])
        self.run_download(artifact=archives.metadata(archives.NAMES[0],raw),
                          second=self.blob(raw),reject=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
