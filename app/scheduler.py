"""定时任务（单机部署，APScheduler 进程内即可）。

两个跑批：
  每日 08:00  提醒引擎——按 90 天日历推送待办
  每周六 02:00 五维计算——写入周快照并判定灯态
"""
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings
from app.db import SessionLocal
from app.services.notify import run_daily_reminders
from app.services.scoring import current_week, run_weekly_batch

log = logging.getLogger("peipao.scheduler")
scheduler = BackgroundScheduler(timezone=settings.timezone)


def _daily_reminders() -> None:
    with SessionLocal() as db:
        try:
            sent = run_daily_reminders(db)
            log.info("每日提醒完成，发送 %s 条", sent)
        except Exception:
            log.exception("每日提醒失败")


def _weekly_scoring() -> None:
    with SessionLocal() as db:
        try:
            week = current_week()
            snaps = run_weekly_batch(db, week)
            log.info("第 %s 周五维跑批完成，%s 名学员", week, len(snaps))
        except Exception:
            log.exception("五维跑批失败")


def start() -> None:
    if scheduler.running:
        return
    scheduler.add_job(
        _daily_reminders, CronTrigger(hour=8, minute=0),
        id="daily_reminders", replace_existing=True,
    )
    scheduler.add_job(
        _weekly_scoring, CronTrigger(day_of_week="sat", hour=2, minute=0),
        id="weekly_scoring", replace_existing=True,
    )
    scheduler.start()
    log.info("调度器已启动：每日 08:00 提醒 / 每周六 02:00 跑批")


def shutdown() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
