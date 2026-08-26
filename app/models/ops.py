"""计算、提醒、AI、报告四组实体（§07）。"""
from datetime import date, datetime

from sqlalchemy import (
    Boolean, Date, DateTime, Enum, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Light, ReportKind, TimestampMixin, utcnow


class ThresholdConfig(Base, TimestampMixin):
    """五维阈值与权重的后台配置。§05：第一个月大概率要调一次，所以全部做成可配置。"""

    __tablename__ = "threshold_configs"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    value: Mapped[float] = mapped_column(Float)
    label: Mapped[str] = mapped_column(String(128))
    group: Mapped[str] = mapped_column(String(32), default="general")


class ScoreSnapshot(Base, TimestampMixin):
    """五维周快照。每周六 02:00 跑批写入，是看板与报告的唯一读取源。"""

    __tablename__ = "score_snapshots"
    __table_args__ = (UniqueConstraint("student_id", "week_no", name="uq_score_student_week"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    week_no: Mapped[int] = mapped_column(Integer, index=True)
    week_start: Mapped[date] = mapped_column(Date)
    week_end: Mapped[date] = mapped_column(Date)

    d1_activity: Mapped[float] = mapped_column(Float, default=0.0)    # ① 活动量
    d2_progress: Mapped[float] = mapped_column(Float, default=0.0)    # ② 客户推进
    d3_compliance: Mapped[float] = mapped_column(Float, default=0.0)  # ③ 学习履约
    d4_output: Mapped[float] = mapped_column(Float, default=0.0)      # ④ 方案产出
    d5_result: Mapped[float] = mapped_column(Float, default=0.0)      # ⑤ 业绩结果
    total: Mapped[float] = mapped_column(Float, default=0.0)          # 加权总分

    activity_ok: Mapped[bool] = mapped_column(Boolean, default=False)  # 活动量维度是否达底线
    light: Mapped[Light] = mapped_column(Enum(Light), default=Light.GREEN, index=True)
    detail: Mapped[str | None] = mapped_column(Text)                   # 计算明细 JSON，便于申诉核对


class AlertLog(Base):
    """灯态记录。系统只亮灯并记录，劝退与替补由线下决策（§05）。"""

    __tablename__ = "alert_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    week_no: Mapped[int] = mapped_column(Integer, index=True)
    light: Mapped[Light] = mapped_column(Enum(Light))
    reason: Mapped[str] = mapped_column(Text)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CalendarEntry(Base, TimestampMixin):
    """90 天日历 + 提交物清单（遗留问题 4）。

    §01 决策是「不做任务系统，只做提交入口 + 截止提醒」。
    提醒必须知道「谁、在什么时间、该交什么」，所以做成一张配置表而非 Task 实体。
    """

    __tablename__ = "calendar_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(160))
    module: Mapped[str] = mapped_column(String(32))       # weekly|training|coaching|salon|deliverable
    target_role: Mapped[str] = mapped_column(String(32), default="student")
    due_on: Mapped[date] = mapped_column(Date, index=True)
    remind_days_before: Mapped[int] = mapped_column(Integer, default=1)
    link: Mapped[str | None] = mapped_column(String(160))
    week_no: Mapped[int | None] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class NotificationLog(Base):
    """提醒发送留痕。短信 / 邮件双通道，console 模式下写日志便于本地验证。"""

    __tablename__ = "notification_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    channel: Mapped[str] = mapped_column(String(16))     # sms|email|console
    subject: Mapped[str | None] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    ref_code: Mapped[str | None] = mapped_column(String(64), index=True)
    # 逻辑发送日：跑批日期，可能与 created_at 的墙上时钟不同（补跑、跨时区）
    sent_on: Mapped[date] = mapped_column(Date, default=date.today, index=True)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class InsightReport(Base, TimestampMixin):
    """AI 一客一策洞察报告。

    §03 约束：输入仅为脱敏结构化 KYC 字段，报告抬头只能是客户编号。
    AI 未启用时自动降级为人工模式（遗留问题 7 的退路）。
    """

    __tablename__ = "insight_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    deliverable_id: Mapped[int | None] = mapped_column(ForeignKey("deliverables.id"))

    mode: Mapped[str] = mapped_column(String(16), default="ai")   # ai|manual
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|done|failed
    content: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(String(255))
    generated_at: Mapped[datetime | None] = mapped_column(DateTime)


class KbQuery(Base):
    """知识助手问答日志。一期只做问答，专家工单二期再上。"""

    __tablename__ = "kb_queries"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    category: Mapped[str] = mapped_column(String(32))   # 案例|知识|产品|策略|热点
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(16), default="ai")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GeneratedReport(Base, TimestampMixin):
    """报告生成记录（§08 的 5 种模板）。"""

    __tablename__ = "generated_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[ReportKind] = mapped_column(Enum(ReportKind), index=True)
    title: Mapped[str] = mapped_column(String(160))
    period_label: Mapped[str] = mapped_column(String(64))
    student_id: Mapped[int | None] = mapped_column(ForeignKey("students.id"), index=True)
    payload: Mapped[str] = mapped_column(Text)          # 结构化数据 JSON
    body_md: Mapped[str] = mapped_column(Text)          # 可直接复制到微信群的播报文本
    generated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
