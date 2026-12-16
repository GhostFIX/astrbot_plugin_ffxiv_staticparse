"""命令层身份解析单测：_resolve_identity 对历史 / 代打身份的回退。

直接建临时 sqlite 库（真实模型），不走 AstrBot。
运行（venv python）：python -m unittest scripts.test_commands_identity -v
"""

import os
import sys
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
_DB_DIR = Path(os.environ.get("TEMP") or r"J:/DS_H_Project/FFXIVStaticParse/smoke_tmp/tmp")
_DB_DIR.mkdir(parents=True, exist_ok=True)
_DB_PATH = Path(_DB_DIR) / "ffxivsp-cmd-test.db"
os.environ["FFXIVSP_DATABASE_URL"] = f"sqlite:///{_DB_PATH.as_posix()}"

sys.path.insert(0, str(_REPO.parent))  # bot 包用相对导入，需以仓库父目录为包根

from importlib import import_module  # noqa: E402

_pkg = _REPO.name
_cmd_mod = import_module(f"{_pkg}.bot.commands")
CommandError = _cmd_mod.CommandError
Commands = _cmd_mod.Commands
_db_mod = import_module(f"{_pkg}.ffxivsp.core.db")
_models_mod = import_module(f"{_pkg}.ffxivsp.models")
Base = _db_mod.Base
SessionLocal = _db_mod.SessionLocal
engine = _db_mod.engine
Character = _models_mod.Character
Project = _models_mod.Project
RosterAssignment = _models_mod.RosterAssignment


def _seed() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        db.add(Project(id=1, name="测试队"))
        db.flush()
        db.add_all([
            Character(id=1, project_id=1, name="现役", name_norm="现役",
                      server="萌芽池", server_norm="萌芽池"),
            Character(id=2, project_id=1, name="离任", name_norm="离任",
                      server="萌芽池", server_norm="萌芽池"),
            Character(id=3, project_id=1, name="代打哥", name_norm="代打哥",
                      server="宇宙和音", server_norm="宇宙和音"),
        ])
        db.add_all([
            # 现任 D1 武士
            RosterAssignment(id=1, project_id=1, character_id=1, position="D1",
                             job="Samurai", kind="regular",
                             starts_on="2026-11-01", ends_on=None),
            # 同位置历史身份：蝰蛇，已离任（0.2.1 之前命令查不到）
            RosterAssignment(id=2, project_id=1, character_id=2, position="D1",
                             job="Viper", kind="regular",
                             starts_on="2026-10-01", ends_on="2026-10-31"),
            # 同位置代打（单日）
            RosterAssignment(id=3, project_id=1, character_id=3, position="D2",
                             job="Ninja", kind="substitute",
                             starts_on="2026-12-15", ends_on="2026-12-15"),
            # D2 现任
            RosterAssignment(id=4, project_id=1, character_id=1, position="D2",
                             job="Reaper", kind="regular",
                             starts_on="2026-11-01", ends_on=None),
        ])
        db.commit()


class TestResolveIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _seed()
        cls.cmd = Commands.__new__(Commands)

    def test_position_current(self) -> None:
        self.assertEqual(self.cmd._resolve_identity(1, "D1"), "i:1")

    def test_position_fallback_historical(self) -> None:
        """同位置历史身份存在但无现任：项目内造一个只有历史 D3。"""
        with SessionLocal() as db:
            db.add(RosterAssignment(id=5, project_id=1, character_id=2,
                                    position="D3", job="Bard", kind="regular",
                                    starts_on="2026-09-01", ends_on="2026-09-30"))
            db.commit()
        self.assertEqual(self.cmd._resolve_identity(1, "D3"), "i:5")

    def test_full_historical(self) -> None:
        """已结束身份用完整格式可查（本次修复的核心场景）。"""
        self.assertEqual(self.cmd._resolve_identity(1, "离任@萌芽池@D1@Viper"), "i:2")
        self.assertEqual(self.cmd._resolve_identity(1, "离任@萌芽池@D1@蝰蛇"), "i:2")

    def test_full_substitute(self) -> None:
        """单日代打身份用完整格式可查。"""
        self.assertEqual(self.cmd._resolve_identity(1, "代打哥@宇宙和音@D2@忍者"), "i:3")

    def test_full_prefers_current_on_duplicate(self) -> None:
        """同名同位置同职业多段时优先现任。"""
        with SessionLocal() as db:
            db.add(Character(id=4, project_id=1, name="回流", name_norm="回流",
                             server="萌芽池", server_norm="萌芽池"))
            db.add_all([
                RosterAssignment(id=6, project_id=1, character_id=4,
                                 position="H1", job="White Mage", kind="regular",
                                 starts_on="2026-09-01", ends_on="2026-09-30"),
                RosterAssignment(id=7, project_id=1, character_id=4,
                                 position="H1", job="White Mage", kind="regular",
                                 starts_on="2026-11-01", ends_on=None),
            ])
            db.commit()
        self.assertEqual(self.cmd._resolve_identity(1, "回流@萌芽池@H1@白魔法师"), "i:7")

    def test_full_not_found(self) -> None:
        with self.assertRaises(CommandError):
            self.cmd._resolve_identity(1, "查无此人@萌芽池@D1@Viper")

    def test_position_never_existed(self) -> None:
        with self.assertRaises(CommandError):
            self.cmd._resolve_identity(1, "D9")

    def test_position_prefer_regular_over_substitute(self) -> None:
        """D2 有现任 regular：位置查询取现任，不落到代打。"""
        self.assertEqual(self.cmd._resolve_identity(1, "D2"), "i:4")


if __name__ == "__main__":
    unittest.main()
