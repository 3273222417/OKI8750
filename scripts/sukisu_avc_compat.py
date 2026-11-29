#!/usr/bin/env python3
"""Select the AVC call signature from the target header, not state presence."""

from pathlib import Path
import re


def code_only(text):
    return re.sub(r"//[^\n]*|/\*[\s\S]*?\*/", " ", text)


def avc_has_state(header):
    declarations = re.findall(
        r"^\s*int\s+avc_has_perm\s*\(([^()]*)\)\s*;", code_only(header), re.M,
    )
    if len(declarations) != 1:
        raise ValueError("expected one avc_has_perm prototype in target avc.h")
    types = [re.sub(r"\s+", "", re.sub(r"\b\w+\s*$", "", parameter.strip()))
             for parameter in declarations[0].split(",")]
    modern = ["u32", "u32", "u16", "u32", "structcommon_audit_data*"]
    if types == modern:
        return False
    if types == ["structselinux_state*"] + modern:
        return True
    raise ValueError(f"unsupported avc_has_perm prototype: {declarations[0]}")


def compatibility_updates(common, kernel):
    util = Path(kernel) / "include/util.h"
    if not util.is_file():
        return []
    text = util.read_text(encoding="utf-8")
    if "#define ksu_avc_has_perm_compat(" not in text:
        return []
    header = Path(common) / "security/selinux/include/avc.h"
    has_state = avc_has_state(header.read_text(encoding="utf-8"))
    pattern = (
        r"#if defined\(KSU_COMPAT_(?:HAS_SELINUX_STATE|AVC_HAS_STATE)\)\n"
        r"#define ksu_avc_has_perm_compat\(\.\.\.\) avc_has_perm\(&selinux_state, __VA_ARGS__\)\n"
        r"#else\n#define ksu_avc_has_perm_compat\(\.\.\.\) avc_has_perm\(__VA_ARGS__\)\n#endif"
    )
    replacement = (
        "#if defined(KSU_COMPAT_AVC_HAS_STATE)\n"
        "#define ksu_avc_has_perm_compat(...) avc_has_perm(&selinux_state, __VA_ARGS__)\n"
        "#else\n#define ksu_avc_has_perm_compat(...) avc_has_perm(__VA_ARGS__)\n#endif"
    )
    updated, count = re.subn(pattern, lambda _: replacement, text)
    if count != 1:
        raise ValueError(f"unsupported AVC compatibility wrapper in {util}")
    config = Path(kernel) / "kbuild-config/compat.mk"
    flags = config.read_text(encoding="utf-8")
    flags = re.sub(r"^CFLAGS_core/init[.]o \+= -DKSU_COMPAT_AVC_HAS_STATE\n?", "", flags, flags=re.M)
    if has_state:
        flags = flags.rstrip("\n") + "\nCFLAGS_core/init.o += -DKSU_COMPAT_AVC_HAS_STATE\n"
    # Do not touch KSU_COMPAT_HAS_SELINUX_STATE: other APIs still need it.
    print(f"AVC compatibility: target avc_has_perm has {'6 (state)' if has_state else '5 (no state)'} arguments.")
    return [(util, updated), (config, flags)]
