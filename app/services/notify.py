"""提醒引擎（§01 决策：不做任务系统，只做提交入口 + 截止提醒）。

提醒源是 CalendarEntry —— 一张「谁、在什么时间、该交什么」的配置表，
而不是 Task 实体。这样既满足决策，又能驱动提醒。
通道：短信 + 邮件。console 模式下写入 NotificationLog 便于本地验证。
"""
from __future__ import annotations

import logging
import smtplib
from datetime import date, timedelta
from email.mime.text import MIMEText
from email.utils import formataddr

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import CalendarEntry, NotificationLog, Role, Student, StudentStatus, User

log = logging.getLogger("peipao.notify")


# ---------------------------------------------------------------- 通道
def _send_email(to: str, subject: str, body: str) -> tuple[bool, str | None]:
    if not settings.smtp_host or not to:
        return False, "SMTP 未配置"
    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = formataddr((settings.app_name, settings.smtp_from or settings.smtp_user))
        msg["To"] = to
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15) as s:
            s.login(settings.smtp_user, settings.smtp_password)
            s.send_message(msg)
        return True, None
    except Exception as exc:  # noqa: BLE001  通道失败不应中断跑批
        return False, str(exc)[:200]


def _send_sms(phone: str, body: str) -> tuple[bool, str | None]:
    if settings.sms_provider == "console" or not phone:
        log.info("[SMS-CONSOLE] %s : %s", phone, body)
        return True, None
    # 阿里云等真实通道在此接入；签名与模板需提前报备（§11 风险项 2）。
    return False, f"未实现的短信通道 {settings.sms_provider}"


def notify(
    db: Session, user: User, subject: str, body: str, ref_code: str | None = None
) -> NotificationLog:
    """按用户已填联系方式逐通道投递，失败不抛异常，只留痕。"""
    channel, ok, err = "console", True, None

    if user.email and settings.smtp_host:
        channel = "email"
        ok, err = _send_email(user.email, subject, body)
    elif user.phone:
        channel = "sms"
        ok, err = _send_sms(user.phone, f"【{settings.app_name}】{body}")
    else:
        log.info("[NOTIFY-CONSOLE] %s(%s): %s", user.display_name, user.username, body)

    entry = NotificationLog(
        user_id=user.id, channel=channel, subject=subject, body=body,
        ref_code=ref_code, success=ok, error=err,
    )
    db.add(entry)
    return entry


# ---------------------------------------------------------------- 日历
def build_calendar(db: Session) -> int:
    """按 §02 全景时间轴生成 90 天日历。幂等：已存在的 code 不重建。"""
    from app.services.scoring import week_bounds

    start = settings.cohort_start
    entries: list[dict] = []

    # 周报：12 次，每周五 24:00 截止
    for w in range(1, 13):
        ws, we = week_bounds(w)
        entries.append(
            {
                "code": f"weekly-w{w:02d}",
                "title": f"第 {w} 周周报提交",
                "module": "weekly",
                "due_on": ws + timedelta(days=4),
                "remind_days_before": 4,   # 周一提醒
                "link": "/weekly",
                "week_no": w,
            }
        )

    # 培训：3 场，课前资料 T-2、作业 T+5
    for i, offset in enumerate([0, 30, 61], start=1):
        held = start + timedelta(days=offset)
        entries.append(
            {
                "code": f"training-{i}-material",
                "title": f"培训第 {i} 场 · 课前客户资料提交",
                "module": "training",
                "due_on": held - timedelta(days=2),
                "remind_days_before": 3,
                "link": "/training",
                "week_no": max(1, (offset // 7) + 1),
            }
        )
        entries.append(
            {
                "code": f"training-{i}-homework",
                "title": f"培训第 {i} 场 · 落地作业提交",
                "module": "training",
                "due_on": held + timedelta(days=5),
                "remind_days_before": 2,
                "link": "/training",
                "week_no": max(1, (offset // 7) + 1),
            }
        )

    # 辅导：6 次，提前 2 天预约并提交待诊客户
    for r, w in enumerate([2, 4, 6, 8, 10, 12], start=1):
        ws, _ = week_bounds(w)
        entries.append(
            {
                "code": f"coaching-r{r}-prep",
                "title": f"第 {r} 次 KYC 辅导 · 预约并提交待诊客户",
                "module": "coaching",
                "due_on": ws - timedelta(days=2),
                "remind_days_before": 3,
                "link": "/coaching",
                "week_no": w,
            }
        )

    # 沙龙：3 场，邀约名单提前 7 天、72h 跟进结果会后 3 天
    for i, offset in enumerate([46, 76, 91], start=1):
        held = start + timedelta(days=offset)
        entries.append(
            {
                "code": f"salon-{i}-invite",
                "title": f"沙龙第 {i} 场 · 邀约名单提交",
                "module": "salon",
                "due_on": held - timedelta(days=7),
                "remind_days_before": 3,
                "link": "/salon",
                "week_no": max(1, (offset // 7) + 1),
            }
        )
        entries.append(
            {
                "code": f"salon-{i}-followup",
                "title": f"沙龙第 {i} 场 · 72 小时跟进结果回填",
                "module": "salon",
                "due_on": held + timedelta(days=3),
                "remind_days_before": 1,
                "link": "/salon",
                "week_no": max(1, (offset // 7) + 1),
            }
        )

    # 月末产出物验收
    for m, w in enumerate([4, 8, 12], start=1):
        _, we = week_bounds(w)
        entries.append(
            {
                "code": f"deliverable-m{m}",
                "title": f"第 {m} 月月末产出物交齐",
                "module": "deliverable",
                "due_on": we,
                "remind_days_before": 5,
                "link": "/deliverables",
                "week_no": w,
            }
        )

    existing = {c.code for c in db.scalars(select(CalendarEntry))}
    created = 0
    for e in entries:
        if e["code"] in existing:
            continue
        db.add(CalendarEntry(**e))
        created += 1
    db.commit()
    return created


def due_entries(db: Session, on: date | None = None) -> list[CalendarEntry]:
    """今天需要提醒的条目：due_on - remind_days_before <= today <= due_on。"""
    today = on or date.today()
    rows = db.scalars(select(CalendarEntry).where(CalendarEntry.is_active.is_(True))).all()
    return [
        e for e in rows
        if e.due_on - timedelta(days=e.remind_days_before) <= today <= e.due_on
    ]


def run_daily_reminders(db: Session, on: date | None = None) -> int:
    """每日 08:00 的提醒跑批。已退出的学员不再打扰。"""
    today = on or date.today()
    entries = due_entries(db, today)
    if not entries:
        return 0

    students = db.scalars(
        select(Student).where(Student.status != StudentStatus.EXITED)
    ).all()
    recipients = [s.user for s in students if s.user]

    sent = 0
    for entry in entries:
        left = (entry.due_on - today).days
        urgency = "今天截止" if left == 0 else f"还剩 {left} 天"
        body = f"{entry.title}｜{urgency}（截止 {entry.due_on:%m-%d}）"
        targets = recipients if entry.target_role == "student" else _staff(db, entry.target_role)
        for user in targets:
            already = db.scalar(
                select(NotificationLog).where(
                    and_(
                        NotificationLog.user_id == user.id,
                        NotificationLog.ref_code == entry.code,
                        NotificationLog.created_at >= _midnight(today),
                    )
                )
            )
            if already:
                continue
            notify(db, user, f"[{settings.app_name}] 待办提醒", body, ref_code=entry.code)
            sent += 1
    db.commit()
    return sent


def _staff(db: Session, role_name: str) -> list[User]:
    try:
        role = Role(role_name)
    except ValueError:
        return []
    return list(db.scalars(select(User).where(User.role == role)))


def _midnight(day: date):
    from datetime import datetime

    return datetime.combine(day, datetime.min.time())
