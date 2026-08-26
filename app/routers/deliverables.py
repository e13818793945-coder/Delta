"""提交物：KYC 完整档 / 保单检视报告 / 方案初稿。

教练审核通过后计入五维④。KYC 档提交时可一并生成 AI 洞察报告。
"""
import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import (
    current_student, get_current_user, require_coach, visible_student_ids,
)
from app.models import (
    Customer, Deliverable, DeliverableKind, InsightReport, ReviewState, Role, Student, User, utcnow,
)
from app.services.ai import ai_available, generate_insight
from app.templating import render

router = APIRouter(prefix="/deliverables")

KIND_LABEL = {
    DeliverableKind.KYC_PROFILE: "KYC 完整档",
    DeliverableKind.POLICY_REVIEW: "保单检视报告",
    DeliverableKind.PLAN_DRAFT: "方案初稿",
}

# 结构化 KYC 字段。脱敏边界内——都是经营判断需要的，没有一项能定位到自然人。
KYC_FIELDS = [
    ("family", "家庭结构"),
    ("income", "收入区间"),
    ("assets", "资产类别与大致配置"),
    ("existing", "已有保障"),
    ("concern", "最关心的风险"),
    ("gap", "初判保障缺口"),
    ("decision", "决策角色与影响人"),
    ("budget", "可承受年缴预算"),
]


@router.get("")
def deliverable_list(
    request: Request,
    state: str = "",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = select(Deliverable)
    ids = visible_student_ids(db, user)
    if ids is not None:
        stmt = stmt.where(Deliverable.student_id.in_(ids or [-1]))
    if state in ("submitted", "approved", "rejected"):
        stmt = stmt.where(Deliverable.state == ReviewState(state))

    rows = list(db.scalars(stmt.order_by(Deliverable.submitted_on.desc(), Deliverable.id.desc())))
    students = {s.id: s for s in db.scalars(select(Student))}
    customers = {c.id: c for c in db.scalars(select(Customer))}

    return render(
        request, "deliverable_list.html",
        {"user": user, "rows": rows, "students": students, "customers": customers,
         "labels": KIND_LABEL, "state": state,
         "can_review": user.role in (Role.COACH, Role.MANAGER, Role.ADMIN),
         "is_student": user.role == Role.STUDENT},
    )


@router.get("/new")
def new_form(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    student = current_student(db, user)
    customers = list(
        db.scalars(select(Customer).where(Customer.student_id == student.id).order_by(Customer.code))
    )
    return render(request, "deliverable_form.html",
                  {"user": user, "student": student, "customers": customers,
                   "labels": KIND_LABEL, "kyc_fields": KYC_FIELDS, "ai_on": ai_available()})


@router.post("/new")
async def create(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    student = current_student(db, user)
    form = await request.form()

    kind = DeliverableKind(form.get("kind", "kyc_profile"))
    title = (form.get("title") or "").strip()
    if not title:
        raise HTTPException(400, "标题必填")

    customer = None
    if form.get("customer_id"):
        customer = db.get(Customer, int(form["customer_id"]))
        if not customer or customer.student_id != student.id:
            raise HTTPException(403, "该客户不在你的名下")

    if kind == DeliverableKind.KYC_PROFILE:
        payload = {label: (form.get(key) or "").strip() for key, label in KYC_FIELDS}
        content = json.dumps(payload, ensure_ascii=False)
    else:
        content = (form.get("content") or "").strip()

    item = Deliverable(
        student_id=student.id,
        customer_id=customer.id if customer else None,
        kind=kind, title=title, content=content,
    )
    db.add(item)
    db.flush()

    if form.get("gen_insight") and customer:
        generate_insight(db, customer, item)

    db.commit()
    return RedirectResponse("/deliverables", status_code=303)


@router.post("/{item_id}/review")
def review(
    item_id: int,
    action: str = Form(...),
    comment: str = Form(""),
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    """审核通过才计入五维④——这是「方案产出」这一维的含金量所在。"""
    item = db.get(Deliverable, item_id)
    if not item:
        raise HTTPException(404, "提交物不存在")
    if action not in ("approve", "reject"):
        raise HTTPException(400, "未知操作")
    if action == "reject" and not comment.strip():
        raise HTTPException(400, "驳回必须写明原因，否则学员无法修改")

    item.state = ReviewState.APPROVED if action == "approve" else ReviewState.REJECTED
    item.review_comment = comment.strip() or None
    item.reviewer_id = user.id
    item.reviewed_at = utcnow()
    db.commit()
    return RedirectResponse("/deliverables", status_code=303)


@router.get("/{item_id}")
def detail(
    item_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = db.get(Deliverable, item_id)
    if not item:
        raise HTTPException(404, "提交物不存在")
    ids = visible_student_ids(db, user)
    if ids is not None and item.student_id not in ids:
        raise HTTPException(403, "超出可见范围")

    parsed = None
    if item.kind == DeliverableKind.KYC_PROFILE and item.content:
        try:
            parsed = json.loads(item.content)
        except json.JSONDecodeError:
            parsed = None

    insight = db.scalar(
        select(InsightReport).where(InsightReport.deliverable_id == item.id)
    )
    return render(
        request, "deliverable_detail.html",
        {"user": user, "item": item, "parsed": parsed, "insight": insight,
         "labels": KIND_LABEL, "student": db.get(Student, item.student_id),
         "customer": db.get(Customer, item.customer_id) if item.customer_id else None,
         "can_review": user.role in (Role.COACH, Role.MANAGER, Role.ADMIN)},
    )
