"""90 天日历提醒（§01 决策 12）与报告生成（§08）。"""
from datetime import timedelta

from app.config import settings
from app.models import CalendarEntry, NotificationLog, ReportKind, WeeklyReport, utcnow
from app.services.notify import build_calendar, due_entries, run_daily_reminders
from app.services.reports import (
    final_report, milestone_report, monthly_report, personal_report, weekly_broadcast,
)
from app.services.scoring import compute_student_week, week_bounds


# ---------------------------------------------------------------- 日历
def test_calendar_covers_all_four_modules(db):
    created = build_calendar(db)
    assert created > 0
    modules = {e.module for e in db.query(CalendarEntry)}
    assert {"weekly", "training", "coaching", "salon", "deliverable"} <= modules


def test_calendar_has_twelve_weekly_entries(db):
    build_calendar(db)
    weekly = db.query(CalendarEntry).filter_by(module="weekly").all()
    assert len(weekly) == 12


def test_build_calendar_is_idempotent(db):
    first = build_calendar(db)
    second = build_calendar(db)
    assert second == 0, "重复补建不应产生重复条目"
    assert db.query(CalendarEntry).count() == first


def test_due_entries_respects_remind_window(db):
    build_calendar(db)
    entry = db.query(CalendarEntry).filter_by(module="weekly").first()
    on_due = due_entries(db, entry.due_on)
    too_early = due_entries(db, entry.due_on - timedelta(days=entry.remind_days_before + 1))
    after = due_entries(db, entry.due_on + timedelta(days=1))
    assert entry.code in {e.code for e in on_due}
    assert entry.code not in {e.code for e in too_early}
    assert entry.code not in {e.code for e in after}


def test_reminders_are_not_sent_twice_same_day(db, student):
    build_calendar(db)
    entry = db.query(CalendarEntry).filter_by(module="weekly").first()
    day = entry.due_on
    first = run_daily_reminders(db, day)
    second = run_daily_reminders(db, day)
    assert first > 0
    assert second == 0, "同日同事项不应重复打扰学员"
    assert db.query(NotificationLog).count() == first


# ---------------------------------------------------------------- 报告
def _week_with_data(db, student, week_no: int):
    ws, we = week_bounds(week_no)
    db.add(WeeklyReport(
        student_id=student.id, week_no=week_no, week_start=ws, week_end=we,
        reach_count=12, meeting_count=4, submitted_at=utcnow(),
    ))
    db.flush()
    compute_student_week(db, student.id, week_no)


def test_weekly_broadcast_lists_unsubmitted(db, student):
    report = weekly_broadcast(db, 1)
    assert report.kind == ReportKind.WEEKLY
    assert "未提交周报" in report.body_md
    assert student.name in report.body_md


def test_weekly_broadcast_shows_ranking_when_submitted(db, student):
    _week_with_data(db, student, 1)
    report = weekly_broadcast(db, 1)
    assert "本周达成排行" in report.body_md
    assert "触达 12／面谈 4" in report.body_md


def test_monthly_report_includes_both_funnels(db, student):
    _week_with_data(db, student, 1)
    report = monthly_report(db, 1)
    assert "孤儿单漏斗" in report.body_md and "自有客户漏斗" in report.body_md


def test_milestone_report_flags_red_students(db, student):
    _week_with_data(db, student, 4)
    report = milestone_report(db, 1)
    assert "整体健康度" in report.body_md


def test_personal_report_warns_when_baseline_missing(db, student):
    """基线只能在开营当天采集，缺失时必须显式告警，不能静默用 0 充数。"""
    report = personal_report(db, student)
    assert "未采集开营基线快照" in report.body_md
    assert report.student_id == student.id


def test_personal_report_compares_against_baseline(db, student):
    from app.models import StudentBaseline

    db.add(StudentBaseline(
        student_id=student.id, snapshot_date=settings.cohort_start,
        customer_total=40, tier_a=6, prior6m_premium=40000.0,
    ))
    db.flush()
    report = personal_report(db, student)
    assert "开营基线 vs 结营结果" in report.body_md
    assert "未采集开营基线快照" not in report.body_md


def test_final_report_separates_agency_side_premium(db, student):
    from app.models import PolicyAttribution

    db.add(PolicyAttribution(
        student_id=student.id, external_ref="X1",
        signed_on=settings.cohort_start, premium=500000.0, attributed=False,
    ))
    db.flush()
    report = final_report(db)
    assert "机构侧业绩" in report.body_md
    assert report.kind == ReportKind.FINAL
