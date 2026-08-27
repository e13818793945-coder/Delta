"""初始化演示数据：账号、课次、沙龙、时段、客户与若干周过程数据。

用法：python -m scripts.seed [--demo]
不带 --demo 只创建管理员与基础排期，适合真实上线。
"""
from __future__ import annotations

import random
import sys
from datetime import date, datetime, time, timedelta

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal, init_db
from app.models import (
    Customer, CustomerType, Deliverable, DeliverableKind, OrphanStage, OwnStage,
    ReviewState, Role, Salon, Student, StudentBaseline, Tier, TrainingSession, User,
    CoachSlot, WeeklyReport, utcnow,
)
from app.security import hash_password
from app.services import funnel
from app.services.notify import build_calendar
from app.services.scoring import compute_student_week, ensure_thresholds, week_bounds

START = settings.cohort_start


def _user(db, username, name, role, phone=None, email=None, pwd="peipao@2026") -> User:
    u = db.scalar(select(User).where(User.username == username))
    if u:
        return u
    u = User(username=username, display_name=name, password_hash=hash_password(pwd),
             role=role, phone=phone, email=email)
    db.add(u)
    db.flush()
    return u


def base_setup(db) -> dict:
    """任何环境都需要的基础数据：管理员、3 场培训、3 场沙龙。"""
    admin = _user(db, "admin", "系统管理员", Role.ADMIN, pwd="admin@2026")
    manager = _user(db, "pm", "项目经理·主理人", Role.MANAGER, email="pm@example.com")
    insurer = _user(db, "insurer", "保司内勤", Role.INSURER)

    trainings = [
        (1, "孤儿单建联与存量客户分层经营", 0,
         "破冰 → 身份介绍 → 保单检视切入 → 拒绝处理；A/B/C 分层与二次分层锁定重点"),
        (2, "KYC 衔接保单架构设计", 30,
         "家庭保障逻辑与保单架构基础；基于 KYC 的需求分析 → 方案设计 → 呈现 → 优化"),
        (3, "沙龙前中后全流程转化", 61,
         "沙龙前客户匹配与邀约话术；沙龙中现场配合；沙龙后专家陪谈与黄金 72 小时跟进"),
    ]
    for seq, title, offset, outline in trainings:
        if db.scalar(select(TrainingSession).where(TrainingSession.seq == seq)):
            continue
        held = START + timedelta(days=offset)
        db.add(TrainingSession(
            seq=seq, title=title, held_on=held, outline=outline,
            material_due=held - timedelta(days=2), homework_due=held + timedelta(days=5),
        ))

    salons = [
        (1, "家庭保单年度检视暨客户权益升级发布会", "孤儿单客户", 46),
        (2, "新经济形势下的家庭资产配置与保障规划", "综合类中产家庭", 76),
        (3, "法税视角下的财富安全与传承规划", "高端客户", 91),
    ]
    for seq, title, audience, offset in salons:
        if db.scalar(select(Salon).where(Salon.seq == seq)):
            continue
        held = START + timedelta(days=offset)
        db.add(Salon(seq=seq, title=title, audience=audience, held_on=held,
                     invite_due=held - timedelta(days=7)))

    db.commit()
    return {"admin": admin, "manager": manager, "insurer": insurer}


NAMES = ["陈慧敏", "李文轩", "王思远", "赵佳宁", "刘泽楷", "孙悦然", "周子涵", "吴嘉睿",
         "郑心怡", "冯浩宇", "蒋雨薇", "韩明轩", "沈亦菲", "许承宇", "何静姝",
         "曹梓豪", "邓小满", "范逸辰", "谢清和", "傅宁远"]
BRANCHES = ["广州分公司", "上海分公司", "湖南分公司"]


def demo(db) -> None:
    """演示数据：2 名教练、20 名学员、客户台账、前若干周的真实过程数据。"""
    coaches = [
        _user(db, "coach1", "张教练", Role.COACH, email="coach1@example.com"),
        _user(db, "coach2", "林教练", Role.COACH, email="coach2@example.com"),
    ]
    db.flush()

    rng = random.Random(20260915)
    names = NAMES[:20]
    while len(names) < 20:
        names.append(f"学员{len(names) + 1:02d}")

    students: list[Student] = []
    for i, name in enumerate(names, start=1):
        code = f"S{i:03d}"
        if db.scalar(select(Student).where(Student.code == code)):
            students.append(db.scalar(select(Student).where(Student.code == code)))
            continue
        u = _user(db, f"s{i:03d}", name, Role.STUDENT,
                  phone=f"1380000{i:04d}", email=f"s{i:03d}@example.com")
        s = Student(
            user_id=u.id, coach_id=coaches[i % 2].id, code=code,
            branch=BRANCHES[i % 3], join_date=date(2024, rng.randint(1, 12), 15),
            rank=rng.choice(["业务经理", "高级业务员", "资深顾问"]),
            target_premium=float(rng.choice([300000, 400000, 500000, 600000])),
            target_policies=rng.randint(8, 15),
        )
        db.add(s)
        db.flush()
        db.add(StudentBaseline(
            student_id=s.id, snapshot_date=START,
            customer_total=rng.randint(32, 58),
            tier_a=rng.randint(4, 9), tier_b=rng.randint(10, 18), tier_c=rng.randint(12, 30),
            orphan_received=rng.randint(30, 40),
            prior6m_policies=round(rng.uniform(3.0, 5.0), 1),
            prior6m_premium=float(rng.randint(28000, 62000)),
            rank_at_start=s.rank,
        ))
        students.append(s)
    db.commit()

    # 客户台账：每人 30-40 孤儿单 + 30-36 自有客户
    if not db.scalar(select(Customer).limit(1)):
        for s in students:
            for j in range(1, rng.randint(30, 40) + 1):
                db.add(Customer(
                    code=f"O-{s.code}-{j:03d}", student_id=s.id, ctype=CustomerType.ORPHAN,
                    alias=rng.choice(["张先生", "李女士", "王先生", "刘女士", "陈先生"]),
                    orphan_stage=OrphanStage.PENDING,
                    policy_premium=float(rng.choice([50000, 60000, 80000, 100000, 150000])),
                    policy_due=START + timedelta(days=rng.randint(5, 120)),
                    vip_level=rng.choice([None, None, "银卡", "金卡"]),
                    has_addon_history=rng.random() < 0.25,
                ))
            for j in range(1, rng.randint(30, 36) + 1):
                tier = rng.choices([Tier.A, Tier.B, Tier.C], weights=[2, 3, 5])[0]
                db.add(Customer(
                    code=f"C-{s.code}-{j:03d}", student_id=s.id, ctype=CustomerType.OWN,
                    alias=rng.choice(["赵先生", "孙女士", "周先生", "吴女士", "郑先生"]),
                    tier=tier, own_stage=OwnStage.TIERED,
                ))
        db.commit()

    # 教练放出 6 轮时段
    if not db.scalar(select(CoachSlot).limit(1)):
        for r, wk in enumerate([2, 4, 6, 8, 10, 12], start=1):
            ws, _ = week_bounds(wk)
            for coach in coaches:
                for d in range(3):
                    day = ws + timedelta(days=d)
                    db.add(CoachSlot(
                        coach_id=coach.id, round_no=r,
                        start_at=datetime.combine(day, time(9, 0)),
                        end_at=datetime.combine(day, time(12, 30)),
                        capacity=4,
                    ))
        db.commit()

    _simulate(db, students, rng)


def _simulate(db, students: list[Student], rng: random.Random) -> None:
    """模拟前 N 周的经营过程，让看板与报告有真实数据可看。"""
    today = date.today()
    weeks_done = max(0, min(12, (today - START).days // 7 + 1))
    if weeks_done == 0:
        weeks_done = 4  # 项目尚未开营时，仍造 4 周数据便于演示

    if db.scalar(select(WeeklyReport).limit(1)):
        return

    for s in students:
        # 每人一个稳定的“投入度”，制造真实的分布差异
        # 区间 0.62–1.40：多数学员认真投入，少数掉队——贴近真实班级分布，
        # 也让绿 / 黄 / 红三档在演示时都能出现。
        effort = rng.uniform(0.62, 1.40)
        customers = list(db.scalars(select(Customer).where(Customer.student_id == s.id)))
        orphans = [c for c in customers if c.ctype == CustomerType.ORPHAN]
        owns = [c for c in customers if c.ctype == CustomerType.OWN]

        # 锁定 5 个 A 类重点客户
        for c in [c for c in owns if c.tier == Tier.A][:5]:
            c.is_key = True

        for w in range(1, weeks_done + 1):
            ws, we = week_bounds(w)
            if rng.random() > min(0.96, 0.62 + effort * 0.3):
                continue  # 少数周未提交，制造缺交与预警

            reach = max(0, int(rng.gauss(11 * effort, 3)))
            meeting = max(0, min(reach, int(rng.gauss(3.4 * effort, 1.2))))
            db.add(WeeklyReport(
                student_id=s.id, week_no=w, week_start=ws, week_end=we,
                reach_count=reach, meeting_count=meeting,
                highlight=rng.choice([
                    "孤儿单客户完成保单检视，约到二次面谈",
                    "A 类客户认可保障缺口，进入方案设计",
                    "一位老客户带来转介绍",
                    None,
                ]),
                submitted_at=datetime.combine(ws + timedelta(days=4), time(21, 30)),
            ))

            # 推进若干客户阶段
            for c in rng.sample(orphans, min(len(orphans), max(0, int(rng.gauss(3 * effort, 1))))):
                nxt = funnel.allowed_next(c)
                if nxt and rng.random() < 0.75:
                    try:
                        funnel.transition(db, c, nxt[0], source="weekly", occurred_on=ws + timedelta(days=2))
                    except funnel.StageError:
                        pass
            for c in rng.sample(owns, min(len(owns), max(0, int(rng.gauss(2 * effort, 1))))):
                nxt = funnel.allowed_next(c)
                if nxt and rng.random() < 0.7:
                    try:
                        funnel.transition(db, c, nxt[0], source="weekly", occurred_on=ws + timedelta(days=3))
                    except funnel.StageError:
                        pass

            # 部分周提交并通过产出物
            for _ in range(max(0, int(rng.gauss(1.6 * effort, 0.8)))):
                c = rng.choice(customers)
                kind = rng.choice(list(DeliverableKind))
                db.add(Deliverable(
                    student_id=s.id, customer_id=c.id, kind=kind,
                    title=f"{c.code} · {kind.value}",
                    content="{}", submitted_on=ws + timedelta(days=rng.randint(1, 5)),
                    state=ReviewState.APPROVED if rng.random() < 0.78 else ReviewState.SUBMITTED,
                    reviewed_at=utcnow(),
                ))
        db.commit()

    for s in students:
        for w in range(1, weeks_done + 1):
            compute_student_week(db, s.id, w)
    db.commit()
    print(f"已模拟 {weeks_done} 周过程数据")


def main() -> None:
    init_db()
    with SessionLocal() as db:
        ensure_thresholds(db)
        created = build_calendar(db)
        accounts = base_setup(db)
        print(f"日历条目 {created} 条；管理员 admin / admin@2026")
        if "--demo" in sys.argv:
            demo(db)
            print("演示数据已生成：")
            print("  管理员    admin   / admin@2026")
            print("  项目经理  pm      / peipao@2026")
            print("  教练      coach1  / peipao@2026")
            print("  保司内勤  insurer / peipao@2026")
            print("  学员      s001    / peipao@2026")


if __name__ == "__main__":
    main()
