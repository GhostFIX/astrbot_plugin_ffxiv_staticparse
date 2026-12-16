#!/usr/bin/env python3
"""Tests for the local DPS skill database.

Run from the repository root::

    python -m unittest tools/skilldb/test_skilldb.py -v

The tests are data-level checks: they do not start the web server and do not
touch ``backend/app``.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from import_skills import (  # noqa: E402
    DEFAULT_OUT,
    LEVEL_SOURCES,
    icon_path,
    sha256_file,
    validate_dataset,
)

LEVELS = (70, 80, 90, 100)
REQUIRED = (
    "action_id",
    "level_cap",
    "name",
    "description",
    "icon_id",
    "icon_path",
    "class_job",
    "learned_level",
    "action_type",
    "range",
    "radius",
    "cast_time",
    "recast_time",
    "potency_text",
    "potency_value",
)


class SkillDatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data_dir = DEFAULT_OUT
        cls.manifest_path = cls.data_dir / "manifest.json"
        if not cls.manifest_path.exists():
            raise unittest.SkipTest(f"skill database not generated: {cls.manifest_path}")
        cls.manifest = json.loads(cls.manifest_path.read_text(encoding="utf-8"))
        cls.levels: dict[int, dict] = {}
        for level in LEVELS:
            path = cls.data_dir / str(level) / "skills.json"
            if not path.exists():
                raise unittest.SkipTest(f"missing level data: {path}")
            cls.levels[level] = json.loads(path.read_text(encoding="utf-8"))

    def test_manifest_lists_all_four_levels(self) -> None:
        self.assertEqual(self.manifest["schema_version"], 1)
        self.assertEqual(sorted(self.manifest["level_caps"]), list(LEVELS))
        self.assertEqual(
            sorted(self.manifest["levels"].keys(), key=int),
            [str(level) for level in LEVELS],
        )

    def test_each_output_matches_manifest_hash_and_count(self) -> None:
        for level in LEVELS:
            path = self.data_dir / str(level) / "skills.json"
            meta = self.manifest["levels"][str(level)]
            self.assertEqual(meta["count"], self.levels[level]["count"])
            self.assertEqual(meta["count"], len(self.levels[level]["skills"]))
            self.assertEqual(meta["sha256"], sha256_file(path))
            self.assertEqual(meta["bytes"], path.stat().st_size)
            self.assertEqual(self.levels[level]["level_cap"], level)

    def test_required_fields_and_invariants(self) -> None:
        for level, payload in self.levels.items():
            seen: set[int] = set()
            for skill in payload["skills"]:
                for key in REQUIRED:
                    self.assertIn(key, skill, f"Lv{level} action {skill.get('action_id')} missing {key}")
                action_id = skill["action_id"]
                self.assertGreater(action_id, 0)
                self.assertNotIn(action_id, seen)
                seen.add(action_id)
                self.assertEqual(skill["level_cap"], level)
                self.assertGreater(skill["learned_level"], 0)
                self.assertLessEqual(skill["learned_level"], level)
                self.assertTrue(skill["name"].strip())
                self.assertTrue(skill["class_job"].strip())
                self.assertFalse(skill["is_pvp"])
                self.assertIsInstance(skill["range"], int)
                self.assertIsInstance(skill["radius"], int)
                self.assertIsInstance(skill["cast_time"], (int, float))
                self.assertIsInstance(skill["recast_time"], (int, float))
                if skill["icon_id"]:
                    self.assertEqual(skill["icon_path"], icon_path(skill["icon_id"]))
                if skill["potency_value"] is not None:
                    self.assertIsInstance(skill["potency_value"], int)
                    self.assertGreaterEqual(skill["potency_value"], 0)
                self.assertEqual(skill["desc"], skill["description"])
                self.assertEqual(skill["type"], skill["action_type"])

    def test_no_pvp_or_do_h_professions(self) -> None:
        forbidden = {"CRP", "BSM", "ARM", "GSM", "LTW", "WVR", "ALC", "CUL", "MIN", "BTN", "FSH"}
        for level, payload in self.levels.items():
            jobs = {skill["class_job"] for skill in payload["skills"]}
            self.assertFalse(jobs & forbidden, f"Lv{level} contains crafting/gathering jobs")
            self.assertFalse(any(skill["is_pvp"] for skill in payload["skills"]))

    def test_all_combat_jobs_are_represented(self) -> None:
        # End-of-expansion combat roster.  BLU is a limited job but is a
        # combat job and is kept in the dataset with is_limited_job=true.
        roster_70 = {
            "PLD", "WAR", "DRK", "GNB",
            "WHM", "SCH", "AST", "SGE",
            "MNK", "DRG", "NIN", "SAM", "RPR", "VPR",
            "BRD", "MCH", "DNC", "BLM", "SMN", "RDM", "PCT",
            "GLA", "PGL", "MRD", "LNC", "ARC", "CNJ", "THM", "ACN", "ROG",
        }
        for level, payload in self.levels.items():
            jobs = {skill["class_job"] for skill in payload["skills"]}
            expected = set(roster_70)
            if level == 70:
                expected -= {"GNB", "DNC", "SGE", "RPR", "VPR", "PCT"}
            elif level == 80:
                expected -= {"SGE", "RPR", "VPR", "PCT"}
            elif level == 90:
                expected -= {"VPR", "PCT"}
            missing = expected - jobs
            self.assertFalse(missing, f"Lv{level} missing jobs: {sorted(missing)}")

    def test_sam_actions_and_level_gating(self) -> None:
        # The DPS page's executable examples: 花车 / 月光 / 雪风 / 纷乱雪月花.
        for level, expected in ((70, True), (80, True), (90, True), (100, True)):
            by_id = {skill["action_id"]: skill for skill in self.levels[level]["skills"]}
            if expected:
                self.assertIn(7482, by_id, f"Lv{level} missing 花车")
                self.assertEqual(by_id[7482]["class_job"], "SAM")
                self.assertTrue(by_id[7482]["description"])
                self.assertIsNotNone(by_id[7482]["potency_value"])
                # 7487 is stored with ClassJob=0 in 4.57/5.58 and is rescued
                # through ClassJobCategory / higher-level id hints.
                self.assertIn(7487, by_id)
                self.assertEqual(by_id[7487]["class_job"], "SAM")
        # 意气冲天 (16482) is a 5.x action and must not leak into the 70 cap.
        ids_70 = {skill["action_id"] for skill in self.levels[70]["skills"]}
        ids_80 = {skill["action_id"] for skill in self.levels[80]["skills"]}
        self.assertNotIn(16482, ids_70)
        self.assertIn(16482, ids_80)

    def test_base_class_job_family_mapping(self) -> None:
        skills = self.levels[100]["skills"]
        gla = next(skill for skill in skills if skill["class_job"] == "GLA")
        pld = next(skill for skill in skills if skill["class_job"] == "PLD")
        acn = next(skill for skill in skills if skill["class_job"] == "ACN")
        self.assertIn("PLD", gla["job_family"])
        self.assertIn("GLA", pld["job_family"])
        self.assertIn("SMN", acn["job_family"])
        self.assertIn("SCH", acn["job_family"])

    def test_role_actions_are_marked(self) -> None:
        for level, payload in self.levels.items():
            role = [skill for skill in payload["skills"] if skill["is_role_action"]]
            self.assertTrue(role, f"Lv{level} has no role actions")
            for skill in role:
                self.assertEqual(skill["class_job"], "ROLE")
                self.assertEqual(skill["class_job_id"], 0)
                self.assertEqual(skill["job_family"], ["ROLE"])

    def test_text_quality(self) -> None:
        for level, payload in self.levels.items():
            skills = payload["skills"]
            with_description = sum(1 for skill in skills if skill["description"].strip())
            with_potency = sum(1 for skill in skills if skill["potency_value"] is not None)
            self.assertGreaterEqual(
                with_description / len(skills), 0.95,
                f"Lv{level} description coverage too low",
            )
            self.assertGreaterEqual(
                with_potency / len(skills), 0.45,
                f"Lv{level} potency coverage too low",
            )
            for skill in skills:
                self.assertNotIn("<UIForeground>", skill["description"])
                self.assertNotIn("F201F", skill["description"])
                self.assertNotIn("0101", skill["description"])

    def test_validate_dataset_function(self) -> None:
        result = validate_dataset(self.data_dir, LEVELS)
        self.assertEqual(result["manifest"]["level_caps"], list(LEVELS))


if __name__ == "__main__":
    unittest.main(verbosity=2)
