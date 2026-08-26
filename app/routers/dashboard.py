"""看板：四种视图（§07 权限矩阵）。

学员看自己；教练看所辖学员；项目经理与保司内勤看全体（内勤只读）。
所有数字都来自 ScoreSnapshot，不在页面上现算——保证看板与报告口径一致。
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import assert_can_see_student, get_current_user, scope_students, visible_student_ids
from app.models import (
    AlertLog, Customer, CustomerType, Light, PolicyAttribution, Role, ScoreSnapshot,
    Student, StudentStatus, User,
)
from app.services.funnel import funnel_counts
from app.services.scoring import current_week, week_bounds
from app.templating import render

router = APIRouter()

DIMENSIONS = [
    ("d1_activity", "① 活动量"),
    ("d2_progress", "② 客户推进"),
    ("d3_compliance", "③ 学习履约"),
    ("d4_output", "④ 方案产出"),
    ("d5_result", "⑤ 业绩结果"),
]


@router.get("/")
def home(
    request: Request,
    week: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    week_no = week or current_week()
    if user.role == Role.STUDENT:
        return _student_view(request, user, db, week_no)
    return _staff_view(request, user, db, week_no)


def _student_view(request: Request, user: User, db: Session, week_no: int):
    student = db.scalar(select(Student).where(Student.user_id == user.id))
    if not student:
        return render(request, "error.html", {"user": user, "message": "当前账号未绑定学员档案"})

    snap = db.scalar(
        select(ScoreSnapshot).where(
            and_(ScoreSnapshot.student_id == student.id, ScoreSnapshot.week_no == week_no)
        )
    )
    history = list(
        db.scalars(
            select(ScoreSnapshot)
            .where(ScoreSnapshot.student_id == student.id)
            .order_by(ScoreSnapshot.week_no)
        )
    )
    customers = list(db.scalars(select(Customer).where(Customer.student_id == student.id)))
    premium = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            and_(PolicyAttribution.student_id == student.id,
                 PolicyAttribution.attributed.is_(True))
        )
    ) or 0.0

    return render(
        request,
        "dashboard_student.html",
        {
            "user": user, "student": student, "snap": snap, "history": history,
            "week_no": week_no, "dimensions": DIMENSIONS,
            "detail": json.loads(snap.detail) if snap and snap.detail else {},
            "orphan_funnel": funnel_counts(customers, CustomerType.ORPHAN),
            "own_funnel": funnel_counts(customers, CustomerType.OWN),
            "customer_total": len(customers),
            "key_customers": [c for c in customers if c.is_key],
            "premium": premium,
            "week_start": week_bounds(week_no)[0], "week_end": week_bounds(week_no)[1],
        },
    )


def _staff_view(request: Request, user: User, db: Session, week_no: int):
    students = scope_students(db, user)
    ids = [s.id for s in students]

    snaps = {
        s.student_id: s
        for s in db.scalars(
            select(ScoreSnapshot).where(
                and_(ScoreSnapshot.week_no == week_no,
                     ScoreSnapshot.student_id.in_(ids or [-1]))
            )
        )
    }

    rows = []
    for s in students:
        snap = snaps.get(s.id)
        d = json.loads(snap.detail) if snap and snap.detail else {}
        rows.append(
            {
                "student": s, "snap": snap,
                "submitted": d.get("d1", {}).get("submitted", False),
                "reach": d.get("d1", {}).get("reach", 0),
                "meeting": d.get("d1", {}).get("meeting", 0),
                "reason": d.get("reason", ""),
                "total": snap.total if snap else 0.0,
                "light": snap.light if snap else None,
            }
        )
    rows.sort(key=lambda r: r["total"], reverse=True)

    customers = list(
        db.scalars(select(Customer).where(Customer.student_id.in_(ids or [-1])))
    )
    premium = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            and_(PolicyAttribution.student_id.in_(ids or [-1]),
                 PolicyAttribution.attributed.is_(True))
        )
    ) or 0.0

    alerts = list(
        db.scalars(
            select(AlertLog)
            .where(and_(AlertLog.week_no == week_no, AlertLog.student_id.in_(ids or [-1])))
            .order_by(AlertLog.light.desc())
        )
    )
    names = {s.id: s.name for s in students}

    return render(
        request,
        "dashboard_staff.html",
        {
            "user": user, "rows": rows, "week_no": week_no, "dimensions": DIMENSIONS,
            "orphan_funnel": funnel_counts(customers, CustomerType.ORPHAN),
            "own_funnel": funnel_counts(customers, CustomerType.OWN),
            "totals": {
                "students": len(students),
                "active": sum(1 for s in students if s.status == StudentStatus.ACTIVE),
                "green": sum(1 for r in rows if r["light"] == Light.GREEN),
                "yellow": sum(1 for r in rows if r["light"] == Light.YELLOW),
                "red": sum(1 for r in rows if r["light"] == Light.RED),
                "unsubmitted": sum(1 for r in rows if not r["submitted"]),
                "customers": len(customers),
                "premium": premium,
                "avg": round(sum(r["total"] for r in rows) / len(rows), 1) if rows else 0.0,
            },
            "alerts": alerts, "names": names,
            "week_start": week_bounds(week_no)[0], "week_end": week_bounds(week_no)[1],
            "readonly": user.role == Role.INSURER,
        },
    )


@router.get("/students/{student_id}")
def student_detail(
    student_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    assert_can_see_student(db, user, student_id)
    student = db.get(Student, student_id)
    if not student:
        return render(request, "error.html", {"user": user, "message": "学员不存在"})

    history = list(
        db.scalars(
            select(ScoreSnapshot)
            .where(ScoreSnapshot.student_id == student_id)
            .order_by(ScoreSnapshot.week_no)
        )
    )
    customers = list(db.scalars(select(Customer).where(Customer.student_id == student_id)))
    alerts = list(
        db.scalars(
            select(AlertLog)
            .where(AlertLog.student_id == student_id)
            .order_by(AlertLog.week_no.desc())
        )
    )
    premium = db.scalar(
        select(func.coalesce(func.sum(PolicyAttribution.premium), 0.0)).where(
            and_(PolicyAttribution.student_id == student_id,
                 PolicyAttribution.attributed.is_(True))
        )
    ) or 0.0

    return render(
        request,
        "student_detail.html",
        {
            "user": user, "student": student, "history": history, "alerts": alerts,
            "dimensions": DIMENSIONS, "customers": customers, "premium": premium,
            "orphan_funnel": funnel_counts(customers, CustomerType.ORPHAN),
            "own_funnel": funnel_counts(customers, CustomerType.OWN),
            "can_edit": user.role in (Role.MANAGER, Role.ADMIN),
        },
    )
