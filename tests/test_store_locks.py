"""Two requests changing one JSON store at the same moment both land.

Each store is read whole, changed and written back whole, and waitress serves
requests on several threads. Every test here rejects a route that reads the
store before it holds that store's lock: the second write then puts back a copy
without the first one's change.
"""
from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as app_module  # noqa: E402
from app import app  # noqa: E402

STORES = ("fingerprints", "hidden", "target_overrides", "saved_searches")


class TestConcurrentWrites(unittest.TestCase):
    def setUp(self):
        td = Path(tempfile.mkdtemp())
        paths = {f"{s.upper()}_PATH": td / f"{s}.json" for s in STORES}
        paths.update(PLANS_PATH=td / "plans.json", GEAR_PATH=td / "gear.json")
        caches = {f"_{s}_cache{end}": None for s in (*STORES, "plans", "gear")
                  for end in ("", "_mtime")}
        for name, value in {**paths, **caches}.items():
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _at_once(self, store, calls):
        """Run both calls so that, unless a lock keeps the second out, each has
        read the store before either writes it."""
        name = f"load_{store}"
        real = getattr(app_module, name)
        both_have_read = threading.Barrier(2)

        def load():
            data = real()
            try:
                both_have_read.wait(timeout=0.5)
            except threading.BrokenBarrierError:
                pass  # the other request is waiting for the lock
            return data

        codes = []
        with mock.patch.object(app_module, name, load):
            threads = [threading.Thread(target=lambda c=c: codes.append(
                c(app.test_client()).status_code)) for c in calls]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)
        self.assertEqual(len(codes), 2)
        self.assertTrue(all(c < 300 for c in codes), codes)
        return real()

    def test_two_nina_profiles_reporting_their_gear(self):
        got = self._at_once("fingerprints", [
            lambda c, n=n: c.post("/api/plans/match", json={
                "profile_name": n, "focal_length_mm": 540,
                "camera": {"sensor_px": [6252, 4176], "pixel_size_um": 3.76}})
            for n in ("RIG-A", "RIG-B")])
        self.assertEqual(set(got["profiles"]), {"RIG-A", "RIG-B"})

    def test_two_targets_hidden(self):
        got = self._at_once("hidden", [
            lambda c, k=k: c.post("/api/hidden", json={"kind": "targets", "key": k, "hidden": True})
            for k in (1, 2)])
        self.assertEqual(set(got["targets"]), {"1", "2"})

    def test_two_targets_marked_finished(self):
        got = self._at_once("target_overrides", [
            lambda c, k=k: c.post("/api/target-overrides", json={"target_id": k, "finished": True})
            for k in (1, 2)])
        self.assertEqual(set(got["overrides"]), {"1", "2"})

    def test_two_searches_saved(self):
        got = self._at_once("saved_searches", [
            lambda c, n=n: c.post("/api/saved-searches", json={"id": n, "name": n, "source_id": "s"})
            for n in ("a", "b")])
        self.assertEqual({s["id"] for s in got["searches"]}, {"a", "b"})

    def test_a_search_deleted_while_another_is_saved(self):
        app_module.save_saved_searches({"version": 1, "searches": [{"id": "old"}]})
        got = self._at_once("saved_searches", [
            lambda c: c.delete("/api/saved-searches/old"),
            lambda c: c.post("/api/saved-searches", json={"id": "new", "name": "n", "source_id": "s"})])
        self.assertEqual([s["id"] for s in got["searches"]], ["new"])


if __name__ == "__main__":
    unittest.main()
