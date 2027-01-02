"""Exercise operator settings without a host kernel or a guest boot."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from storage_guest import drill_kernel, scan_address


class DrillSettings(unittest.TestCase):
    def test_aliases_and_precedence(self):
        with patch.dict(os.environ, IPAAS_DRILL_KERNEL="old", IPAAS_SCAN_ADDRESS="192.0.2.2", clear=True):
            self.assertEqual(drill_kernel(), Path("old"))
            self.assertEqual(scan_address(), "192.0.2.2")
            os.environ.update(ERRAND_DRILL_KERNEL="new", ERRAND_SCAN_ADDRESS="192.0.2.3")
            self.assertEqual(drill_kernel(), Path("new"))
            self.assertEqual(scan_address(), "192.0.2.3")

    def test_discovery(self):
        with patch.dict(os.environ, clear=True), tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(scan_address(), "192.0.2.1")
            with self.assertRaisesRegex(RuntimeError, "ERRAND_DRILL_KERNEL"):
                drill_kernel(root)
            for name in ("boot/vmlinuz-a", "boot/vmlinuz-b", "usr/local/share/ipaaas/drill-vmlinuz",
                         "usr/local/share/errand/drill-vmlinuz"):
                image = root / name
                image.parent.mkdir(parents=True, exist_ok=True)
                image.touch()
                self.assertEqual(drill_kernel(root), image)


if __name__ == "__main__":
    unittest.main()
