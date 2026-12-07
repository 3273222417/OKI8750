#!/usr/bin/env python3
"""Reject an incomplete APK, HTML error page or changed rolling CI asset."""

import argparse
import hashlib
import json
from pathlib import Path
import struct
import zipfile


def manifest_identity(data):
    """Read only package/versionCode from Android's binary XML manifest."""
    if len(data) < 8 or struct.unpack_from("<HHI", data) != (3, 8, len(data)):
        raise ValueError("invalid binary AndroidManifest.xml header")
    strings = None
    offset = 8
    while offset < len(data):
        kind, header_size, size = struct.unpack_from("<HHI", data, offset)
        end = offset + size
        if header_size < 8 or size < header_size or end > len(data):
            raise ValueError("invalid binary AndroidManifest.xml chunk")
        if kind == 1:
            if header_size < 28:
                raise ValueError("invalid Android string pool")
            count, _, flags, start, _ = struct.unpack_from("<IIIII", data, offset + 8)
            if offset + header_size + 4 * count > end or start > size:
                raise ValueError("Android string pool exceeds manifest")
            strings = []

            def length(pos, utf8):
                unit = 1 if utf8 else 2
                if pos + unit > end:
                    raise ValueError("truncated Android string length")
                first = data[pos] if utf8 else struct.unpack_from("<H", data, pos)[0]
                mask = 0x80 if utf8 else 0x8000
                if first & mask:
                    if pos + 2 * unit > end:
                        raise ValueError("truncated Android long string length")
                    second = data[pos + unit] if utf8 else struct.unpack_from("<H", data, pos + unit)[0]
                    return ((first & (mask - 1)) << (8 if utf8 else 16)) | second, pos + 2 * unit
                return first, pos + unit

            for index in range(count):
                pos = offset + start + struct.unpack_from("<I", data, offset + header_size + 4 * index)[0]
                utf8 = bool(flags & 0x100)
                length_value, pos = length(pos, utf8)
                if utf8:
                    length_value, pos = length(pos, True)
                byte_count = length_value * (1 if utf8 else 2)
                if pos + byte_count > end:
                    raise ValueError("Android string exceeds manifest")
                strings.append(data[pos:pos + byte_count].decode("utf-8" if utf8 else "utf-16le"))
        elif kind == 0x102:
            if strings is None or header_size < 16 or size < 36:
                raise ValueError("manifest element has no valid string pool")
            ext = offset + 16
            _, tag, attr_start, attr_size, attr_count = struct.unpack_from("<IIHHH", data, ext)
            if tag >= len(strings):
                raise ValueError("invalid Android manifest tag")
            if strings[tag] == "manifest":
                attributes = {}
                if attr_size < 20 or ext + attr_start + attr_size * attr_count > end:
                    raise ValueError("invalid Android manifest attributes")
                for index in range(attr_count):
                    pos = ext + attr_start + index * attr_size
                    _, name, raw, value_size, _, value_type, value = struct.unpack_from("<IIIHBBI", data, pos)
                    if name >= len(strings) or value_size != 8:
                        raise ValueError("invalid Android manifest attribute value")
                    if raw != 0xffffffff:
                        if raw >= len(strings):
                            raise ValueError("invalid Android manifest string index")
                        parsed = strings[raw]
                    elif value_type == 3 and value < len(strings):
                        parsed = strings[value]
                    elif value_type in (0x10, 0x11):
                        parsed = value
                    else:
                        continue
                    attributes[strings[name]] = parsed
                return attributes.get("package"), int(attributes.get("versionCode", -1))
        offset = end
    raise ValueError("Android manifest element not found")


def verify(path, release):
    asset = release["asset"]
    if path.name != asset["name"] or path.stat().st_size != asset["size"]:
        raise ValueError("Manager APK filename/size differs from resolved CI asset")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if asset.get("sha256") and digest != asset["sha256"]:
        raise ValueError("Manager APK SHA256 differs from resolved release digest")
    with zipfile.ZipFile(path) as apk:
        members = apk.namelist()
        if "AndroidManifest.xml" not in members or "classes.dex" not in members:
            raise ValueError("download is not an Android Manager APK")
        if sum(info.file_size for info in apk.infolist()) > 512 * 1024 * 1024:
            raise ValueError("Manager APK exceeds unpacked size limit")
        if apk.testzip() is not None:
            raise ValueError("Manager APK ZIP integrity failed")
        package, version = manifest_identity(apk.read("AndroidManifest.xml"))
        if package != "com.sukisu.nova" or version != release["version"]:
            raise ValueError(f"Manager APK identity/version mismatch: {package} / {version}")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("release_json", type=Path)
    args = parser.parse_args()
    try:
        digest = verify(args.apk, json.loads(args.release_json.read_text(encoding="utf-8")))
    except (OSError, KeyError, ValueError, struct.error, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Manager APK verification failed: {exc}\n")
    print(f"Manager APK ZIP integrity and resolved release verified; SHA256={digest}")


if __name__ == "__main__":
    main()
