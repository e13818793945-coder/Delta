"""报告中心：生成、查看、下载（§08）。

保司内勤只读，但可下载——这是 §01 决策「只读看板 + 下载报告」。
"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user, require_manager, visible_student_ids
from app.models import GeneratedReport, ReportKind, Role, Student, User
from app.services import reports as svc
from app.services.scoring import current_week
from app.templating import render

router = APIRouter(prefix="/reports")

KIND_LABEL = {
    ReportKind.WEEKLY: "周报播报",
    ReportKind.MONTHLY: "月报",
    ReportKind.MILESTONE: "里程碑检视",
    ReportKind.PERSONAL: "个人复盘",
    ReportKind.FINAL: "结营总报告",
}


@router.get("")
def report_list(
    request: Request,
    kind: str = "",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = select(GeneratedReport)
    if kind:
        try:
            stmt = stmt.where(GeneratedReport.kind == ReportKind(kind))
        except ValueError:
            raise HTTPException(400, "未知的报告类型")

    # 学员只能看到自己的复盘报告
    if user.role == Role.STUDENT:
        ids = visible_student_ids(db, user)
        stmt = stmt.where(GeneratedReport.student_id.in_(ids or [-1]))

    rows = list(db.scalars(stmt.order_by(GeneratedReport.created_at.desc())))
    students = {s.id: s for s in db.scalars(select(Student))}
    return render(
        request, "report_list.html",
        {"user": user, "rows": rows, "labels": KIND_LABEL, "kind": kind, "students": students,
         "can_generate": user.role in (Role.MANAGER, Role.ADMIN),
         "week_no": current_week(), "all_students": list(students.values())},
    )


@router.get("/{report_id}")
def report_detail(
    report_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    report = _fetch(db, user, report_id)
    return render(request, "report_detail.html",
                  {"user": user, "report": report, "labels": KIND_LABEL})


@router.get("/{report_id}/download")
def download(
    report_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    report = _fetch(db, user, report_id)
    from urllib.parse import quote

    filename = quote(f"{report.period_label}-{report.title}.txt".replace("/", "-"))
    return PlainTextResponse(
        report.body_md,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post("/generate")
def generate(
    kind: str = Form(...),
    week_no: int = Form(0),
    month: int = Form(0),
    seq: int = Form(0),
    student_id: int = Form(0),
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    if kind == "weekly":
        report = svc.weekly_broadcast(db, week_no or current_week(), user.id)
    elif kind == "monthly":
        if month not in (1, 2, 3):
            raise HTTPException(400, "月份为 1–3")
        report = svc.monthly_report(db, month, user.id)
    elif kind == "milestone":
        if seq not in svc.MILESTONES:
            raise HTTPException(400, "里程碑序号为 1–3")
        report = svc.milestone_report(db, seq, user.id)
    elif kind == "personal":
        student = db.get(Student, student_id)
        if not student:
            raise HTTPException(400, "请选择学员")
        report = svc.personal_report(db, student, user.id)
    elif kind == "personal_all":
        last = None
        for s in db.scalars(select(Student)):
            last = svc.personal_report(db, s, user.id)
        if not last:
            raise HTTPException(400, "没有学员可生成")
        return RedirectResponse("/reports?kind=personal", status_code=303)
    elif kind == "final":
        report = svc.final_report(db, user.id)
    else:
        raise HTTPException(400, "未知的报告类型")

    return RedirectResponse(f"/reports/{report.id}", status_code=303)


def _fetch(db: Session, user: User, report_id: int) -> GeneratedReport:
    report = db.get(GeneratedReport, report_id)
    if not report:
        raise HTTPException(404, "报告不存在")
    if user.role == Role.STUDENT:
        ids = visible_student_ids(db, user)
        if report.student_id not in (ids or []):
            raise HTTPException(403, "无权查看该报告")
    return report
