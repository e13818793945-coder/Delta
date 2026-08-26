"""管理后台：数据导入、阈值配置、学员状态、日历、跑批。

保司内勤为只读角色，导入动作落在项目经理身上（遗留问题 1）。
"""
from datetime import date, datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import require_admin, require_manager
from app.models import (
    CalendarEntry, NotificationLog, PerfImportBatch, PolicyAttribution, Student,
    StudentBaseline, StudentStatus, StudentStatusLog, ThresholdConfig, User, utcnow,
)
from app.services import importer
from app.services.notify import build_calendar, due_entries, run_daily_reminders
from app.services.scoring import current_week, run_weekly_batch, thresholds
from app.templating import render

router = APIRouter(prefix="/admin")


@router.get("")
def admin_home(request: Request, user: User = Depends(require_manager), db: Session = Depends(get_db)):
    batches = list(
        db.scalars(select(PerfImportBatch).order_by(PerfImportBatch.created_at.desc()).limit(10))
    )
    entries = due_entries(db)
    notifications = list(
        db.scalars(select(NotificationLog).order_by(NotificationLog.created_at.desc()).limit(20))
    )
    return render(
        request, "admin_home.html",
        {"user": user, "batches": batches, "due_entries": entries,
         "notifications": notifications, "week_no": current_week(),
         "calendar_total": db.scalar(select(ThresholdConfig.id).limit(1)) is not None},
    )


# ---------------------------------------------------------------- 导入
@router.get("/import")
def import_page(request: Request, user: User = Depends(require_manager), db: Session = Depends(get_db)):
    students = list(db.scalars(select(Student).order_by(Student.code)))
    return render(request, "admin_import.html",
                  {"user": user, "students": students, "result": None, "kind": None})


@router.post("/import/students")
async def import_students(
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    return await _run_import(
        request, db, user, file, "students",
        lambda rows: importer.import_students(db, rows),
    )


@router.post("/import/orphans")
async def import_orphans(
    request: Request,
    file: UploadFile = File(...),
    batch: str = Form(""),
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    return await _run_import(
        request, db, user, file, "orphans",
        lambda rows: importer.import_orphans(db, rows, batch),
    )


@router.post("/import/performance")
async def import_performance(
    request: Request,
    file: UploadFile = File(...),
    period_start: str = Form(...),
    period_end: str = Form(...),
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    try:
        ps = datetime.strptime(period_start, "%Y-%m-%d").date()
        pe = datetime.strptime(period_end, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "统计期格式应为 YYYY-MM-DD")
    if pe < ps:
        raise HTTPException(400, "统计期结束日期早于开始日期")

    return await _run_import(
        request, db, user, file, "performance",
        lambda rows: importer.import_performance(db, rows, file.filename, (ps, pe), user.id),
    )


async def _run_import(request, db, user, file, kind, runner):
    content = await file.read()
    students = list(db.scalars(select(Student).order_by(Student.code)))
    ctx = {"user": user, "students": students, "kind": kind, "result": None, "error": None}
    try:
        rows = importer.read_rows(content, file.filename or "upload.csv")
        if not rows:
            ctx["error"] = "文件为空或没有数据行"
        else:
            ctx["result"] = runner(rows)
    except ValueError as exc:
        ctx["error"] = str(exc)
    return render(request, "admin_import.html", ctx)


# ---------------------------------------------------------------- 阈值
@router.get("/thresholds")
def threshold_page(request: Request, user: User = Depends(require_manager), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(ThresholdConfig).order_by(ThresholdConfig.group, ThresholdConfig.key)))
    return render(request, "admin_thresholds.html", {"user": user, "rows": rows, "saved": False})


@router.post("/thresholds")
async def save_thresholds(
    request: Request,
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    form = await request.form()
    rows = list(db.scalars(select(ThresholdConfig)))
    for row in rows:
        raw = form.get(f"t_{row.key}")
        if raw is None:
            continue
        try:
            row.value = float(raw)
        except ValueError:
            raise HTTPException(400, f"{row.label} 必须是数字")

    weights = [r.value for r in rows if r.group == "weight"]
    if weights and abs(sum(weights) - 1.0) > 0.001:
        db.rollback()
        raise HTTPException(400, f"五维权重合计须为 1.0，当前为 {sum(weights):.3f}")

    db.commit()
    return render(request, "admin_thresholds.html",
                  {"user": user, "rows": rows, "saved": True})


# ---------------------------------------------------------------- 学员状态与基线
@router.post("/students/{student_id}/status")
def set_status(
    student_id: int,
    status: str = Form(...),
    reason: str = Form(""),
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    """淘汰不做流程，但状态变更必须留痕，否则报表分母口径会断。"""
    student = db.get(Student, student_id)
    if not student:
        raise HTTPException(404, "学员不存在")
    try:
        new = StudentStatus(status)
    except ValueError:
        raise HTTPException(400, "未知状态")
    if new == student.status:
        return RedirectResponse(f"/students/{student_id}", status_code=303)
    if new in (StudentStatus.EXITED, StudentStatus.REPLACEMENT) and not reason.strip():
        raise HTTPException(400, "退出与替补必须填写原因")

    db.add(
        StudentStatusLog(
            student_id=student.id, old_status=student.status, new_status=new,
            reason=reason.strip() or None, operator_id=user.id,
        )
    )
    student.status = new
    db.commit()
    return RedirectResponse(f"/students/{student_id}", status_code=303)


@router.post("/students/{student_id}/baseline")
async def save_baseline(
    student_id: int,
    request: Request,
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    """开营基线快照。开营当天不采就永远补不回来（遗留问题 6）。"""
    student = db.get(Student, student_id)
    if not student:
        raise HTTPException(404, "学员不存在")
    form = await request.form()

    base = student.baseline or StudentBaseline(student_id=student.id)
    for field in ("customer_total", "tier_a", "tier_b", "tier_c", "orphan_received"):
        setattr(base, field, int(float(form.get(field) or 0)))
    base.prior6m_policies = float(form.get("prior6m_policies") or 0)
    base.prior6m_premium = float(form.get("prior6m_premium") or 0)
    base.rank_at_start = (form.get("rank_at_start") or "").strip() or None
    base.note = (form.get("note") or "").strip() or None
    if not base.id:
        base.snapshot_date = date.today()
        db.add(base)
    db.commit()
    return RedirectResponse(f"/students/{student_id}", status_code=303)


# ---------------------------------------------------------------- 跑批
@router.post("/run/scoring")
def run_scoring(
    week_no: int = Form(0),
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    snaps = run_weekly_batch(db, week_no or None)
    return RedirectResponse(f"/admin?scored={len(snaps)}", status_code=303)


@router.post("/run/reminders")
def run_reminders(user: User = Depends(require_manager), db: Session = Depends(get_db)):
    sent = run_daily_reminders(db)
    return RedirectResponse(f"/admin?sent={sent}", status_code=303)


@router.post("/run/calendar")
def rebuild_calendar(user: User = Depends(require_manager), db: Session = Depends(get_db)):
    created = build_calendar(db)
    return RedirectResponse(f"/admin?calendar={created}", status_code=303)


@router.get("/calendar")
def calendar_page(request: Request, user: User = Depends(require_manager), db: Session = Depends(get_db)):
    entries = list(db.scalars(select(CalendarEntry).order_by(CalendarEntry.due_on)))
    return render(request, "admin_calendar.html",
                  {"user": user, "entries": entries, "today": date.today()})
