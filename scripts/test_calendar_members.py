"""日历 build_calendar 临时加练固定队成员统计的 join 回归测试。

回归目标：
- Fight 与 FightParticipant 必须按 fight_id 关联，杜绝 SQL 笛卡尔积 SAWarning；
- 窗口外场次、无 session 场次、路人/非名册成员的参战记录不得串入目标场次名单；
- fixed_member_count 与 fixed_member_ids 返回正确的去重名册成员。
"""
from __future__ import annotations

import sys
import unittest
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.exc import SAWarning  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from ffxivsp.core.db import Base  # noqa: E402
from ffxivsp.models import (  # noqa: E402
    Character, Fight, FightParticipant, Project, RaidSession, Report, RosterAssignment,
)
from ffxivsp.services import attendance as att  # noqa: E402


class CalendarFixedMembersTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

        day_in = "2026-12-20"
        t_in = att.combine(day_in, 20 * 60)  # 当天 20:00 本地时间
        day_out = "2026-12-25"             # 查询窗口之外的日期

        with self.Session() as db:
            db.add(Project(id=1, name="日历测试队"))
            db.add(Report(id=1, project_id=1, host="cn", code="CAL001",
                          start_at=t_in - 10_000, end_at=t_in + 1_000_000, revision=1))
            db.add_all([
                RaidSession(id=10, project_id=1, start_at=t_in, end_at=t_in + 7_200_000,
                            kind="unknown", kind_source="auto", updated_at=t_in),
                # 窗口外场次：其参战角色也在本队名册里，用于验证不会跨场次串入 session 10。
                RaidSession(id=20, project_id=1, start_at=att.combine(day_out, 20 * 60),
                            end_at=att.combine(day_out, 22 * 60), kind="unknown",
                            kind_source="auto", updated_at=t_in),
            ])
            db.add_all([
                Fight(id=100, report_id=1, project_id=1, fight_id=1, session_id=10,
                      start_at=t_in, end_at=t_in + 180_000, dur_ms=180_000,
                      is_kill=1, is_trash=0),
                Fight(id=101, report_id=1, project_id=1, fight_id=2, session_id=10,
                      start_at=t_in + 200_000, end_at=t_in + 380_000, dur_ms=180_000,
                      is_kill=0, is_trash=0),
                Fight(id=200, report_id=1, project_id=1, fight_id=3, session_id=20,
                      start_at=att.combine(day_out, 20 * 60),
                      end_at=att.combine(day_out, 20 * 60) + 180_000, dur_ms=180_000,
                      is_kill=1, is_trash=0),
                # 不属于任何场次的非计划加练 fight（session_id 为 NULL）
                Fight(id=300, report_id=1, project_id=1, fight_id=4, session_id=None,
                      start_at=t_in + 1_000_000, end_at=t_in + 1_180_000, dur_ms=180_000,
                      is_kill=1, is_trash=0),
            ])
            chars = [
                (1, "角色一"), (2, "角色二"), (4, "其他场次成员"), (5, "未挂场次成员"),
            ]
            for cid, name in chars:
                db.add(Character(id=cid, project_id=1, name=name, name_norm=name,
                                 server="测试服", server_norm="测试服", job="骑士"))
                db.add(RosterAssignment(
                    project_id=1, character_id=cid, job="骑士", position="MT",
                    kind="regular", starts_on="2026-01-01"))

            def part(fight_pk, actor_id, char_id, guest=False):
                return FightParticipant(
                    fight_id=fight_pk, actor_id=actor_id, character_id=char_id,
                    name_snapshot=f"a{actor_id}", server_snapshot="测试服",
                    job="骑士", is_guest=1 if guest else 0)

            db.add_all([
                part(100, 1, 1), part(100, 2, 2), part(100, 3, 3, guest=True),  # 路人 3 排除
                part(101, 1, 1),  # 同一成员在同一场次打多把，去重后仍只算 1 人
                part(200, 4, 4),  # 窗口外 session 20 的名册成员 4：不应串进 session 10
                part(300, 5, 5),  # session_id=NULL 的 fight 的名册成员 5：不应串进 session 10
            ])
            db.commit()

    def tearDown(self):
        self.engine.dispose()

    def test_fixed_member_ids_are_scoped_to_session_fights_without_cartesian(self):
        with self.Session() as db:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                result = att.build_calendar(db, 1, "2026-12-20", "2026-12-21")
            cartesian = [w for w in caught
                         if issubclass(w.category, SAWarning)
                         and "cartesian product" in str(w.message).lower()]
            self.assertEqual(cartesian, [], f"仍存在笛卡尔积告警：{cartesian}")

        day = next(d for d in result["days"] if d["date"] == "2026-12-20")
        sessions = {s["id"]: s for s in day["sessions"]}
        self.assertIn(10, sessions)
        s10 = sessions[10]
        self.assertEqual(s10["fixed_member_ids"], [1, 2])
        self.assertEqual(s10["fixed_member_count"], 2)
        self.assertNotIn(4, s10["fixed_member_ids"])
        self.assertNotIn(5, s10["fixed_member_ids"])


if __name__ == "__main__":
    unittest.main()
