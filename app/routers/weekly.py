"""周报提交（P0 心跳）。

学员每周提交一次；未提交 = 该周活动量记 0。
提交后立即重算当周五维，让学员马上看到自己的灯态，而不是等到周六跑批。
"""
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import current_student, get_current_user, require_student
from app.models import ActivityDetail, Customer, User, WeeklyReport, utcnow
from app.services.scoring import compute_student_week, current_week, week_bounds
from app.templating import render

router = APIRouter(prefix="/weekly")


@router.get("")
def weekly_list(
    request: Request,
    user: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    student = current_student(db, user)
    reports = {
        r.week_no: r
        for r in db.scalars(select(WeeklyReport).where(WeeklyReport.student_id == student.id))
    }
    now = current_week()
    weeks = []
    for w in range(1, 13):
        ws, we = week_bounds(w)
        r = reports.get(w)
        weeks.append(
            {
                "week_no": w, "start": ws, "end": we, "report": r,
                "deadline": ws + timedelta(days=4),
                "state": _state(r, w, now),
                "editable": w <= now,
            }
        )
    return render(request, "weekly_list.html",
                  {"user": user, "student": student, "weeks": weeks, "now": now})


def _state(report: WeeklyReport | None, week_no: int, now: int) -> str:
    if report and report.submitted:
        return "late" if report.is_late else "ok"
    if week_no < now:
        return "missed"
    if week_no == now:
        return "open"
    return "future"


@router.get("/{week_no}")
def weekly_form(
    week_no: int,
    request: Request,
    user: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    student = current_student(db, user)
    if not 1 <= week_no <= 12:
        raise HTTPException(404, "周次超出范围")
    if week_no > current_week():
        raise HTTPException(400, "该周尚未开始")

    ws, we = week_bounds(week_no)
    report = db.scalar(
        select(WeeklyReport).where(
            and_(WeeklyReport.student_id == student.id, WeeklyReport.week_no == week_no)
        )
    )
    details = (
        list(db.scalars(select(ActivityDetail).where(ActivityDetail.weekly_report_id == report.id)))
        if report else []
    )
    customers = list(
        db.scalars(select(Customer).where(Customer.student_id == student.id).order_by(Customer.code))
    )
    return render(
        request, "weekly_form.html",
        {"user": user, "student": student, "week_no": week_no, "start": ws, "end": we,
         "report": report, "details": details, "customers": customers},
    )


@router.post("/{week_no}")
def weekly_submit(
    week_no: int,
    request: Request,
    reach_count: int = Form(0),
    meeting_count: int = Form(0),
    highlight: str = Form(""),
    blocker: str = Form(""),
    user: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    student = current_student(db, user)
    if not 1 <= week_no <= 12 or week_no > current_week():
        raise HTTPException(400, "周次不可提交")
    if reach_count < 0 or meeting_count < 0:
        raise HTTPException(400, "数量不能为负")
    if meeting_count > reach_count:
        raise HTTPException(400, "面谈数不应大于触达数——面谈也是一次触达")

    ws, we = week_bounds(week_no)
    report = db.scalar(
        select(WeeklyReport).where(
            and_(WeeklyReport.student_id == student.id, WeeklyReport.week_no == week_no)
        )
    )
    if not report:
        report = WeeklyReport(student_id=student.id, week_no=week_no, week_start=ws, week_end=we)
        db.add(report)

    report.reach_count = reach_count
    report.meeting_count = meeting_count
    report.highlight = highlight.strip() or None
    report.blocker = blocker.strip() or None
    if not report.submitted_at:
        report.submitted_at = utcnow()
        # 截止为该周第 5 天 24:00；此后提交计为迟交，但仍然计分。
        report.is_late = date.today() > ws + timedelta(days=4)
    db.flush()

    compute_student_week(db, student.id, week_no)
    db.commit()
    return RedirectResponse(f"/weekly/{week_no}?saved=1", status_code=303)


@router.post("/{week_no}/activity")
def add_activity(
    week_no: int,
    customer_id: int = Form(...),
    action: str = Form(...),
    occurred_on: str = Form(...),
    summary: str = Form(""),
    user: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    """逐客户活动明细，用于核验触达与面谈的真实性。"""
    student = current_student(db, user)
    report = db.scalar(
        select(WeeklyReport).where(
            and_(WeeklyReport.student_id == student.id, WeeklyReport.week_no == week_no)
        )
    )
    if not report:
        raise HTTPException(400, "请先保存本周周报，再补充活动明细")

    customer = db.get(Customer, customer_id)
    if not customer or customer.student_id != student.id:
        raise HTTPException(403, "该客户不在你的名下")
    if action not in ("reach", "meeting", "plan", "invite"):
        raise HTTPException(400, "未知的活动类型")

    try:
        day = datetime.strptime(occurred_on, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "日期格式应为 YYYY-MM-DD")
    if not (report.week_start <= day <= report.week_end):
        raise HTTPException(400, "活动日期不在本周范围内")

    db.add(
        ActivityDetail(
            weekly_report_id=report.id, customer_id=customer_id, action=action,
            occurred_on=day, summary=summary.strip() or None,
        )
    )
    db.commit()
    return RedirectResponse(f"/weekly/{week_no}", status_code=303)
