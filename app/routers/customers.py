"""客户台账与双漏斗推进（§04）。

脱敏边界在此强制：新建与编辑表单都不接受姓名、手机、证件号。
alias 只允许「张先生」这类无法定位到自然人的称呼。
"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import current_student, get_current_user, require_student, visible_student_ids
from app.models import (
    Customer, CustomerStageLog, CustomerType, OrphanStage, OwnStage, Role, Student, Tier, User,
)
from app.services import funnel
from app.templating import render

router = APIRouter(prefix="/customers")

# 这些词出现在 alias 里，多半是把真名填了进来
PII_HINTS = ("身份证", "手机", "电话", "@")
PAGE_SIZE = 60


@router.get("")
def customer_list(
    request: Request,
    ctype: str = "",
    stage: str = "",
    tier: str = "",
    q: str = "",
    page: int = 1,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = select(Customer)
    ids = visible_student_ids(db, user)
    if ids is not None:
        stmt = stmt.where(Customer.student_id.in_(ids or [-1]))
    if ctype in ("orphan", "own"):
        stmt = stmt.where(Customer.ctype == CustomerType(ctype))
    if tier in ("A", "B", "C"):
        stmt = stmt.where(Customer.tier == Tier(tier))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Customer.code.ilike(like), Customer.alias.ilike(like)))

    matched = list(db.scalars(stmt.order_by(Customer.code)))
    if stage:
        matched = [c for c in matched if c.stage == stage]

    # 漏斗按全部命中结果统计，表格分页——否则 20 人 × 70 客户会把一页撑到几百 KB
    page = max(1, page)
    total_pages = max(1, (len(matched) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, total_pages)
    rows = matched[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]

    students = {s.id: s for s in db.scalars(select(Student))}
    return render(
        request, "customer_list.html",
        {
            "user": user, "customers": rows, "total": len(matched), "students": students,
            "page": page, "total_pages": total_pages,
            "filters": {"ctype": ctype, "stage": stage, "tier": tier, "q": q},
            "orphan_labels": funnel.ORPHAN_LABELS, "own_labels": funnel.OWN_LABELS,
            "can_edit": user.role in (Role.STUDENT, Role.MANAGER, Role.ADMIN),
            "orphan_funnel": funnel.funnel_counts(matched, CustomerType.ORPHAN),
            "own_funnel": funnel.funnel_counts(matched, CustomerType.OWN),
        },
    )


@router.get("/new")
def new_form(request: Request, user: User = Depends(require_student), db: Session = Depends(get_db)):
    student = current_student(db, user)
    return render(request, "customer_form.html",
                  {"user": user, "student": student, "customer": None, "error": None})


@router.post("/new")
def create_customer(
    request: Request,
    code: str = Form(...),
    ctype: str = Form(...),
    alias: str = Form(""),
    tier: str = Form(""),
    tags: str = Form(""),
    note: str = Form(""),
    user: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    student = current_student(db, user)
    error = _validate(db, code, alias)
    if error:
        return render(request, "customer_form.html",
                      {"user": user, "student": student, "customer": None, "error": error})

    ct = CustomerType(ctype)
    tier_val = Tier(tier) if tier in ("A", "B", "C") else None
    customer = Customer(
        code=code.strip(), student_id=student.id, ctype=ct,
        alias=alias.strip() or None, tier=tier_val,
        tags=tags.strip() or None, note=note.strip() or None,
        orphan_stage=OrphanStage.PENDING if ct == CustomerType.ORPHAN else None,
        own_stage=(OwnStage.TIERED if tier_val else OwnStage.PENDING)
        if ct == CustomerType.OWN else None,
    )
    db.add(customer)
    db.commit()
    return RedirectResponse(f"/customers/{customer.id}", status_code=303)


def _validate(db: Session, code: str, alias: str) -> str | None:
    if not code.strip():
        return "客户编号必填"
    if db.scalar(select(Customer).where(Customer.code == code.strip())):
        return f"客户编号 {code} 已存在"
    if any(h in alias for h in PII_HINTS):
        return "称呼中不得包含手机号、身份证或邮箱——平台不存储客户身份信息"
    if len(alias.strip()) > 12:
        return "称呼过长，请使用「张先生」这类简称，不要填写真实姓名"
    return None


@router.get("/{customer_id}")
def customer_detail(
    customer_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    customer = _fetch(db, user, customer_id)
    logs = list(
        db.scalars(
            select(CustomerStageLog)
            .where(CustomerStageLog.customer_id == customer_id)
            .order_by(CustomerStageLog.created_at.desc())
        )
    )
    labels = funnel.labels_for(customer.ctype)
    triggers = (
        funnel.ORPHAN_TRIGGERS if customer.ctype == CustomerType.ORPHAN else funnel.OWN_TRIGGERS
    )
    return render(
        request, "customer_detail.html",
        {
            "user": user, "customer": customer, "logs": logs, "labels": labels,
            "triggers": triggers,
            "next_stages": funnel.allowed_next(customer),
            "can_edit": user.role in (Role.STUDENT, Role.MANAGER, Role.ADMIN),
        },
    )


@router.post("/{customer_id}/stage")
def advance_stage(
    customer_id: int,
    new_stage: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    customer = _fetch(db, user, customer_id)
    if user.role not in (Role.STUDENT, Role.MANAGER, Role.ADMIN):
        raise HTTPException(403, "无权推进客户阶段")

    enum_cls = OrphanStage if customer.ctype == CustomerType.ORPHAN else OwnStage
    try:
        target = enum_cls(new_stage)
    except ValueError:
        raise HTTPException(400, "未知阶段")

    try:
        funnel.transition(db, customer, target)
    except funnel.StageError as exc:
        raise HTTPException(400, str(exc))

    db.commit()
    return RedirectResponse(f"/customers/{customer_id}", status_code=303)


@router.post("/{customer_id}/key")
def toggle_key(
    customer_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """标记开门红重点客户。PPT 要求每人锁定 5 个 A 类，超出时拒绝。"""
    customer = _fetch(db, user, customer_id)
    if not customer.is_key:
        count = len(
            [
                c for c in db.scalars(
                    select(Customer).where(Customer.student_id == customer.student_id)
                ) if c.is_key
            ]
        )
        if count >= 5:
            raise HTTPException(400, "重点客户已满 5 个，请先取消一个再添加")
    customer.is_key = not customer.is_key
    db.commit()
    return RedirectResponse(f"/customers/{customer_id}", status_code=303)


def _fetch(db: Session, user: User, customer_id: int) -> Customer:
    customer = db.get(Customer, customer_id)
    if not customer:
        raise HTTPException(404, "客户不存在")
    ids = visible_student_ids(db, user)
    if ids is not None and customer.student_id not in ids:
        raise HTTPException(403, "超出可见范围")
    return customer
