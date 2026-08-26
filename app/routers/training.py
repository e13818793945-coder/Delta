"""培训全链路：报名 → 课前资料 → 签到 → 作业 → 批改评分 → 归档（§06）。"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import (
    current_student, get_current_user, require_coach, require_manager, visible_student_ids,
)
from app.models import Role, Student, TrainingEnrollment, TrainingSession, User, utcnow
from app.templating import render

router = APIRouter(prefix="/training")


@router.get("")
def training_list(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sessions = list(db.scalars(select(TrainingSession).order_by(TrainingSession.seq)))

    if user.role == Role.STUDENT:
        student = current_student(db, user)
        mine = {
            e.session_id: e
            for e in db.scalars(
                select(TrainingEnrollment).where(TrainingEnrollment.student_id == student.id)
            )
        }
        return render(request, "training_student.html",
                      {"user": user, "student": student, "sessions": sessions, "mine": mine})

    ids = visible_student_ids(db, user)
    stats = []
    for s in sessions:
        rows = [e for e in s.enrollments if ids is None or e.student_id in (ids or [])]
        stats.append(
            {
                "session": s, "total": len(rows),
                "material": sum(1 for e in rows if e.material_submitted_at),
                "material_on_time": sum(1 for e in rows if e.material_on_time),
                "checked_in": sum(1 for e in rows if e.checked_in_at),
                "homework": sum(1 for e in rows if e.homework_submitted_at),
                "scored": sum(1 for e in rows if e.score is not None),
            }
        )
    return render(request, "training_staff.html", {"user": user, "stats": stats})


@router.post("/{session_id}/enroll")
def enroll(session_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    student = current_student(db, user)
    session = db.get(TrainingSession, session_id)
    if not session:
        raise HTTPException(404, "课次不存在")
    existing = _enrollment(db, session_id, student.id)
    if not existing:
        db.add(
            TrainingEnrollment(
                session_id=session_id, student_id=student.id, enrolled_at=utcnow()
            )
        )
        db.commit()
    return RedirectResponse("/training", status_code=303)


@router.post("/{session_id}/material")
def submit_material(
    session_id: int,
    note: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """课前客户资料提交。是否按时直接进入五维③。"""
    student = current_student(db, user)
    e = _enrollment(db, session_id, student.id) or _auto_enroll(db, session_id, student.id)
    if e.material_submitted_at:
        raise HTTPException(400, "课前资料已提交，如需修改请联系教练")

    from datetime import date

    e.material_submitted_at = utcnow()
    e.material_note = note.strip()
    e.material_on_time = bool(e.session.material_due and date.today() <= e.session.material_due)
    db.commit()
    return RedirectResponse("/training", status_code=303)


@router.post("/{session_id}/checkin")
def checkin(session_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    student = current_student(db, user)
    e = _enrollment(db, session_id, student.id) or _auto_enroll(db, session_id, student.id)
    if not e.checked_in_at:
        e.checked_in_at = utcnow()
        db.commit()
    return RedirectResponse("/training", status_code=303)


@router.post("/{session_id}/homework")
def submit_homework(
    session_id: int,
    content: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from datetime import date

    student = current_student(db, user)
    e = _enrollment(db, session_id, student.id) or _auto_enroll(db, session_id, student.id)
    e.homework_content = content.strip()
    if not e.homework_submitted_at:
        e.homework_submitted_at = utcnow()
        e.homework_on_time = bool(e.session.homework_due and date.today() <= e.session.homework_due)
    db.commit()
    return RedirectResponse("/training", status_code=303)


@router.get("/{session_id}/review")
def review_page(
    session_id: int,
    request: Request,
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    session = db.get(TrainingSession, session_id)
    if not session:
        raise HTTPException(404, "课次不存在")
    ids = visible_student_ids(db, user)
    rows = [e for e in session.enrollments if ids is None or e.student_id in (ids or [])]
    students = {s.id: s for s in db.scalars(select(Student))}
    return render(request, "training_review.html",
                  {"user": user, "session": session, "rows": rows, "students": students})


@router.post("/enrollment/{enrollment_id}/prereview")
def prereview(
    enrollment_id: int,
    comment: str = Form(...),
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    """教练提前审阅课前资料，培训时针对性讲解。"""
    e = db.get(TrainingEnrollment, enrollment_id)
    if not e:
        raise HTTPException(404, "记录不存在")
    e.coach_prereview = comment.strip()
    db.commit()
    return RedirectResponse(f"/training/{e.session_id}/review", status_code=303)


@router.post("/enrollment/{enrollment_id}/score")
def score(
    enrollment_id: int,
    score: float = Form(...),
    comment: str = Form(""),
    user: User = Depends(require_coach),
    db: Session = Depends(get_db),
):
    e = db.get(TrainingEnrollment, enrollment_id)
    if not e:
        raise HTTPException(404, "记录不存在")
    if not 0 <= score <= 100:
        raise HTTPException(400, "评分需在 0–100 之间")
    e.score = score
    e.review_comment = comment.strip() or None
    e.reviewer_id = user.id
    e.reviewed_at = utcnow()
    db.commit()
    return RedirectResponse(f"/training/{e.session_id}/review", status_code=303)


def _enrollment(db: Session, session_id: int, student_id: int) -> TrainingEnrollment | None:
    return db.scalar(
        select(TrainingEnrollment).where(
            and_(TrainingEnrollment.session_id == session_id,
                 TrainingEnrollment.student_id == student_id)
        )
    )


def _auto_enroll(db: Session, session_id: int, student_id: int) -> TrainingEnrollment:
    e = TrainingEnrollment(session_id=session_id, student_id=student_id, enrolled_at=utcnow())
    db.add(e)
    db.flush()
    return e
