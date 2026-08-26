"""沙龙三个数据点：① 邀约名单 ② 到场登记 ③ 72 小时跟进结果（§06）。

现场陪谈排期不入系统——人工调度更快（§01 决策）。
遗留问题 2 的归因规则：只有出现在邀约名单上的客户，成交才归学员。
"""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import (
    current_student, get_current_user, require_manager, visible_student_ids,
)
from app.models import Customer, Role, Salon, SalonInvite, Student, User, utcnow
from app.templating import render

router = APIRouter(prefix="/salon")

FOLLOWUP_LABELS = {"closed": "已成交", "following": "继续跟进", "shelved": "暂时搁置"}


@router.get("")
def salon_list(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    salons = list(db.scalars(select(Salon).order_by(Salon.seq)))

    if user.role == Role.STUDENT:
        student = current_student(db, user)
        invites: dict[int, list[SalonInvite]] = {s.id: [] for s in salons}
        for inv in db.scalars(select(SalonInvite).where(SalonInvite.student_id == student.id)):
            invites.setdefault(inv.salon_id, []).append(inv)
        customers = list(
            db.scalars(
                select(Customer).where(Customer.student_id == student.id).order_by(Customer.code)
            )
        )
        return render(
            request, "salon_student.html",
            {"user": user, "student": student, "salons": salons, "invites": invites,
             "customers": customers, "labels": FOLLOWUP_LABELS, "today": date.today()},
        )

    ids = visible_student_ids(db, user)
    stats = []
    for s in salons:
        rows = [i for i in s.invites if ids is None or i.student_id in (ids or [])]
        invited = len(rows)
        attended = sum(1 for i in rows if i.attended)
        closed = sum(1 for i in rows if i.followup_result == "closed")
        followed = sum(1 for i in rows if i.followup_result)
        stats.append(
            {
                "salon": s, "invited": invited, "attended": attended, "closed": closed,
                "followed": followed,
                "attend_rate": round(attended / invited * 100, 1) if invited else 0.0,
                "close_rate": round(closed / attended * 100, 1) if attended else 0.0,
                "pending_followup": attended - followed,
            }
        )
    return render(request, "salon_staff.html",
                  {"user": user, "stats": stats, "readonly": user.role == Role.INSURER})


@router.post("/{salon_id}/invite")
def add_invite(
    salon_id: int,
    customer_code: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """数据点 ①：学员提交邀约名单。这也是成交归因的唯一依据。"""
    student = current_student(db, user)
    salon = db.get(Salon, salon_id)
    if not salon:
        raise HTTPException(404, "沙龙不存在")
    if salon.invite_due and date.today() > salon.invite_due:
        raise HTTPException(400, f"邀约名单已于 {salon.invite_due:%m-%d} 截止")

    customer = db.scalar(select(Customer).where(Customer.code == customer_code.strip()))
    if not customer or customer.student_id != student.id:
        raise HTTPException(400, "该客户不在你的名下")

    dup = db.scalar(
        select(SalonInvite).where(
            and_(SalonInvite.salon_id == salon_id, SalonInvite.customer_id == customer.id)
        )
    )
    if dup:
        raise HTTPException(400, "该客户已在本场邀约名单中")

    db.add(
        SalonInvite(salon_id=salon_id, student_id=student.id, customer_id=customer.id)
    )
    db.commit()
    return RedirectResponse("/salon", status_code=303)


@router.post("/invites/{invite_id}/state")
def set_invite_state(
    invite_id: int,
    state: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    invite = _own_invite(db, user, invite_id)
    if state not in ("pending", "accepted", "declined"):
        raise HTTPException(400, "未知的邀约状态")
    invite.invite_state = state
    db.commit()
    return RedirectResponse("/salon", status_code=303)


@router.get("/{salon_id}/attendance")
def attendance_page(
    salon_id: int,
    request: Request,
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    salon = db.get(Salon, salon_id)
    if not salon:
        raise HTTPException(404, "沙龙不存在")
    students = {s.id: s for s in db.scalars(select(Student))}
    return render(request, "salon_attendance.html",
                  {"user": user, "salon": salon, "students": students})


@router.post("/invites/{invite_id}/attend")
def mark_attend(
    invite_id: int,
    attended: str = Form(""),
    note: str = Form(""),
    user: User = Depends(require_manager),
    db: Session = Depends(get_db),
):
    """数据点 ②：项目经理会后录入到场情况。"""
    invite = db.get(SalonInvite, invite_id)
    if not invite:
        raise HTTPException(404, "邀约记录不存在")
    invite.attended = attended in ("1", "true", "on", "yes")
    invite.attend_note = note.strip() or None
    db.commit()
    return RedirectResponse(f"/salon/{invite.salon_id}/attendance", status_code=303)


@router.post("/invites/{invite_id}/followup")
def followup(
    invite_id: int,
    result: str = Form(...),
    note: str = Form(""),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """数据点 ③：72 小时跟进结果。超窗仍可填，但会标注迟报。"""
    invite = _own_invite(db, user, invite_id)
    if result not in FOLLOWUP_LABELS:
        raise HTTPException(400, "未知的跟进结果")
    if not invite.attended:
        raise HTTPException(400, "客户未到场，无需填写跟进结果")

    salon = db.get(Salon, invite.salon_id)
    late = date.today() > salon.held_on + timedelta(days=3)

    invite.followup_result = result
    invite.followup_at = utcnow()
    invite.followup_note = (
        f"{note.strip()}（超 72 小时窗口填报）" if late and note.strip()
        else "（超 72 小时窗口填报）" if late else note.strip() or None
    )
    db.commit()
    return RedirectResponse("/salon", status_code=303)


def _own_invite(db: Session, user: User, invite_id: int) -> SalonInvite:
    student = current_student(db, user)
    invite = db.get(SalonInvite, invite_id)
    if not invite or invite.student_id != student.id:
        raise HTTPException(403, "无权操作该邀约记录")
    return invite
