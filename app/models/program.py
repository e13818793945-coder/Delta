"""培训、辅导、沙龙三大权益模块的实体（§06）。"""
from datetime import date, datetime

from sqlalchemy import (
    Boolean, Date, DateTime, Enum, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, ReviewState, TimestampMixin, utcnow


# ---------------------------------------------------------------- 培训闭环
class TrainingSession(Base, TimestampMixin):
    """课次。3 场，每月初 1 场。"""

    __tablename__ = "training_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, unique=True)   # 1|2|3
    title: Mapped[str] = mapped_column(String(128))
    held_on: Mapped[date] = mapped_column(Date)
    outline: Mapped[str | None] = mapped_column(Text)

    material_due: Mapped[date | None] = mapped_column(Date)   # 课前客户资料截止 (T-2)
    homework_due: Mapped[date | None] = mapped_column(Date)   # 落地作业截止 (T+5)
    meeting_url: Mapped[str | None] = mapped_column(String(255))

    enrollments: Mapped[list["TrainingEnrollment"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class TrainingEnrollment(Base, TimestampMixin):
    """报名 + 课前资料 + 签到 + 作业 + 批改评分，一条记录贯穿培训全链路。"""

    __tablename__ = "training_enrollments"
    __table_args__ = (UniqueConstraint("session_id", "student_id", name="uq_enroll"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("training_sessions.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)

    enrolled_at: Mapped[datetime | None] = mapped_column(DateTime)
    material_submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    material_note: Mapped[str | None] = mapped_column(Text)
    material_on_time: Mapped[bool] = mapped_column(Boolean, default=False)

    coach_prereview: Mapped[str | None] = mapped_column(Text)     # 教练提前审阅意见
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime)

    homework_submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    homework_content: Mapped[str | None] = mapped_column(Text)
    homework_on_time: Mapped[bool] = mapped_column(Boolean, default=False)

    score: Mapped[float | None] = mapped_column(Float)            # 0-100，进入五维③
    review_comment: Mapped[str | None] = mapped_column(Text)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)

    session: Mapped[TrainingSession] = relationship(back_populates="enrollments")


# ---------------------------------------------------------------- 辅导闭环
class CoachSlot(Base, TimestampMixin):
    """教练放出的可约时段。学员须提前 2 天预约（§06）。"""

    __tablename__ = "coach_slots"

    id: Mapped[int] = mapped_column(primary_key=True)
    coach_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    round_no: Mapped[int] = mapped_column(Integer, index=True)   # 1..6，对应 W2/W4/W6/W8/W10/W12
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    capacity: Mapped[int] = mapped_column(Integer, default=1)
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)

    bookings: Mapped[list["CoachBooking"]] = relationship(
        back_populates="slot", cascade="all, delete-orphan"
    )

    @property
    def booked(self) -> int:
        return len([b for b in self.bookings if not b.cancelled_at])

    @property
    def available(self) -> int:
        return max(self.capacity - self.booked, 0)


class CoachBooking(Base, TimestampMixin):
    """预约单。未在会前提交待诊客户 = 缺席，连续两次触发预警。"""

    __tablename__ = "coach_bookings"

    id: Mapped[int] = mapped_column(primary_key=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("coach_slots.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    round_no: Mapped[int] = mapped_column(Integer, index=True)

    booked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)

    prep_submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    prep_customer_ids: Mapped[str | None] = mapped_column(String(255))  # 待诊客户编号，逗号分隔
    prep_note: Mapped[str | None] = mapped_column(Text)

    attended: Mapped[bool] = mapped_column(Boolean, default=False)
    absent_reason: Mapped[str | None] = mapped_column(String(255))

    slot: Mapped[CoachSlot] = relationship(back_populates="bookings")
    diagnosis: Mapped["DiagnosisRecord | None"] = relationship(
        back_populates="booking", uselist=False, cascade="all, delete-orphan"
    )

    @property
    def prep_ok(self) -> bool:
        return self.prep_submitted_at is not None


class DiagnosisRecord(Base, TimestampMixin):
    """问诊记录单。会后由教练填写，纠偏动作带入下一次辅导开场形成回验闭环。"""

    __tablename__ = "diagnosis_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("coach_bookings.id"), unique=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    coach_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    round_no: Mapped[int] = mapped_column(Integer, index=True)

    kyc_gap: Mapped[str | None] = mapped_column(Text)         # KYC 缺口分析
    strategy: Mapped[str | None] = mapped_column(Text)        # 沟通策略建议
    plan_advice: Mapped[str | None] = mapped_column(Text)     # 保单架构/方案建议
    summary: Mapped[str | None] = mapped_column(Text)

    booking: Mapped[CoachBooking] = relationship(back_populates="diagnosis")
    actions: Mapped[list["CorrectiveAction"]] = relationship(
        back_populates="diagnosis", cascade="all, delete-orphan"
    )


class CorrectiveAction(Base, TimestampMixin):
    """纠偏动作。下一次辅导开场自动展示上次动作的完成率。"""

    __tablename__ = "corrective_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    diagnosis_id: Mapped[int] = mapped_column(ForeignKey("diagnosis_records.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    round_no: Mapped[int] = mapped_column(Integer, index=True)

    content: Mapped[str] = mapped_column(Text)
    due_on: Mapped[date | None] = mapped_column(Date)
    done_at: Mapped[datetime | None] = mapped_column(DateTime)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)   # 下次辅导时教练回验

    diagnosis: Mapped[DiagnosisRecord] = relationship(back_populates="actions")


# ---------------------------------------------------------------- 沙龙闭环
class Salon(Base, TimestampMixin):
    """沙龙场次。3 场，分别面向孤儿单、中产家庭、高净值客群。"""

    __tablename__ = "salons"

    id: Mapped[int] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, unique=True)
    title: Mapped[str] = mapped_column(String(160))
    audience: Mapped[str] = mapped_column(String(64))
    held_on: Mapped[date] = mapped_column(Date)
    venue: Mapped[str | None] = mapped_column(String(128))
    invite_due: Mapped[date | None] = mapped_column(Date)     # 邀约名单提交截止

    invites: Mapped[list["SalonInvite"]] = relationship(
        back_populates="salon", cascade="all, delete-orphan"
    )


class SalonInvite(Base, TimestampMixin):
    """沙龙三个数据点合于一条记录：① 邀约名单 ② 到场登记 ③ 72h 跟进结果。

    遗留问题 2（归因）：只有出现在本表的客户，其成交才归因于该学员。
    """

    __tablename__ = "salon_invites"
    __table_args__ = (UniqueConstraint("salon_id", "customer_id", name="uq_salon_customer"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    salon_id: Mapped[int] = mapped_column(ForeignKey("salons.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)

    # ① 邀约
    invited_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    invite_state: Mapped[str] = mapped_column(String(24), default="pending")  # pending|accepted|declined

    # ② 到场（项目经理会后录入）
    attended: Mapped[bool] = mapped_column(Boolean, default=False)
    attend_note: Mapped[str | None] = mapped_column(String(255))

    # ③ 72 小时跟进
    followup_result: Mapped[str | None] = mapped_column(String(24))  # closed|following|shelved
    followup_at: Mapped[datetime | None] = mapped_column(DateTime)
    followup_note: Mapped[str | None] = mapped_column(Text)

    salon: Mapped[Salon] = relationship(back_populates="invites")


# ---------------------------------------------------------------- 业绩
class PerfImportBatch(Base, TimestampMixin):
    """业绩导入批次。X 公司定期导出 → 项目经理导入（遗留问题 1）。"""

    __tablename__ = "perf_import_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    row_total: Mapped[int] = mapped_column(Integer, default=0)
    row_ok: Mapped[int] = mapped_column(Integer, default=0)
    row_failed: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str | None] = mapped_column(Text)
    operator_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class PolicyAttribution(Base, TimestampMixin):
    """保单归因记录。external_ref 是 X 公司导出文件里的业务流水号，非保单号。"""

    __tablename__ = "policy_attributions"
    __table_args__ = (UniqueConstraint("external_ref", name="uq_policy_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("perf_import_batches.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))

    external_ref: Mapped[str] = mapped_column(String(64))
    signed_on: Mapped[date] = mapped_column(Date, index=True)
    premium: Mapped[float] = mapped_column(Float, default=0.0)
    fyc: Mapped[float] = mapped_column(Float, default=0.0)
    product: Mapped[str | None] = mapped_column(String(128))

    salon_id: Mapped[int | None] = mapped_column(ForeignKey("salons.id"))
    attributed: Mapped[bool] = mapped_column(Boolean, default=True)
    attribution_note: Mapped[str | None] = mapped_column(String(255))
