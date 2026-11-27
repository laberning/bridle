"""A release is refused while the specification still has a placeholder (tools/release.py)."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import release
from bridle import bridle


class PlaceholdersBlockARelease(unittest.TestCase):
    def _run(self, out: Path) -> tuple[int, str]:
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "315619200"}), contextlib.redirect_stderr(err):
            return release.main(["release.py", str(out)]), err.getvalue()

    def test_a_pending_get_rssi_reply_bound_names_each_profile(self):
        with mock.patch.object(bridle, "rssi_reply_bound_us", return_value=None):
            self.assertEqual(sorted(e.split(":")[0] for e in release.unset_bounds()),
                             ["phy_profile gfsk_raw", "phy_profile ieee802154_oqpsk_250k"])

    def test_a_release_with_a_pending_bound_builds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bridle, "rssi_reply_bound_us", return_value=None):
            code, err = self._run(Path(tmp) / "dist")
            self.assertEqual(code, 2)
            self.assertIn("-get-rssi-reply-us is 'pending'", err)
            self.assertFalse((Path(tmp) / "dist").exists())

    def test_stated_bounds_leave_nothing_open(self):
        with mock.patch.object(bridle, "rssi_reply_bound_us", return_value=500):
            self.assertEqual(release.unset_bounds(), [])


if __name__ == "__main__":
    unittest.main()
