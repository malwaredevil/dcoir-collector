#!/usr/bin/env python3
"""Raw ZIP digest and exact canary member validation with real ZIP fixtures."""
import hashlib
import io
import stat
import unittest
import warnings
import zipfile

import test_chatgpt_exec_canary_artifacts as fixtures
from validate_chatgpt_exec_github_claim import ContractError

REQUEST = "exec-642-canary"
ROOT = "chatgpt-exec/" + REQUEST + "/"
SEED = {ROOT + "progress_history.jsonl": b'{"phase":"running-harness"}\n',
        ROOT + "latest_progress_marker.json": b'{}\n',
        ROOT + "workflow_report.md": b"# Report\n"}
HANDOFF = {"claim-handoff.json": b'{"schema":"handoff"}\n'}
RESULT = {"execution_result.json": b'{"result":"success"}\n'}
BUNDLE = {"publication_manifest.json": b'{}\n',
          **{"phase-3/" + k: v for k, v in SEED.items()},
          **{"phase-4/" + k: v for k, v in SEED.items()},
          "phase-4/" + ROOT + "final_readback_marker.json": b'{}\n'}
NAMES = fixtures.NAMES


def make_zip(entries, *, directories=(), stored=False):
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED
                         if stored else zipfile.ZIP_DEFLATED) as archive:
        for directory in directories:
            archive.writestr(directory, b"")
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Duplicate name:")
            for name, value in entries:
                archive.writestr(name, value)
    return target.getvalue()


def metadata(name, raw):
    return {"id": 7000+NAMES.index(name), "name": name, "expired": False,
            "size_in_bytes": len(raw), "digest": "sha256:"+hashlib.sha256(raw).hexdigest()}


class ArchiveTests(unittest.TestCase):
    def reader(self):
        try:
            from validate_chatgpt_exec_canary_archive import read_verified_archive
        except ModuleNotFoundError as exc:
            if exc.name != "validate_chatgpt_exec_canary_archive":
                raise
            self.fail("Raw archive validation helper is not implemented")
        return read_verified_archive

    def read(self, name, raw, *, artifact=None, request_id=REQUEST):
        return self.reader()(metadata(name, raw) if artifact is None else artifact,
                             request_id, raw)

    def test_exact_four_artifact_layouts(self):
        for name, files in zip(NAMES, (SEED, HANDOFF, RESULT, BUNDLE)):
            for stored in (False, True):
                with self.subTest(name=name, stored=stored):
                    raw = make_zip(list(files.items())[::-1], stored=stored)
                    self.assertEqual(self.read(name, raw), files)

    def test_only_exact_optional_parent_directories(self):
        raw = make_zip(SEED.items(), directories=("chatgpt-exec/", ROOT))
        self.assertEqual(self.read(NAMES[0], raw), SEED)
        for directory in ("other/", ROOT+"extra/", ROOT+"../",
                          "CHATGPT-EXEC/", ROOT+"./"):
            raw = make_zip(SEED.items(), directories=(directory,))
            with self.subTest(directory=directory), self.assertRaises(ContractError):
                self.read(NAMES[0], raw)

    def test_archive_digest_size_and_metadata_must_match(self):
        raw = make_zip(SEED.items())
        for key, value in (("id", True), ("expired", True), ("expired", 0),
                           ("digest", "sha256:"+"0"*64), ("digest", None),
                           ("size_in_bytes", len(raw)+1), ("size_in_bytes", True),
                           ("size_in_bytes", 16*1024*1024+1), ("name", "unknown")):
            with self.subTest(key=key), self.assertRaises(ContractError):
                self.read(NAMES[0], raw, artifact=dict(metadata(NAMES[0], raw), **{key:value}))
        with self.assertRaises(ContractError):
            self.read(NAMES[0], raw+b"\x00", artifact=metadata(NAMES[0], raw))

    def test_missing_extra_duplicate_and_alias_names_are_rejected(self):
        base = list(SEED.items())
        path, data = base[0]
        for entries in (base[1:], base+[("unexpected", b"x")], base+[(path, data)],
                        base+[(path.upper(), data)],
                        [(ROOT+"../"+path.split("/")[-1], data)]+base[1:],
                        [("/"+path, data)]+base[1:],
                        [(ROOT+"./"+path.split("/")[-1], data)]+base[1:]):
            with self.subTest(entries=[x[0] for x in entries]), self.assertRaises(ContractError):
                self.read(NAMES[0], make_zip(entries))

    def test_raw_backslash_member_is_never_normalized_into_allowed_path(self):
        path = next(iter(SEED))
        raw = make_zip(SEED.items())
        # Modify both ZIP headers after writing; Windows ZipInfo normalizes
        # backslashes during creation and would otherwise erase the attack.
        original = path.encode("ascii")
        self.assertEqual(raw.count(original), 2)
        raw = raw.replace(original, original.replace(b"/", b"\\"))
        with self.assertRaises(ContractError):
            self.read(NAMES[0], raw)

    def test_hidden_uncompressed_suffix_cannot_be_truncated_to_declared_size(self):
        import struct
        import zlib
        prefix = b"visible"
        raw = bytearray(make_zip([("claim-handoff.json", prefix + b"hidden")]))
        central = raw.index(b"PK\x01\x02")
        crc = zlib.crc32(prefix)
        # Both headers lie consistently about the uncompressed length and CRC.
        # The underlying DEFLATE stream still contains the undeclared suffix.
        struct.pack_into("<I", raw, 14, crc)
        struct.pack_into("<I", raw, 22, len(prefix))
        struct.pack_into("<I", raw, central+16, crc)
        struct.pack_into("<I", raw, central+24, len(prefix))
        with self.assertRaises(ContractError):
            self.read(NAMES[1], bytes(raw))

    def test_symlink_device_and_dos_directory_entries_are_rejected(self):
        path, value = next(iter(HANDOFF.items()))
        for mode, attr in ((stat.S_IFLNK|0o777, 0), (stat.S_IFIFO|0o644, 0),
                           (stat.S_IFCHR|0o644, 0), (stat.S_IFREG|0o644, 0x10),
                           (stat.S_IFREG|0o644, 0x400)):
            info = zipfile.ZipInfo(path)
            info.create_system = 3
            info.external_attr = (mode << 16)|attr
            with self.subTest(mode=mode, attr=attr), self.assertRaises(ContractError):
                self.read(NAMES[1], make_zip([(info, value)]))

    def test_streaming_writer_descriptor_and_exact_directory_boundary(self):
        class NonSeekable(io.BytesIO):
            def seek(self, *args):
                raise OSError("stream is not seekable")

        target = NonSeekable()
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("claim-handoff.json", HANDOFF["claim-handoff.json"])
        raw = target.getvalue()
        self.assertIn(b"PK\x07\x08", raw)
        self.assertEqual(self.read(NAMES[1], raw), HANDOFF)
        import struct
        descriptor = raw.index(b"PK\x07\x08")
        central = raw.index(b"PK\x01\x02")
        for offset in (descriptor+4, descriptor+8, descriptor+12,
                       len(raw)-22+8, len(raw)-22+10, len(raw)-22+12):
            corrupt = bytearray(raw)
            corrupt[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ContractError):
                self.read(NAMES[1], bytes(corrupt))
        # A local record with inconsistent compression/flags must not be read
        # under the interpretation of a valid-looking central directory.
        for offset in (6, 8):
            corrupt = bytearray(raw)
            corrupt[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ContractError):
                self.read(NAMES[1], bytes(corrupt))
        # Remove the optional descriptor signature and repair the central offset.
        unsigned = bytearray(raw[:descriptor] + raw[descriptor+4:])
        struct.pack_into("<I", unsigned, len(unsigned)-6, central-4)
        self.assertEqual(self.read(NAMES[1], bytes(unsigned)), HANDOFF)

    def test_bounded_uncompressed_members(self):
        for name, path, limit in ((NAMES[0], next(iter(SEED)), 1024*1024),
                                  (NAMES[1], "claim-handoff.json", 32768),
                                  (NAMES[2], "execution_result.json", 32768)):
            files = dict(SEED) if name==NAMES[0] else dict(HANDOFF if name==NAMES[1] else RESULT)
            files[path] = b"x"*limit
            self.assertEqual(self.read(name, make_zip(files.items())), files)
            for value in (b"", b"x"*(limit+1)):
                files[path] = value
                with self.subTest(name=name, size=len(value)), self.assertRaises(ContractError):
                    self.read(name, make_zip(files.items()))

    def test_corrupt_crc_truncation_and_zip_envelope_rejected(self):
        raw = make_zip([("claim-handoff.json", b"UNIQUE_CRC_PAYLOAD")], stored=True)
        for corrupt in (b"not a zip", raw[:-1], raw+b"junk", b"prefix"+raw,
                        raw.replace(b"UNIQUE_CRC_PAYLOAD", b"CHANGED_CRC_BYTES!")):
            with self.subTest(length=len(corrupt)), self.assertRaises(ContractError):
                self.read(NAMES[1], corrupt)

    def test_portable_request_identity_and_exact_artifact_kind(self):
        raw = make_zip(SEED.items())
        for request in ("../escape", ".", "CON", "a\\b", "", "a/b", None):
            with self.subTest(request=request), self.assertRaises(ContractError):
                self.read(NAMES[0], raw, request_id=request)
        with self.assertRaises(ContractError):
            self.read(NAMES[1], raw)

    def test_nul_suffix_must_not_alias_valid_filename(self):
        # A ZIP directory entry containing a NUL is truncated by ZipInfo.filename.
        raw = make_zip([("claim-handoff.jsonXjunk", b"payload")])
        raw = raw.replace(b"claim-handoff.jsonXjunk", b"claim-handoff.json\x00junk")
        with self.assertRaises(ContractError):
            self.read(NAMES[1], raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
