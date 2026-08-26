"""报告生成（§08 的 4 类 5 种模板）。

产出 body_md 是可直接复制到微信群的播报文本——
§01 决策为「微信群保持现状，系统只发短信/邮件提醒」，
所以系统不推群，但要让主理人一键复制。
"""
from __future__ import annotations

import json
from datetime import date

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    CoachBooking, Customer, CustomerType, Deliverable, GeneratedReport, Light,
    PolicyAttribution, ReportKind, ReviewState, Salon, SalonInvite, ScoreSnapshot,
    Student, StudentStatus, TrainingEnrollment,
)
from app.services.funnel import funnel_counts
from app.services.scoring import month_of_week, week_bounds

LIGHT_ICON = {Light.GREEN: "🟢", Light.YELLOW: "🟡", Light.RED: "🔴"}
LIGHT_NAME = {Light.GREEN: "绿灯", Light.YELLOW: "黄灯", Light.RED: "红灯"}


def _active_students(db: Session) -> list[Student]:
    return list(
        db.scalars(
            select(Student).where(Student.status != StudentStatus.EXITED).order_by(Student.code)
        )
    )


def _snap(db: Session, student_id: int, week_no: int) -> ScoreSnapshot | None:
    return db.scalar(
        select(ScoreSnapshot).where(
            and_(ScoreSnapshot.student_id == student_id, ScoreSnapshot.week_no == week_no)
        )
    )


# ---------------------------------------------------------------- 周报播报
def weekly_broadcast(db: Session, week_no: int, operator_id: int | None = None) -> GeneratedReport:
    students = _active_students(db)
    ws, we = week_bounds(week_no)

    rows = []
    for s in students:
        snap = _snap(db, s.id, week_no)
        rows.append(
            {
                "code": s.code, "name": s.name,
                "total": snap.total if snap else 0.0,
                "reach": json.loads(snap.detail or "{}").get("d1", {}).get("reach", 0) if snap else 0,
                "meeting": json.loads(snap.detail or "{}").get("d1", {}).get("meeting", 0) if snap else 0,
                "light": snap.light if snap else Light.RED,
                "submitted": json.loads(snap.detail or "{}").get("d1", {}).get("submitted", False) if snap else False,
            }
        )
    rows.sort(key=lambda r: r["total"], reverse=True)

    new_premium = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            and_(
                PolicyAttribution.attributed.is_(True),
                PolicyAttribution.signed_on >= ws,
                PolicyAttribution.signed_on <= we,
            )
        )
    ) or 0.0
    new_count = db.scalar(
        select(func.count(PolicyAttribution.id)).where(
            and_(
                PolicyAttribution.attributed.is_(True),
                PolicyAttribution.signed_on >= ws,
                PolicyAttribution.signed_on <= we,
            )
        )
    ) or 0

    yellow = [r for r in rows if r["light"] == Light.YELLOW]
    red = [r for r in rows if r["light"] == Light.RED]
    unsubmitted = [r for r in rows if not r["submitted"]]

    lines = [
        f"【{settings.cohort_name}】第 {week_no} 周数据播报",
        f"周期 {ws:%m/%d}–{we:%m/%d}｜在营 {len(students)} 人",
        "",
        "▍本周达成排行（五维加权）",
    ]
    for i, r in enumerate(rows[:10], start=1):
        lines.append(
            f"{i:>2}. {LIGHT_ICON[r['light']]} {r['name']}　{r['total']:.1f}%"
            f"　触达 {r['reach']}／面谈 {r['meeting']}"
        )
    if len(rows) > 10:
        lines.append(f"　　…… 其余 {len(rows) - 10} 人见平台看板")

    lines += ["", f"▍本周新增归因业绩：{new_count} 件／{new_premium:,.0f} 元"]

    if unsubmitted:
        lines += ["", f"▍未提交周报（活动量记 0）：{len(unsubmitted)} 人",
                  "　" + "、".join(r["name"] for r in unsubmitted)]
    if yellow:
        lines += ["", f"▍🟡 黄灯提醒 {len(yellow)} 人：" + "、".join(r["name"] for r in yellow)]
    if red:
        lines += [f"▍🔴 红灯需决策 {len(red)} 人：" + "、".join(r["name"] for r in red),
                  "　（系统只亮灯，劝退与替补由项目组线下决策）"]
    if not yellow and not red:
        lines += ["", "▍全员绿灯，本周节奏稳定 👏"]

    return _persist(
        db, ReportKind.WEEKLY, f"第 {week_no} 周数据播报", f"W{week_no}",
        {"week_no": week_no, "rows": [{**r, "light": r["light"].value} for r in rows],
         "new_premium": new_premium, "new_count": new_count},
        "\n".join(lines), operator_id,
    )


# ---------------------------------------------------------------- 月报
def monthly_report(db: Session, month: int, operator_id: int | None = None) -> GeneratedReport:
    students = _active_students(db)
    weeks = [w for w in range(1, 13) if month_of_week(w) == month]
    ms, _ = week_bounds(weeks[0])
    _, me = week_bounds(weeks[-1])

    titles = {1: "打地基：建联 + 分层 + 锁定重点", 2: "练内功：KYC 衔接保单架构设计",
              3: "冲结果：借力公司活动平台做客户转化"}

    per_student = []
    for s in students:
        snaps = [_snap(db, s.id, w) for w in weeks]
        got = [x for x in snaps if x]
        avg = sum(x.total for x in got) / len(got) if got else 0.0
        approved = db.scalar(
            select(func.count(Deliverable.id)).where(
                and_(Deliverable.student_id == s.id, Deliverable.state == ReviewState.APPROVED,
                     Deliverable.submitted_on >= ms, Deliverable.submitted_on <= me)
            )
        ) or 0
        premium = db.scalar(
            select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
                and_(PolicyAttribution.student_id == s.id, PolicyAttribution.attributed.is_(True),
                     PolicyAttribution.signed_on >= ms, PolicyAttribution.signed_on <= me)
            )
        ) or 0.0
        per_student.append({"code": s.code, "name": s.name, "avg": round(avg, 1),
                            "approved": approved, "premium": premium})
    per_student.sort(key=lambda r: r["avg"], reverse=True)

    customers = list(db.scalars(select(Customer)))
    orphan = funnel_counts(customers, CustomerType.ORPHAN)
    own = funnel_counts(customers, CustomerType.OWN)

    lines = [
        f"【{settings.cohort_name}】第 {month} 月月报",
        f"{titles.get(month, '')}｜{ms:%m/%d}–{me:%m/%d}",
        "",
        "▍月度作战地图",
        f"　在营学员 {len(students)} 人｜月均五维 "
        f"{sum(r['avg'] for r in per_student) / len(per_student) if per_student else 0:.1f}%",
        f"　审核通过产出物 {sum(r['approved'] for r in per_student)} 件"
        f"｜归因保费 {sum(r['premium'] for r in per_student):,.0f} 元",
        "",
        "▍孤儿单漏斗",
    ]
    lines += [f"　{r['label']}：在阶段 {r['count']} 人／累计到达 {r['reached']}（{r['rate']}%）"
              for r in orphan]
    lines += ["", "▍自有客户漏斗"]
    lines += [f"　{r['label']}：在阶段 {r['count']} 人／累计到达 {r['reached']}（{r['rate']}%）"
              for r in own]

    lines += ["", "▍学员月度表现"]
    for i, r in enumerate(per_student, start=1):
        lines.append(f"{i:>2}. {r['name']}　五维 {r['avg']}%　产出 {r['approved']} 件　"
                     f"保费 {r['premium']:,.0f}")

    return _persist(
        db, ReportKind.MONTHLY, f"第 {month} 月月报", f"M{month}",
        {"month": month, "students": per_student, "orphan": orphan, "own": own},
        "\n".join(lines), operator_id,
    )


# ---------------------------------------------------------------- 里程碑
MILESTONES = {
    1: ("中期检视", 4, "结合前期培训与盘客检视纠偏"),
    2: ("提效冲刺", 8, "针对性强化提升与增效"),
    3: ("结营总结", 12, "成果验收与优秀表彰"),
}


def milestone_report(db: Session, seq: int, operator_id: int | None = None) -> GeneratedReport:
    name, week_no, purpose = MILESTONES[seq]
    students = _active_students(db)
    snaps = [x for x in (_snap(db, s.id, week_no) for s in students) if x]

    greens = sum(1 for x in snaps if x.light == Light.GREEN)
    yellows = sum(1 for x in snaps if x.light == Light.YELLOW)
    reds = sum(1 for x in snaps if x.light == Light.RED)
    avg = sum(x.total for x in snaps) / len(snaps) if snaps else 0.0

    salons = list(db.scalars(select(Salon).where(Salon.held_on <= date.today())))
    salon_lines = []
    for sa in salons:
        invited = len(sa.invites)
        attended = sum(1 for i in sa.invites if i.attended)
        closed = sum(1 for i in sa.invites if i.followup_result == "closed")
        salon_lines.append(
            f"　沙龙{sa.seq}《{sa.title}》：邀约 {invited}／到场 {attended}"
            f"（{attended / invited * 100 if invited else 0:.0f}%）／成交 {closed}"
        )

    lines = [
        f"【{settings.cohort_name}】里程碑检视 · {name}",
        f"检视基准：第 {week_no} 周｜{purpose}",
        "",
        "▍整体健康度",
        f"　在营 {len(students)} 人｜五维均值 {avg:.1f}%",
        f"　🟢 {greens} 人　🟡 {yellows} 人　🔴 {reds} 人",
        "",
        "▍沙龙转化",
    ]
    lines += salon_lines or ["　尚未举办"]

    lines += ["", "▍纠偏结论"]
    if reds:
        lines.append(f"　{reds} 人处于红灯，需项目组线下逐一面谈，确认继续或替补")
    if yellows:
        lines.append(f"　{yellows} 人黄灯，教练本周内追加一次一对一纠偏")
    if avg < 70:
        lines.append(f"　五维均值 {avg:.1f}% 偏低，建议复核活动量底线是否设置过高")
    if not reds and not yellows:
        lines.append("　全员达标，维持当前节奏")

    return _persist(
        db, ReportKind.MILESTONE, f"里程碑检视 · {name}", f"MS{seq}",
        {"seq": seq, "week_no": week_no, "green": greens, "yellow": yellows,
         "red": reds, "avg": round(avg, 1)},
        "\n".join(lines), operator_id,
    )


# ---------------------------------------------------------------- 个人复盘
def personal_report(db: Session, student: Student, operator_id: int | None = None) -> GeneratedReport:
    """开营基线 vs 结营结果对比。基线缺失时明确标注，不静默用 0 充数。"""
    snaps = list(
        db.scalars(
            select(ScoreSnapshot)
            .where(ScoreSnapshot.student_id == student.id)
            .order_by(ScoreSnapshot.week_no)
        )
    )
    base = student.baseline
    customers = list(db.scalars(select(Customer).where(Customer.student_id == student.id)))

    premium = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            and_(PolicyAttribution.student_id == student.id, PolicyAttribution.attributed.is_(True))
        )
    ) or 0.0
    policies = db.scalar(
        select(func.count(PolicyAttribution.id)).where(
            and_(PolicyAttribution.student_id == student.id, PolicyAttribution.attributed.is_(True))
        )
    ) or 0

    dims = {
        "① 活动量": sum(s.d1_activity for s in snaps) / len(snaps) if snaps else 0,
        "② 客户推进": sum(s.d2_progress for s in snaps) / len(snaps) if snaps else 0,
        "③ 学习履约": sum(s.d3_compliance for s in snaps) / len(snaps) if snaps else 0,
        "④ 方案产出": sum(s.d4_output for s in snaps) / len(snaps) if snaps else 0,
        "⑤ 业绩结果": snaps[-1].d5_result if snaps else 0,
    }

    lines = [
        f"【{settings.cohort_name}】个人复盘报告",
        f"学员：{student.name}（{student.code}）｜{student.branch or '—'}",
        "",
        "▍开营基线 vs 结营结果",
    ]
    if base:
        months = 3
        avg_month_premium = premium / months
        growth = (
            (avg_month_premium / base.prior6m_premium - 1) * 100
            if base.prior6m_premium > 0 else None
        )
        lines += [
            f"　客户总数：{base.customer_total} → {len(customers)}",
            f"　A 类客户：{base.tier_a} → {sum(1 for c in customers if c.tier and c.tier.value == 'A')}",
            f"　月均保费：{base.prior6m_premium:,.0f} → {avg_month_premium:,.0f}",
            f"　同比增长：{growth:+.0f}%" if growth is not None else "　同比增长：基线保费为 0，无法计算",
        ]
    else:
        lines.append("　⚠️ 未采集开营基线快照，无法生成对照。（基线只能在开营当天采集，事后无法补录）")

    lines += ["", "▍五维能力雷达（期内均值）"]
    for k, v in dims.items():
        bar = "█" * int(v / 10) + "░" * (10 - int(v / 10))
        lines.append(f"　{k}　{bar} {v:.1f}%")

    lines += [
        "", "▍客户漏斗轨迹",
        f"　孤儿单 {sum(1 for c in customers if c.ctype == CustomerType.ORPHAN)} 人"
        f"／自有客户 {sum(1 for c in customers if c.ctype == CustomerType.OWN)} 人",
        f"　成交客户 {sum(1 for c in customers if c.stage == 'closed')} 人",
        f"　累计归因：{policies} 件／{premium:,.0f} 元",
        "", "▍过程履约",
        f"　周报提交 {sum(1 for s in snaps if json.loads(s.detail or '{}').get('d1', {}).get('submitted'))}／{len(snaps)} 周",
        f"　辅导出席 {db.scalar(select(func.count(CoachBooking.id)).where(and_(CoachBooking.student_id == student.id, CoachBooking.attended.is_(True)))) or 0}／6 次",
        f"　培训签到 {db.scalar(select(func.count(TrainingEnrollment.id)).where(and_(TrainingEnrollment.student_id == student.id, TrainingEnrollment.checked_in_at.isnot(None)))) or 0}／3 场",
    ]

    return _persist(
        db, ReportKind.PERSONAL, f"{student.name} · 个人复盘报告", "结营",
        {"student": student.code, "dims": {k: round(v, 1) for k, v in dims.items()},
         "premium": premium, "policies": policies, "has_baseline": base is not None},
        "\n".join(lines), operator_id, student_id=student.id,
    )


# ---------------------------------------------------------------- 结营总报告
def final_report(db: Session, operator_id: int | None = None) -> GeneratedReport:
    students = _active_students(db)
    exited = db.scalar(
        select(func.count(Student.id)).where(Student.status == StudentStatus.EXITED)
    ) or 0

    premium = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            PolicyAttribution.attributed.is_(True)
        )
    ) or 0.0
    fyc = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.fyc), 0.0)).where(
            PolicyAttribution.attributed.is_(True)
        )
    ) or 0.0
    unattributed = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            PolicyAttribution.attributed.is_(False)
        )
    ) or 0.0

    ranking = []
    for s in students:
        snaps = list(db.scalars(select(ScoreSnapshot).where(ScoreSnapshot.student_id == s.id)))
        avg = sum(x.total for x in snaps) / len(snaps) if snaps else 0.0
        p = db.scalar(
            select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
                and_(PolicyAttribution.student_id == s.id, PolicyAttribution.attributed.is_(True))
            )
        ) or 0.0
        base = s.baseline
        growth = None
        if base and base.prior6m_premium > 0:
            growth = (p / 3 / base.prior6m_premium - 1) * 100
        ranking.append({"name": s.name, "code": s.code, "avg": round(avg, 1),
                        "premium": p, "growth": growth})
    ranking.sort(key=lambda r: (r["premium"], r["avg"]), reverse=True)

    growths = [r["growth"] for r in ranking if r["growth"] is not None]
    avg_growth = sum(growths) / len(growths) if growths else None
    grew = sum(1 for g in growths if g > 0)

    lines = [
        f"【{settings.cohort_name}】结营总报告",
        f"周期 {settings.cohort_start:%Y/%m/%d}–{settings.cohort_end:%Y/%m/%d}",
        "",
        "▍整体达成",
        f"　结营在营 {len(students)} 人｜期中退出 {exited} 人",
        f"　归因保费合计 {premium:,.0f} 元｜FYC 合计 {fyc:,.0f} 元",
        f"　人均保费 {premium / len(students) if students else 0:,.0f} 元"
        f"｜人均 FYC {fyc / len(students) if students else 0:,.0f} 元",
    ]
    if avg_growth is not None:
        lines += [
            f"　人均业绩同比增长 {avg_growth:+.0f}%",
            f"　业绩增长营员占比 {grew / len(growths) * 100:.0f}%（{grew}/{len(growths)} 人）",
        ]
    else:
        lines.append("　⚠️ 缺少开营基线，无法计算同比增长")

    if unattributed:
        lines += ["", f"▍机构侧业绩（非学员邀约，不计入个人）：{unattributed:,.0f} 元"]

    lines += ["", "▍优秀营员评选依据（按归因保费 + 五维均值）"]
    for i, r in enumerate(ranking[:5], start=1):
        g = f"　增长 {r['growth']:+.0f}%" if r["growth"] is not None else ""
        lines.append(f"{i}. {r['name']}　保费 {r['premium']:,.0f}　五维 {r['avg']}%{g}")

    lines += [
        "", "▍复制建议",
        "　1. 本期沉淀的话术、方案与优秀案例可直接复用于下一期",
        "　2. 复制到 100 人前需完成期次模板化改造（一期未做，属二期范围）",
        "　3. 活动量底线与五维权重建议依据本期实际分布重新标定",
    ]

    return _persist(
        db, ReportKind.FINAL, "结营总报告", "结营",
        {"students": len(students), "exited": exited, "premium": premium, "fyc": fyc,
         "avg_growth": avg_growth, "ranking": ranking},
        "\n".join(lines), operator_id,
    )


def _persist(
    db: Session, kind: ReportKind, title: str, period: str,
    payload: dict, body: str, operator_id: int | None, student_id: int | None = None,
) -> GeneratedReport:
    report = GeneratedReport(
        kind=kind, title=title, period_label=period, student_id=student_id,
        payload=json.dumps(payload, ensure_ascii=False, default=str),
        body_md=body, generated_by=operator_id,
    )
    db.add(report)
    db.commit()
    return report
