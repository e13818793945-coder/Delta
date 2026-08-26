"""五维计算与灯态判定（§05）。

设计原则：从行为一路串到结果——只看业绩太晚，只看活动量会失真。
所有阈值与权重来自 ThresholdConfig，可在后台调整。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    AlertLog, CoachBooking, CustomerStageLog, Customer, Deliverable, Light,
    PolicyAttribution, ReviewState, ScoreSnapshot, Student, StudentStatus,
    TrainingEnrollment, TrainingSession, WeeklyReport,
)

# 默认阈值。首次启动时写入 ThresholdConfig，之后以库中值为准。
DEFAULTS: dict[str, tuple[float, str, str]] = {
    "reach_floor": (10, "周触达客户数底线", "activity"),
    "meeting_floor": (3, "周有效面谈数底线", "activity"),
    "w_d1": (0.25, "① 活动量权重", "weight"),
    "w_d2": (0.20, "② 客户推进权重", "weight"),
    "w_d3": (0.20, "③ 学习履约权重", "weight"),
    "w_d4": (0.15, "④ 方案产出权重", "weight"),
    "w_d5": (0.20, "⑤ 业绩结果权重", "weight"),
    "green_line": (80, "绿灯线（加权总分 %）", "light"),
    "yellow_line": (60, "黄灯线（加权总分 %）", "light"),
    "yellow_weeks": (2, "活动量连续未达底线 → 黄灯（周）", "light"),
    "red_weeks": (3, "活动量连续未达底线 → 红灯（周）", "light"),
    "absent_yellow": (2, "辅导前进度连续未提交 → 黄灯（次）", "light"),
    "advance_target": (3, "每周客户推进目标数", "activity"),
    "monthly_output_target": (5, "每月方案产出目标件数", "output"),
}


def ensure_thresholds(db: Session) -> None:
    from app.models import ThresholdConfig

    existing = {c.key for c in db.scalars(select(ThresholdConfig))}
    for key, (value, label, group) in DEFAULTS.items():
        if key not in existing:
            db.add(ThresholdConfig(key=key, value=value, label=label, group=group))
    db.commit()


def thresholds(db: Session) -> dict[str, float]:
    from app.models import ThresholdConfig

    rows = {c.key: c.value for c in db.scalars(select(ThresholdConfig))}
    return {k: rows.get(k, v[0]) for k, (v) in ((k, DEFAULTS[k]) for k in DEFAULTS)}


# ---------------------------------------------------------------- 周次换算
def week_bounds(week_no: int) -> tuple[date, date]:
    start = settings.cohort_start + timedelta(days=(week_no - 1) * 7)
    return start, start + timedelta(days=6)


def week_of(day: date) -> int:
    delta = (day - settings.cohort_start).days
    return max(1, min(12, delta // 7 + 1))


def current_week(today: date | None = None) -> int:
    return week_of(today or date.today())


def month_of_week(week_no: int) -> int:
    """W1-4 → M1，W5-8 → M2，W9-12 → M3。"""
    return min(3, (week_no - 1) // 4 + 1)


@dataclass
class Dimension:
    value: float
    detail: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 五个维度
def d1_activity(db: Session, student_id: int, week_no: int, th: dict) -> Dimension:
    """① 活动量 =（周触达 ÷ 底线 + 周面谈 ÷ 底线）÷ 2，单项封顶 100%。

    未提交周报 = 该周活动量记 0。这条规则让监控闭环有牙齿。
    """
    wr = db.scalar(
        select(WeeklyReport).where(
            and_(WeeklyReport.student_id == student_id, WeeklyReport.week_no == week_no)
        )
    )
    if not wr or not wr.submitted:
        return Dimension(0.0, {"submitted": False, "reach": 0, "meeting": 0})

    reach_ratio = min(wr.reach_count / th["reach_floor"], 1.0) if th["reach_floor"] else 0.0
    meet_ratio = min(wr.meeting_count / th["meeting_floor"], 1.0) if th["meeting_floor"] else 0.0
    value = (reach_ratio + meet_ratio) / 2 * 100
    return Dimension(
        round(value, 1),
        {
            "submitted": True,
            "reach": wr.reach_count,
            "meeting": wr.meeting_count,
            "reach_floor": th["reach_floor"],
            "meeting_floor": th["meeting_floor"],
        },
    )


def d2_progress(db: Session, student_id: int, week_no: int, th: dict) -> Dimension:
    """② 客户推进 = 本周发生阶段跃迁的客户数 ÷ 每周推进目标，封顶 100%。

    区分「见了很多人」和「真的推动了关系」。回退不计入分子。

    口径说明：设计稿原定分母为「名下在跟客户数」，但那会让客户基数大的学员
    结构性拿不到分（名下 68 人、一周推进 2 人只有 2.9%），方向与激励相反。
    改用与「① 活动量」同构的可达成周目标做分母，并把在跟客户数留在明细里备查。
    """
    ws, we = week_bounds(week_no)
    advanced = db.scalar(
        select(func.count(func.distinct(CustomerStageLog.customer_id))).where(
            and_(
                CustomerStageLog.student_id == student_id,
                CustomerStageLog.occurred_on >= ws,
                CustomerStageLog.occurred_on <= we,
                CustomerStageLog.is_regression.is_(False),
            )
        )
    ) or 0
    owned = db.scalar(
        select(func.count(Customer.id)).where(Customer.student_id == student_id)
    ) or 0
    target = th["advance_target"] or 1
    value = min(advanced / target * 100, 100.0)
    return Dimension(
        round(value, 1), {"advanced": advanced, "target": target, "owned": owned}
    )


def d3_compliance(db: Session, student_id: int, week_no: int) -> Dimension:
    """③ 学习履约 = 课前资料 · 签到 · 作业提交 · 辅导前进度提交，四项按时率平均。

    统计口径是「截至本周为止已到期的全部项」，而非仅本周，
    因为培训与辅导是间歇事件，只看本周会大面积无数据。
    """
    _, we = week_bounds(week_no)
    items: list[bool] = []

    enrolls = db.scalars(
        select(TrainingEnrollment)
        .join(TrainingSession, TrainingSession.id == TrainingEnrollment.session_id)
        .where(and_(TrainingEnrollment.student_id == student_id, TrainingSession.held_on <= we))
    ).all()
    for e in enrolls:
        if e.session.material_due and e.session.material_due <= we:
            items.append(e.material_on_time)
        if e.session.held_on <= we:
            items.append(e.checked_in_at is not None)
        if e.session.homework_due and e.session.homework_due <= we:
            items.append(e.homework_on_time)

    bookings = db.scalars(
        select(CoachBooking).where(
            and_(CoachBooking.student_id == student_id, CoachBooking.cancelled_at.is_(None))
        )
    ).all()
    for b in bookings:
        if b.slot and b.slot.start_at.date() <= we:
            items.append(b.prep_ok)

    if not items:
        # 尚无任何到期项时不惩罚学员，给满分并在明细中标注。
        return Dimension(100.0, {"n": 0, "note": "本周之前无到期履约项"})
    value = sum(1 for i in items if i) / len(items) * 100
    return Dimension(round(value, 1), {"n": len(items), "ok": sum(1 for i in items if i)})


def d4_output(db: Session, student_id: int, week_no: int, th: dict) -> Dimension:
    """④ 方案产出 = 当月教练审核通过的三类硬产出 ÷ 月度目标。"""
    month = month_of_week(week_no)
    m_start, _ = week_bounds((month - 1) * 4 + 1)
    _, m_end = week_bounds(min(12, month * 4))
    _, we = week_bounds(week_no)
    m_end = min(m_end, we)

    approved = db.scalar(
        select(func.count(Deliverable.id)).where(
            and_(
                Deliverable.student_id == student_id,
                Deliverable.state == ReviewState.APPROVED,
                Deliverable.submitted_on >= m_start,
                Deliverable.submitted_on <= m_end,
            )
        )
    ) or 0
    target = th["monthly_output_target"] or 1
    value = min(approved / target * 100, 100.0)
    return Dimension(round(value, 1), {"approved": approved, "target": target, "month": month})


def d5_result(db: Session, student_id: int, week_no: int) -> Dimension:
    """⑤ 业绩结果 = 期内归因保费 ÷ 个人开门红目标。

    因 X 公司导出有延迟，本维度不参与实时灯态判定（见 judge_light）。
    """
    _, we = week_bounds(week_no)
    premium = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            and_(
                PolicyAttribution.student_id == student_id,
                PolicyAttribution.attributed.is_(True),
                PolicyAttribution.signed_on >= settings.cohort_start,
                PolicyAttribution.signed_on <= we,
            )
        )
    ) or 0.0
    student = db.get(Student, student_id)
    target = (student.target_premium if student else 0.0) or 0.0
    if target <= 0:
        return Dimension(0.0, {"premium": premium, "target": 0, "note": "未设置个人目标"})
    value = min(premium / target * 100, 100.0)
    return Dimension(round(value, 1), {"premium": round(premium, 2), "target": target})


# ---------------------------------------------------------------- 灯态
def _consecutive_miss(db: Session, student_id: int, week_no: int, limit: int) -> int:
    """回溯统计活动量连续未达底线的周数（含本周）。"""
    n = 0
    for w in range(week_no, 0, -1):
        snap = db.scalar(
            select(ScoreSnapshot).where(
                and_(ScoreSnapshot.student_id == student_id, ScoreSnapshot.week_no == w)
            )
        )
        if w == week_no:
            continue  # 本周由调用方传入实时结果
        if snap and not snap.activity_ok:
            n += 1
        else:
            break
        if n >= limit:
            break
    return n


def _absent_streak(db: Session, student_id: int) -> int:
    """辅导前进度连续未提交的次数。"""
    bookings = db.scalars(
        select(CoachBooking)
        .where(and_(CoachBooking.student_id == student_id, CoachBooking.cancelled_at.is_(None)))
        .order_by(CoachBooking.round_no.desc())
    ).all()
    streak = 0
    for b in bookings:
        if b.slot and b.slot.start_at.date() > date.today():
            continue
        if not b.prep_ok:
            streak += 1
        else:
            break
    return streak


def judge_light(
    db: Session, student_id: int, week_no: int, total: float, activity_ok: bool, th: dict
) -> tuple[Light, str]:
    """灯态判定。传入的 total 是 D1–D4 归一分，不含 ⑤ 业绩结果。

    系统只亮灯并记录，劝退与替补由线下决策。
    """
    reasons: list[str] = []

    miss_streak = _consecutive_miss(db, student_id, week_no, int(th["red_weeks"])) + (
        0 if activity_ok else 1
    )
    absent = _absent_streak(db, student_id)

    if miss_streak >= int(th["red_weeks"]):
        reasons.append(f"活动量连续 {miss_streak} 周未达底线")
        return Light.RED, "；".join(reasons)
    if total < th["yellow_line"]:
        reasons.append(f"过程分 {total:.1f}% 低于红灯线 {th['yellow_line']:.0f}%")
        return Light.RED, "；".join(reasons)

    if miss_streak >= int(th["yellow_weeks"]):
        reasons.append(f"活动量连续 {miss_streak} 周未达底线")
    if absent >= int(th["absent_yellow"]):
        reasons.append(f"辅导前进度连续 {absent} 次未提交")
    if total < th["green_line"]:
        reasons.append(f"过程分 {total:.1f}% 未达绿灯线 {th['green_line']:.0f}%")
    if reasons:
        return Light.YELLOW, "；".join(reasons)

    return Light.GREEN, f"过程分 {total:.1f}%，活动量达标"


# ---------------------------------------------------------------- 跑批入口
def compute_student_week(db: Session, student_id: int, week_no: int, th: dict | None = None) -> ScoreSnapshot:
    th = th or thresholds(db)
    ws, we = week_bounds(week_no)

    d1 = d1_activity(db, student_id, week_no, th)
    d2 = d2_progress(db, student_id, week_no, th)
    d3 = d3_compliance(db, student_id, week_no)
    d4 = d4_output(db, student_id, week_no, th)
    d5 = d5_result(db, student_id, week_no)

    # 对外口径：五维加权总分，写入快照并出现在看板与报告中
    total = round(
        d1.value * th["w_d1"] + d2.value * th["w_d2"] + d3.value * th["w_d3"]
        + d4.value * th["w_d4"] + d5.value * th["w_d5"],
        1,
    )

    # 灯态口径：⑤ 业绩结果依赖 X 公司周度导出，开营初期必然为 0，
    # 若计入会让全员早期必红。按设计将其排除，并把 D1–D4 归一到 100。
    judge_weight = th["w_d1"] + th["w_d2"] + th["w_d3"] + th["w_d4"]
    judge_total = round(
        (d1.value * th["w_d1"] + d2.value * th["w_d2"]
         + d3.value * th["w_d3"] + d4.value * th["w_d4"]) / judge_weight,
        1,
    ) if judge_weight > 0 else 0.0

    activity_ok = (
        d1.detail.get("submitted", False)
        and d1.detail.get("reach", 0) >= th["reach_floor"]
        and d1.detail.get("meeting", 0) >= th["meeting_floor"]
    )
    light, reason = judge_light(db, student_id, week_no, judge_total, activity_ok, th)

    snap = db.scalar(
        select(ScoreSnapshot).where(
            and_(ScoreSnapshot.student_id == student_id, ScoreSnapshot.week_no == week_no)
        )
    )
    if not snap:
        snap = ScoreSnapshot(student_id=student_id, week_no=week_no)
        db.add(snap)

    snap.week_start, snap.week_end = ws, we
    snap.d1_activity, snap.d2_progress = d1.value, d2.value
    snap.d3_compliance, snap.d4_output, snap.d5_result = d3.value, d4.value, d5.value
    snap.total, snap.activity_ok, snap.light = total, activity_ok, light
    snap.detail = json.dumps(
        {"d1": d1.detail, "d2": d2.detail, "d3": d3.detail, "d4": d4.detail,
         "d5": d5.detail, "reason": reason,
         "total": total, "judge_total": judge_total},
        ensure_ascii=False,
    )

    db.flush()
    _record_alert(db, student_id, week_no, light, reason)
    return snap


def _record_alert(db: Session, student_id: int, week_no: int, light: Light, reason: str) -> None:
    if light == Light.GREEN:
        return
    exists = db.scalar(
        select(AlertLog).where(
            and_(AlertLog.student_id == student_id, AlertLog.week_no == week_no,
                 AlertLog.light == light)
        )
    )
    if not exists:
        db.add(AlertLog(student_id=student_id, week_no=week_no, light=light, reason=reason))


def run_weekly_batch(db: Session, week_no: int | None = None) -> list[ScoreSnapshot]:
    """每周六 02:00 的跑批入口。已退出的学员不再计算。"""
    week_no = week_no or current_week()
    th = thresholds(db)
    students = db.scalars(
        select(Student).where(Student.status != StudentStatus.EXITED)
    ).all()
    snaps = [compute_student_week(db, s.id, week_no, th) for s in students]
    db.commit()
    return snaps
