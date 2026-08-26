"""KYC 辅导：完整预约引擎 + 问诊记录单 + 纠偏回验闭环（§06）。

关键规则：学员须提前 2 天预约；未在会前提交待诊客户 = 缺席；
上次的纠偏动作在下次辅导开场自动展示完成率。
"""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import (
    current_student, get_current_user, require_coach, visible_student_ids,
)
from app.models import (
    CoachBooking, CoachSlot, CorrectiveAction, Customer, DiagnosisRecord, Role, Student, User, utcnow,
)
from app.services.ai import ai_available, generate_insight
from app.templating import render

router = APIRouter(prefix="/coaching")

BOOK_LEAD_HOURS = 48   # 提前 2 天


@router.get("")
def coaching_home(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role == Role.STUDENT:
        return _student_view(request, user, db)
    return _coach_view(request, user, db)


def _student_view(request: Request, user: User, db: Session):
    student = current_student(db, user)
    now = utcnow()

    slots = list(
        db.scalars(
            select(CoachSlot)
            .where(and_(CoachSlot.is_open.is_(True), CoachSlot.start_at > now))
            .order_by(CoachSlot.start_at)
        )
    )
    bookings = list(
        db.scalars(
            select(CoachBooking)
            .where(and_(CoachBooking.student_id == student.id, CoachBooking.cancelled_at.is_(None)))
            .order_by(CoachBooking.round_no)
        )
    )
    booked_rounds = {b.round_no for b in bookings}

    # 上一轮的纠偏动作，构成回验闭环
    actions = list(
        db.scalars(
            select(CorrectiveAction)
            .where(CorrectiveAction.student_id == student.id)
            .order_by(CorrectiveAction.round_no.desc(), CorrectiveAction.id)
        )
    )
    customers = list(
        db.scalars(select(Customer).where(Customer.student_id == student.id).order_by(Customer.code))
    )

    return render(
        request, "coaching_student.html",
        {
            "user": user, "student": student, "slots": slots, "bookings": bookings,
            "booked_rounds": booked_rounds, "actions": actions, "customers": customers,
            "now": now, "lead_hours": BOOK_LEAD_HOURS,
            "bookable": lambda s: s.start_at - now >= timedelta(hours=BOOK_LEAD_HOURS),
        },
    )


def _coach_view(request: Request, user: User, db: Session):
    ids = visible_student_ids(db, user)
    slots = list(
        db.scalars(
            select(CoachSlot).where(CoachSlot.coach_id == user.id).order_by(CoachSlot.start_at)
        )
    ) if user.role == Role.COACH else list(db.scalars(select(CoachSlot).order_by(CoachSlot.start_at)))

    stmt = select(CoachBooking).where(CoachBooking.cancelled_at.is_(None))
    if ids is not None:
        stmt = stmt.where(CoachBooking.student_id.in_(ids or [-1]))
    bookings = list(db.scalars(stmt.order_by(CoachBooking.round_no)))
    students = {s.id: s for s in db.scalars(select(Student))}

    return render(request, "coaching_coach.html",
                  {"user": user, "slots": slots, "bookings": bookings, "students": students})


@router.post("/slots")
def create_slot(
    round_no: int = Form(...),
    start_at: str = Form(...),
    end_at: str = Form(...),
    capacity: int = Form(1),
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    if not 1 <= round_no <= 6:
        raise HTTPException(400, "辅导轮次为 1–6")
    try:
        start = datetime.fromisoformat(start_at)
        end = datetime.fromisoformat(end_at)
    except ValueError:
        raise HTTPException(400, "时间格式不正确")
    if end <= start:
        raise HTTPException(400, "结束时间须晚于开始时间")
    if capacity < 1:
        raise HTTPException(400, "容量至少为 1")

    db.add(
        CoachSlot(coach_id=user.id, round_no=round_no, start_at=start, end_at=end, capacity=capacity)
    )
    db.commit()
    return RedirectResponse("/coaching", status_code=303)


@router.post("/slots/{slot_id}/book")
def book(slot_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    student = current_student(db, user)
    slot = db.get(CoachSlot, slot_id)
    if not slot or not slot.is_open:
        raise HTTPException(404, "时段不可预约")
    if slot.start_at - utcnow() < timedelta(hours=BOOK_LEAD_HOURS):
        raise HTTPException(400, f"须提前 {BOOK_LEAD_HOURS // 24} 天预约，该时段已过预约窗口")
    if slot.available <= 0:
        raise HTTPException(400, "该时段已约满")

    dup = db.scalar(
        select(CoachBooking).where(
            and_(CoachBooking.student_id == student.id,
                 CoachBooking.round_no == slot.round_no,
                 CoachBooking.cancelled_at.is_(None))
        )
    )
    if dup:
        raise HTTPException(400, f"第 {slot.round_no} 次辅导你已预约过")

    db.add(CoachBooking(slot_id=slot.id, student_id=student.id, round_no=slot.round_no))
    db.commit()
    return RedirectResponse("/coaching", status_code=303)


@router.post("/bookings/{booking_id}/cancel")
def cancel(booking_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    booking = _own_booking(db, user, booking_id)
    if booking.slot.start_at - utcnow() < timedelta(hours=24):
        raise HTTPException(400, "距开始不足 24 小时，请直接联系教练")
    booking.cancelled_at = utcnow()
    db.commit()
    return RedirectResponse("/coaching", status_code=303)


@router.post("/bookings/{booking_id}/prep")
def submit_prep(
    booking_id: int,
    customer_ids: str = Form(...),
    note: str = Form(""),
    gen_insight: str = Form(""),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """会前提交待诊客户。未提交即视为缺席，连续两次触发预警。"""
    booking = _own_booking(db, user, booking_id)
    student = current_student(db, user)

    codes = [c.strip() for c in customer_ids.split(",") if c.strip()]
    if not codes:
        raise HTTPException(400, "至少提交一位待诊客户")

    picked = []
    for code in codes:
        customer = db.scalar(select(Customer).where(Customer.code == code))
        if not customer or customer.student_id != student.id:
            raise HTTPException(400, f"客户编号 {code} 不在你的名下")
        picked.append(customer)

    booking.prep_customer_ids = ",".join(c.code for c in picked)
    booking.prep_note = note.strip() or None
    booking.prep_submitted_at = utcnow()
    db.flush()

    # AI 洞察报告供教练会前预审；未启用时创建人工待办占位
    if gen_insight:
        for customer in picked:
            generate_insight(db, customer)

    db.commit()
    return RedirectResponse("/coaching", status_code=303)


@router.get("/bookings/{booking_id}/diagnose")
def diagnose_page(
    booking_id: int,
    request: Request,
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    booking = db.get(CoachBooking, booking_id)
    if not booking:
        raise HTTPException(404, "预约不存在")
    student = db.get(Student, booking.student_id)

    # 上一轮纠偏动作的完成情况，作为开场回验
    prev = list(
        db.scalars(
            select(CorrectiveAction).where(
                and_(CorrectiveAction.student_id == booking.student_id,
                     CorrectiveAction.round_no == booking.round_no - 1)
            )
        )
    )
    customers = []
    if booking.prep_customer_ids:
        for code in booking.prep_customer_ids.split(","):
            c = db.scalar(select(Customer).where(Customer.code == code))
            if c:
                customers.append(c)

    return render(
        request, "coaching_diagnose.html",
        {"user": user, "booking": booking, "student": student, "prev_actions": prev,
         "customers": customers, "ai_on": ai_available()},
    )


@router.post("/bookings/{booking_id}/diagnose")
def save_diagnosis(
    booking_id: int,
    kyc_gap: str = Form(""),
    strategy: str = Form(""),
    plan_advice: str = Form(""),
    summary: str = Form(""),
    actions: str = Form(""),
    verified: str = Form(""),
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    booking = db.get(CoachBooking, booking_id)
    if not booking:
        raise HTTPException(404, "预约不存在")

    booking.attended = True
    record = booking.diagnosis or DiagnosisRecord(
        booking_id=booking.id, student_id=booking.student_id,
        coach_id=user.id, round_no=booking.round_no,
    )
    record.kyc_gap = kyc_gap.strip() or None
    record.strategy = strategy.strip() or None
    record.plan_advice = plan_advice.strip() or None
    record.summary = summary.strip() or None
    if not record.id:
        db.add(record)
    db.flush()

    # 每行一条纠偏动作，下次辅导开场回验
    for line in (l.strip() for l in actions.splitlines()):
        if line:
            db.add(
                CorrectiveAction(
                    diagnosis_id=record.id, student_id=booking.student_id,
                    round_no=booking.round_no, content=line,
                )
            )

    # 回验上一轮动作
    for aid in (v for v in verified.split(",") if v.strip().isdigit()):
        action = db.get(CorrectiveAction, int(aid))
        if action and action.student_id == booking.student_id:
            action.verified_at = utcnow()

    db.commit()
    return RedirectResponse("/coaching", status_code=303)


@router.post("/actions/{action_id}/done")
def mark_done(action_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    student = current_student(db, user)
    action = db.get(CorrectiveAction, action_id)
    if not action or action.student_id != student.id:
        raise HTTPException(403, "无权操作")
    action.done_at = utcnow() if not action.done_at else None
    db.commit()
    return RedirectResponse("/coaching", status_code=303)


def _own_booking(db: Session, user: User, booking_id: int) -> CoachBooking:
    student = current_student(db, user)
    booking = db.get(CoachBooking, booking_id)
    if not booking or booking.student_id != student.id:
        raise HTTPException(403, "无权操作该预约")
    if booking.cancelled_at:
        raise HTTPException(400, "该预约已取消")
    return booking
