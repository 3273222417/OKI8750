"""Behavioral regression tests for legacy and split Nova kbuild layouts."""

from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prepare_sukisu import prepare
from sukisu_layout import build_inputs
from verify_sukisu_build import embedded_runner, verify


VERSION = """REPO_BRANCH := main
LOCAL_COUNT := $(shell curl invalid)
KSU_VERSION := 0
VERSION_TAG := unknown
KSU_VERSION_FULL := unknown
KSU_RELEASE_VER := $(shell curl invalid)
RELEASE_COMMITS := $(shell curl invalid)
"""
SPLIT = """kernelsu-y := core/init.o
MDIR := $(realpath $(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
KSU_KBUILD_DIR := $(MDIR)/kbuild-config
include $(KSU_KBUILD_DIR)/version.mk
include $(KSU_KBUILD_DIR)/manager.mk
"""
IDENTITY = """KSU_PACKAGE_NAME := com.sukisu.nova
KSU_EXPECTED_SIZE := 0x35c
KSU_EXPECTED_HASH := unchanged
"""


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.common = self.root / "common"
        self.kernel = self.root / "KernelSU/kernel"
        self.put("common/drivers/Makefile", "# drivers\n")
        self.put("common/drivers/Kconfig", 'menu "Drivers"\nendmenu\n')
        self.put("common/arch/arm64/configs/gki_defconfig", "CONFIG_KSU=n\n")
        self.put("KernelSU/kernel/Kconfig", "config KSU\nconfig KSU_SUSFS\n")

    def put(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_prepare(self, susfs):
        # Windows unit tests cannot create symlinks without Developer Mode.
        # Real Linux setup/integration is verified separately by Actions.
        with patch.object(Path, "symlink_to") as link:
            prepare(self.root, susfs, 35121, 4125, "e" * 40, "3.0.0")
        link.assert_called_once_with("../../KernelSU/kernel", target_is_directory=True)

    def split(self):
        self.put("KernelSU/kernel/Makefile", "# manual wrapper, intentionally no identity\n")
        self.put("KernelSU/kernel/Kbuild", SPLIT)
        self.put("KernelSU/kernel/kbuild-config/version.mk", VERSION)
        self.put("KernelSU/kernel/kbuild-config/manager.mk", IDENTITY)

    def test_legacy_builtin(self):
        path = self.put("KernelSU/kernel/Makefile", VERSION + "KSU_PACKAGE_NAME ?= com.sukisu.nova\n")
        self.run_prepare(True)
        self.assertIn("KSU_VERSION := 35121", path.read_text(encoding="utf-8"))

    def test_legacy_main_kbuild(self):
        path = self.put("KernelSU/kernel/Kbuild", VERSION + "KSU_PACKAGE_NAME ?= com.sukisu.nova\n")
        self.run_prepare(False)
        self.assertIn("KSU_VERSION := 35121", path.read_text(encoding="utf-8"))
        self.assertIn("# CONFIG_KSU_SUSFS is not set", (self.common / "arch/arm64/configs/gki_defconfig").read_text())

    def test_split_patches_version_only_and_preserves_identity(self):
        self.split()
        self.run_prepare(True)
        self.assertEqual(IDENTITY, (self.kernel / "kbuild-config/manager.mk").read_text())
        self.assertEqual(SPLIT, (self.kernel / "Kbuild").read_text())
        version = (self.kernel / "kbuild-config/version.mk").read_text(encoding="utf-8")
        self.assertIn("KSU_VERSION := 35121", version)
        self.assertIn("REPO_BRANCH := " + "e" * 40, version)
        self.assertNotIn("$(shell curl", version)

    def test_kbuild_precedes_conflicting_wrapper(self):
        self.split()
        self.put("KernelSU/kernel/Makefile", VERSION + "KSU_PACKAGE_NAME ?= wrong.package\n")
        self.run_prepare(True)
        self.assertEqual("version.mk", build_inputs(self.kernel).version.name)

    def test_unknown_manager_rejected_before_writes(self):
        self.split()
        self.put("KernelSU/kernel/kbuild-config/manager.mk", IDENTITY.replace("com.sukisu.nova", "wrong.package"))
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with self.assertRaisesRegex(ValueError, "not the expected"):
            self.run_prepare(True)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_missing_split_include_is_rejected(self):
        self.split()
        (self.kernel / "kbuild-config/version.mk").unlink()
        with self.assertRaisesRegex(ValueError, "required source file missing"):
            build_inputs(self.kernel)

    def test_unwired_split_files_do_not_establish_identity(self):
        self.split()
        self.put("KernelSU/kernel/Kbuild", "# no actual includes\n")
        with self.assertRaisesRegex(ValueError, "not the expected"):
            self.run_prepare(True)

    def test_duplicate_version_assignment_fails_before_writes(self):
        self.split()
        path = self.put("KernelSU/kernel/kbuild-config/version.mk", VERSION + "KSU_VERSION := 1\n")
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "expected one KSU_VERSION"):
            self.run_prepare(True)
        self.assertEqual(before, path.read_bytes())

    def test_susfs_still_requires_susfs_kconfig(self):
        self.split()
        self.put("KernelSU/kernel/Kconfig", "config KSU\n")
        with self.assertRaisesRegex(ValueError, "SUSFS requires"):
            self.run_prepare(True)


class BuildOutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.common = self.root / "common"
        self.kernel = self.common / "drivers/kernelsu"
        self.put("drivers/kernelsu/Kbuild", SPLIT)
        self.put("drivers/kernelsu/kbuild-config/version.mk", VERSION)
        self.put("drivers/kernelsu/kbuild-config/manager.mk", IDENTITY)
        payload = bytearray(64)
        payload[:6] = b"\x7fELF\x02\x01"
        struct.pack_into("<H", payload, 18, 183)
        self.payload = bytes(payload)
        self.header = self.put("drivers/kernelsu/preinit/runner/runner_xxd.h",
                               "unsigned char runner_binary[] = {" +
                               ",".join(f"0x{b:02x}" for b in payload) +
                               "};\nunsigned int runner_binary_len = 64;\n")
        self.command = self.put("out/drivers/kernelsu/core/.init.o.cmd",
                                "cmd := clang -DKSU_VERSION=35121 core/init.c\n"
                                "deps := preinit/runner/runner_xxd.h preinit/preinit.c\n")
        image = self.common / "out/arch/arm64/boot/Image"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"arm64-image" + self.payload)

    def put(self, relative, text):
        path = self.common / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_unity_checks_embedded_payload_in_image(self):
        verify(self.common, True, 35121)

    def test_rejects_wrong_ci_compile_version(self):
        with self.assertRaisesRegex(ValueError, "compile flags"):
            verify(self.common, True, 35122)

    def test_disabled_preinit_is_rejected(self):
        self.command.write_text("cmd := clang -DKSU_VERSION=35121\n")
        with self.assertRaisesRegex(ValueError, "dependency missing"):
            verify(self.common, True, 35121)

    def test_missing_payload_in_image_is_rejected(self):
        (self.common / "out/arch/arm64/boot/Image").write_bytes(b"wrong Image")
        with self.assertRaisesRegex(ValueError, "absent"):
            verify(self.common, True, 35121)

    def test_runner_length_mismatch_is_rejected(self):
        self.header.write_text(self.header.read_text().replace("len = 64", "len = 65"))
        with self.assertRaisesRegex(ValueError, "length mismatch"):
            embedded_runner(self.header)

    def test_wrong_runner_arch_is_rejected(self):
        self.header.write_text(self.header.read_text().replace("0xb7", "0x3e"))
        with self.assertRaisesRegex(ValueError, "AArch64 ELF"):
            embedded_runner(self.header)


if __name__ == "__main__":
    unittest.main()
