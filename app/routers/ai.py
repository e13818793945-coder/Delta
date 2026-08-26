"""AI 助手：洞察报告列表 + 知识助手问答（§01：一期只接这两项）。"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user, require_coach, visible_student_ids
from app.models import Customer, InsightReport, KbQuery, Role, Student, User, utcnow
from app.services.ai import CATEGORIES, ai_available, ask_kb, generate_insight
from app.templating import render

router = APIRouter(prefix="/ai")


@router.get("/insights")
def insight_list(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = select(InsightReport)
    ids = visible_student_ids(db, user)
    if ids is not None:
        stmt = stmt.where(InsightReport.student_id.in_(ids or [-1]))
    rows = list(db.scalars(stmt.order_by(InsightReport.created_at.desc())))
    customers = {c.id: c for c in db.scalars(select(Customer))}
    students = {s.id: s for s in db.scalars(select(Student))}
    return render(
        request, "insight_list.html",
        {"user": user, "rows": rows, "customers": customers, "students": students,
         "ai_on": ai_available(),
         "can_write": user.role in (Role.COACH, Role.MANAGER, Role.ADMIN)},
    )


@router.get("/insights/{report_id}")
def insight_detail(
    report_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    report = db.get(InsightReport, report_id)
    if not report:
        raise HTTPException(404, "报告不存在")
    ids = visible_student_ids(db, user)
    if ids is not None and report.student_id not in (ids or []):
        raise HTTPException(403, "超出可见范围")
    return render(
        request, "insight_detail.html",
        {"user": user, "report": report, "customer": db.get(Customer, report.customer_id),
         "can_write": user.role in (Role.COACH, Role.MANAGER, Role.ADMIN)},
    )


@router.post("/insights/{report_id}/manual")
def write_manual(
    report_id: int,
    content: str = Form(...),
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    """AI 未启用时的降级路径：教练人工出具洞察报告。"""
    report = db.get(InsightReport, report_id)
    if not report:
        raise HTTPException(404, "报告不存在")
    if not content.strip():
        raise HTTPException(400, "报告内容不能为空")
    report.content = content.strip()
    report.mode = "manual"
    report.status = "done"
    report.generated_at = utcnow()
    db.commit()
    return RedirectResponse(f"/ai/insights/{report_id}", status_code=303)


@router.post("/insights/{report_id}/retry")
def retry(
    report_id: int,
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    report = db.get(InsightReport, report_id)
    if not report:
        raise HTTPException(404, "报告不存在")
    customer = db.get(Customer, report.customer_id)
    fresh = generate_insight(db, customer)
    return RedirectResponse(f"/ai/insights/{fresh.id}", status_code=303)


@router.get("/kb")
def kb_page(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    history = list(
        db.scalars(
            select(KbQuery).where(KbQuery.user_id == user.id)
            .order_by(KbQuery.created_at.desc()).limit(30)
        )
    )
    return render(request, "kb.html",
                  {"user": user, "history": history, "categories": CATEGORIES,
                   "ai_on": ai_available()})


@router.post("/kb")
def kb_ask(
    category: str = Form(...),
    question: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not question.strip():
        raise HTTPException(400, "请输入问题")
    ask_kb(db, user, category, question.strip())
    return RedirectResponse("/ai/kb", status_code=303)
