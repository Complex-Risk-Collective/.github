"""Hazard definition registry: validation, version lookup, immutability lock, draft import."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mh_hazards.registry import DefinitionError, HazardDefinition, Registry, dump_yaml  # noqa: E402

BASE = {
    "id": "damaging_gust", "version": 1, "status": "provisional", "label": "Gust", "family": "terrestrial",
    "variable": {"name": "i10fg", "units": "m/s"}, "cell_aggregation": "max",
    "time_window": {"length": "1h", "statistic": "max"},
    "threshold": {"type": "absolute", "op": ">=", "value": 25},
    "merge_gap": "0h", "min_duration": "1h", "region": "CONUS", "notes": "first",
}


def write(root, doc):
    p = Path(root) / doc["id"] / f"v{doc['version']}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dump_yaml(doc))
    return p


def variant(**kw):
    d = copy.deepcopy(BASE)
    d.update(kw)
    return d


class ValidationTests(unittest.TestCase):
    def test_bad_definitions_rejected(self):
        bad = [
            variant(family="weather"),
            variant(threshold={"type": "absolute", "op": ">", "value": 25}),
            variant(threshold={"type": "percentile", "op": ">=", "percentile": 120}),
            variant(time_window={"length": "0h", "statistic": "max"}),
            variant(region="Europe"),
            variant(id="Damaging Gust"),
        ]
        for doc in bad:
            with self.assertRaises(DefinitionError):
                HazardDefinition(doc)

    def test_file_name_must_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "damaging_gust" / "v2.yaml"
            with self.assertRaises(DefinitionError):
                HazardDefinition(variant(), p)

    def test_hash_ignores_status_and_notes(self):
        a = HazardDefinition(variant())
        self.assertEqual(a.hash, HazardDefinition(variant(status="production", notes="fixed typo")).hash)
        self.assertNotEqual(a.hash, HazardDefinition(variant(merge_gap="2h")).hash)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write(self.root, variant())
        write(self.root, variant(version=2, threshold={"type": "absolute", "op": ">=", "value": 30}))
        write(self.root, variant(version=3, status="draft"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_latest_skips_drafts(self):
        reg = Registry(self.root)
        self.assertEqual(reg.get("damaging_gust").ref, "damaging_gust@v2")
        self.assertEqual(reg.get("damaging_gust", allow_draft=True).ref, "damaging_gust@v3")
        self.assertEqual(reg.get("damaging_gust@v1").threshold["value"], 25)

    def test_lock_detects_edits_to_released_versions(self):
        reg = Registry(self.root)
        self.assertEqual(reg.lock(), ["damaging_gust@v1", "damaging_gust@v2"])
        self.assertEqual(Registry(self.root).check()[0], [])
        write(self.root, variant(merge_gap="3h"))                     # someone edits v1 in place
        errors, _ = Registry(self.root).check()
        self.assertEqual(len(errors), 1)
        self.assertIn("damaging_gust@v1 changed", errors[0])
        write(self.root, variant(status="production", notes="promoted"))  # lifecycle change only
        self.assertEqual(Registry(self.root).check()[0], [])

    def test_import_drafts_takes_next_free_version(self):
        drafts = self.root / "drafts.yaml"
        drafts.write_text(yaml.safe_dump_all([variant(version=1, status="provisional", merge_gap="2h")]))
        written = Registry(self.root).import_drafts(drafts)
        self.assertEqual([p.name for p in written], ["v4.yaml"])
        d = Registry(self.root).get("damaging_gust@v4")
        self.assertEqual((d.status, d.merge_gap_h), ("draft", 2.0))


if __name__ == "__main__":
    unittest.main()
