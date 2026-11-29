"""Guard against vendor backports decoupling selinux_state and AVC signatures."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from sukisu_avc_compat import avc_has_state, compatibility_updates


FIVE = "int avc_has_perm(u32 ssid, u32 tsid, u16 tclass, u32 requested, struct common_audit_data *auditdata);\n"
SIX = FIVE.replace("(u32", "(struct selinux_state *state, u32", 1)
WRAPPER = """#if defined(KSU_COMPAT_HAS_SELINUX_STATE)
#define ksu_avc_has_perm_compat(...) avc_has_perm(&selinux_state, __VA_ARGS__)
#else
#define ksu_avc_has_perm_compat(...) avc_has_perm(__VA_ARGS__)
#endif
"""
FLAGS = """ifeq ($(shell grep -q 'struct selinux_state ' $(srctree)/security/selinux/include/security.h; echo $$?),0)
CFLAGS_core/init.o += -DKSU_COMPAT_HAS_SELINUX_STATE
endif
"""


class AVCTests(unittest.TestCase):
    def test_five_argument_vendor_signature(self):
        self.assertFalse(avc_has_state("struct selinux_state {};\n" + FIVE))

    def test_six_argument_signature(self):
        self.assertTrue(avc_has_state(SIX))

    def test_comments_do_not_select_the_old_signature(self):
        self.assertFalse(avc_has_state("/* " + SIX + " */\n" + FIVE))

    def test_unknown_signature_rejected(self):
        with self.assertRaises(ValueError):
            avc_has_state(FIVE.replace("u32 requested", "u64 requested"))

    def test_duplicate_prototype_rejected(self):
        with self.assertRaises(ValueError):
            avc_has_state(FIVE + SIX)

    def fixture(self, root, header):
        (root / "common/security/selinux/include").mkdir(parents=True)
        (root / "kernel/include").mkdir(parents=True)
        (root / "kernel/kbuild-config").mkdir(parents=True)
        (root / "common/security/selinux/include/avc.h").write_text(header)
        (root / "kernel/include/util.h").write_text(WRAPPER)
        (root / "kernel/kbuild-config/compat.mk").write_text(FLAGS)

    def test_only_avc_flag_changes_and_selinux_call_remains(self):
        for header, expected in ((FIVE, False), (SIX, True)):
            with self.subTest(state=expected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.fixture(root, header)
                updates = compatibility_updates(root / "common", root / "kernel")
                # Planning is read-only. Upstream identity and permission checks
                # remain untouched: only call-shape selection is changed.
                self.assertEqual(WRAPPER, (root / "kernel/include/util.h").read_text())
                util, flags = [text for _, text in updates]
                self.assertIn("avc_has_perm(&selinux_state, __VA_ARGS__)", util)
                self.assertIn("avc_has_perm(__VA_ARGS__)", util)
                self.assertIn("#if defined(KSU_COMPAT_AVC_HAS_STATE)", util)
                self.assertIn(FLAGS, flags)
                self.assertEqual(expected, "-DKSU_COMPAT_AVC_HAS_STATE" in flags)
                for path, text in updates:
                    path.write_text(text)
                self.assertEqual(updates, compatibility_updates(root / "common", root / "kernel"))


if __name__ == "__main__":
    unittest.main()
