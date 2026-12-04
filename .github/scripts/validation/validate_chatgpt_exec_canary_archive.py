#!/usr/bin/env python3
"""Verify canary ZIP bytes against trusted artifact metadata without extraction.

The caller supplies metadata already bound to the exact source run and producer
job. Only the returned byte strings may be consumed. Network acquisition,
canonical JSON/claim validation and publication-manifest verification belong to
their respective trusted callers; archive integrity alone is not authorization.
"""
from __future__ import annotations

import hashlib
import io
import stat
import struct
import zipfile
import zlib

from validate_chatgpt_exec_canary_artifacts import ARTIFACT_PRODUCERS, MAX_ARCHIVE_BYTES
from validate_chatgpt_exec_github_claim import (
    ContractError, DIGEST, full_hash, positive_id, segment_ok,
)
from validate_chatgpt_report_transition import FINAL, HISTORY, MARKER, MAX_BLOB, REPORT, require

HANDOFF_NAME = "claim-handoff.json"
RESULT_NAME = "execution_result.json"
MANIFEST_NAME = "publication_manifest.json"
MAX_RECORD_BYTES = 32768
SEED_NAMES = (HISTORY, MARKER, REPORT)


def member_limits(name: str, request_id: str) -> dict[str, int]:
    """Fixed layouts shared by the archive consumers and publication builder."""
    require(isinstance(request_id, str) and segment_ok(request_id),
            "Unsafe canary archive request identity")
    require(isinstance(name, str) and name in ARTIFACT_PRODUCERS,
            "Unexpected canary artifact name")
    root = f"chatgpt-exec/{request_id}/"
    seed = {root + leaf: MAX_BLOB for leaf in SEED_NAMES}
    if name == "chatgpt-canary-progress-seed":
        return seed
    if name == "chatgpt-canary-claim-handoff":
        return {HANDOFF_NAME: MAX_RECORD_BYTES}
    if name == "chatgpt-canary-execution-result":
        return {RESULT_NAME: MAX_RECORD_BYTES}
    return {
        MANIFEST_NAME: MAX_BLOB,
        **{"phase-3/" + path: size for path, size in seed.items()},
        **{"phase-4/" + path: size for path, size in seed.items()},
        "phase-4/" + root + FINAL: MAX_BLOB,
    }


def parent_directories(paths: dict[str, int]) -> set[str]:
    result = set()
    for path in paths:
        parts = path.split("/")
        result.update("/".join(parts[:index]) + "/" for index in range(1, len(parts)))
    return result


def verified_zip_bytes(artifact: dict, raw: bytes) -> None:
    require(isinstance(artifact, dict) and positive_id(artifact.get("id"))
            and artifact.get("expired") is False,
            "Invalid verified artifact metadata")
    size = artifact.get("size_in_bytes")
    require(type(size) is int and 0 < size <= MAX_ARCHIVE_BYTES
            and type(raw) is bytes and len(raw) == size,
            "Downloaded archive size disagrees with verified metadata")
    digest = artifact.get("digest")
    require(isinstance(digest, str) and digest.startswith("sha256:")
            and full_hash(digest[7:], DIGEST)
            and hashlib.sha256(raw).hexdigest() == digest[7:],
            "Downloaded archive digest disagrees with verified metadata")
    # Canary archives have no self-extracting prefix or archive-level comment.
    # Reject appended/concatenated data instead of accepting alternative views.
    require(raw.startswith(b"PK\x03\x04") and len(raw) >= 22
            and raw[-22:-18] == b"PK\x05\x06" and raw[-2:] == b"\x00\x00",
            "Unexpected canary ZIP envelope")


def read_member(raw: bytes, info: zipfile.ZipInfo, limit: int, boundary: int) -> bytes:
    """Check actual compressed bytes, not ZipExtFile's declared-size truncation."""
    start = info.header_offset
    require(type(start) is int and 0 <= start <= boundary - 30,
            "ZIP local header outside member boundary")
    fields = struct.unpack_from("<4s5H3I2H", raw, start)
    sig, _, flags, method, _, _, crc, compressed, expanded, name_len, extra_len = fields
    name_start = start + 30
    data_start = name_start + name_len + extra_len
    data_end = data_start + info.compress_size
    require(sig == b"PK\x03\x04" and flags == info.flag_bits
            and method == info.compress_type
            and data_start <= data_end <= boundary
            and raw[name_start:name_start + name_len] == info.orig_filename.encode("ascii"),
            "ZIP local header disagrees with central directory")
    # Small canary archives use 32-bit sizes. A streaming writer may instead
    # supply sizes and CRC in a data descriptor following the compressed bytes.
    expected = (info.CRC, info.compress_size, info.file_size)
    if flags & 8:
        require(all(actual in (0, want)
                    for actual, want in zip((crc, compressed, expanded), expected)),
                "ZIP streaming header disagrees with central directory")
        descriptor = raw[data_end:boundary]
        if len(descriptor) == 16 and descriptor.startswith(b"PK\x07\x08"):
            descriptor = descriptor[4:]
        require(len(descriptor) == 12 and struct.unpack("<III", descriptor) == expected,
                "Invalid ZIP data descriptor")
    else:
        require((crc, compressed, expanded) == expected and data_end == boundary,
                "ZIP member has inconsistent sizes or unlisted trailing bytes")
    payload = raw[data_start:data_end]
    if method == zipfile.ZIP_STORED:
        require(len(payload) <= limit, "Stored ZIP member exceeds bound")
        content = payload
    else:
        decoder = zlib.decompressobj(-15)
        content = decoder.decompress(payload, limit + 1)
        require(len(content) <= limit and decoder.eof
                and not decoder.unconsumed_tail and not decoder.unused_data,
                "ZIP compressed stream does not terminate at the exact member boundary")
    require(len(content) == info.file_size and (zlib.crc32(content) & 0xFFFFFFFF) == info.CRC,
            "ZIP member content length or CRC mismatch")
    return content


def read_verified_archive(artifact: dict, request_id: str, raw: bytes) -> dict[str, bytes]:
    """Return bounded regular file bytes only after complete archive validation."""
    verified_zip_bytes(artifact, raw)
    limits = member_limits(artifact.get("name"), request_id)
    directories = parent_directories(limits)
    seen = set()
    result = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
            entries = archive.infolist()
            require(len(limits) <= len(entries) <= len(limits) + len(directories),
                    "Unexpected ZIP member count")
            # Bound and reconcile the standard single-disk directory before
            # consuming member streams. The small synthetic layout needs no ZIP64.
            _, disk, central_disk, disk_count, count, central_size, central_start, _ = (
                struct.unpack_from("<4s4H2IH", raw, len(raw) - 22))
            require(disk == central_disk == 0 and disk_count == count == len(entries)
                    and central_start == archive.start_dir
                    and central_start + central_size == len(raw) - 22,
                    "Unexpected or inconsistent ZIP central directory")
            ordered = sorted(entries, key=lambda member: member.header_offset)
            require(ordered[0].header_offset == 0, "Unlisted ZIP prefix")
            for index, info in enumerate(ordered):
                boundary = (ordered[index + 1].header_offset if index + 1 < len(ordered)
                            else central_start)
                name = info.orig_filename
                require(name == info.filename and name not in seen
                        and (name in limits or name in directories),
                        "Unexpected, aliased or duplicate ZIP member path")
                seen.add(name)
                require(info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        and not info.flag_bits & (1 | 32 | 64 | 8192),
                        "Unsupported or encrypted ZIP member")
                # Unix type bits may be absent on Windows-produced archives.
                # DOS volume/device/reparse bits are never valid here.
                mode = stat.S_IFMT(info.external_attr >> 16)
                dos = info.external_attr & 0xFFFF
                require(not dos & (0x08 | 0x40 | 0x400), "Special ZIP member attributes")
                directory = name in directories
                if directory:
                    require(info.is_dir() and mode in (0, stat.S_IFDIR)
                            and info.file_size == 0,
                            "Unexpected ZIP directory type or content")
                    limit = 0
                else:
                    require(not info.is_dir() and mode in (0, stat.S_IFREG)
                            and not dos & 0x10,
                            "ZIP member is not a regular file")
                    limit = limits[name]
                    require(0 < info.file_size <= limit, "ZIP member size outside fixed bound")
                content = read_member(raw, info, limit, boundary)
                if not directory:
                    result[name] = content
            require(set(result) == set(limits), "Missing required ZIP file")
    except ContractError:
        raise
    except (OSError, EOFError, ValueError, RuntimeError, NotImplementedError,
            zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, struct.error, UnicodeError):
        raise ContractError("Cannot verify bounded canary ZIP archive") from None
    return result
