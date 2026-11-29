#!/usr/bin/env python3
"""Verify the compiled Nova version and the preinit payload actually in Image."""

import argparse
from pathlib import Path
import re
import struct

from sukisu_layout import build_inputs


def embedded_runner(header):
    text = header.read_text(encoding="utf-8")
    arrays = re.findall(r"unsigned char runner_binary\[\]\s*=\s*\{([^}]*)\}\s*;", text, re.S)
    sizes = re.findall(r"unsigned int runner_binary_len\s*=\s*([0-9]+)\s*;", text)
    if len(arrays) != 1 or len(sizes) != 1:
        raise ValueError(f"invalid embedded preinit runner declarations: {header}")
    values = [item.strip() for item in arrays[0].strip().rstrip(",").split(",")]
    if not values or not all(re.fullmatch(r"0x[0-9a-fA-F]{2}", item) for item in values):
        raise ValueError(f"invalid embedded preinit runner bytes: {header}")
    payload = bytes(int(item, 16) for item in values)
    if len(payload) != int(sizes[0]):
        raise ValueError(f"embedded preinit runner length mismatch: {header}")
    if len(payload) < 64 or payload[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", payload, 18)[0] != 183:
        raise ValueError(f"preinit runner is not an AArch64 ELF: {header}")
    return payload


def verify(common, susfs, version):
    kernel = common / "drivers/kernelsu"
    layout = build_inputs(kernel)
    output = common / "out/drivers/kernelsu"
    command = output / ("core/.init.o.cmd" if layout.unity or not susfs else ".ksu_main.o.cmd")
    flags = command.read_text(encoding="utf-8")
    if not re.search(rf"(?:^|\s)-DKSU_VERSION={version}(?:\s|$)", flags):
        raise ValueError(f"Nova compile flags do not match CI {version}: {command}")
    if layout.unity:
        # The new unity build embeds a checked-in runner_xxd.h instead of
        # generating out/.../runner.elf. Require the real dependency and bytes,
        # so silently compiling out preinit cannot pass the build verifier.
        for dependency in ("preinit/runner/runner_xxd.h", "preinit/preinit.c"):
            if dependency not in flags:
                raise ValueError(f"preinit dependency missing from {command}: {dependency}")
        payload = embedded_runner(kernel / "preinit/runner/runner_xxd.h")
        if payload not in (common / "out/arch/arm64/boot/Image").read_bytes():
            raise ValueError("embedded preinit runner is absent from the compiled Image")
        print(f"Embedded AArch64 preinit runner verified in Image ({len(payload)} bytes).")
    elif not (output / "preinit/runner.elf").is_file() or not (output / "preinit/runner.elf").stat().st_size:
        raise ValueError(f"compiled preinit runner missing: {output / 'preinit/runner.elf'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("susfs", choices=("true", "false"))
    parser.add_argument("version", type=int)
    args = parser.parse_args()
    try:
        verify(args.common, args.susfs == "true", args.version)
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f"SukiSU-Nova build verification failed: {exc}\n")


if __name__ == "__main__":
    main()
