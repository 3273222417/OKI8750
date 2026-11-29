#!/usr/bin/env python3
"""Locate Nova's active kbuild inputs without executing any Make expressions."""

from pathlib import Path
import re
from typing import NamedTuple


class BuildInputs(NamedTuple):
    entry: Path
    version: Path
    manager: Path
    unity: bool


def build_inputs(kernel):
    kernel = Path(kernel)
    # Linux kbuild prefers Kbuild over Makefile, including for in-tree builds.
    entry = kernel / "Kbuild"
    if not entry.is_file():
        entry = kernel / "Makefile"
    if not entry.is_file():
        raise ValueError(f"required source file missing: {entry}")
    text = entry.read_text(encoding="utf-8")
    includes = re.findall(
        r"^include[ \t]+\$\(KSU_KBUILD_DIR\)/(version|manager)[.]mk[ \t]*(?:#.*)?$",
        text, re.M,
    )
    unity = bool(re.search(r"^kernelsu-y[ \t]*:=[ \t]*core/init[.]o[ \t]*$", text, re.M))
    if includes:
        if sorted(includes) != ["manager", "version"] or not re.search(
            r"^KSU_KBUILD_DIR[ \t]*:=[ \t]*\$\(MDIR\)/kbuild-config[ \t]*$", text, re.M,
        ):
            raise ValueError(f"unsupported split Nova build layout in {entry}")
        version = kernel / "kbuild-config/version.mk"
        manager = kernel / "kbuild-config/manager.mk"
        for path in (version, manager):
            if not path.is_file():
                raise ValueError(f"required source file missing: {path}")
        if not unity:
            raise ValueError(f"unsupported split Nova translation unit in {entry}")
    else:
        version = manager = entry
    return BuildInputs(entry, version, manager, unity)
