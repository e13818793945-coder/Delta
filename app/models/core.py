"""主体、客户、过程三组实体（§07）。"""
from datetime import date, datetime

from sqlalchemy import (
    Boolean, Date, DateTime, Enum, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    Base, CustomerType, DeliverableKind, Light, OrphanStage, OwnStage, ReviewState,
    Role, StudentStatus, Tier, TimestampMixin, utcnow,
)


# ---------------------------------------------------------------- 主体
class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role), index=True)
    phone: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(128))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    student: Mapped["Student | None"] = relationship(
        back_populates="user", uselist=False, foreign_keys="Student.user_id"
    )


class Student(Base, TimestampMixin):
    """学员。coach_id 决定教练的数据可见范围（§07 权限矩阵「所辖学员」）。"""

    __tablename__ = "students"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    coach_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)

    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    branch: Mapped[str | None] = mapped_column(String(64))       # 所属机构
    join_date: Mapped[date | None] = mapped_column(Date)          # 入司日期
    rank: Mapped[str | None] = mapped_column(String(32))          # 职级
    status: Mapped[StudentStatus] = mapped_column(
        Enum(StudentStatus), default=StudentStatus.ACTIVE, index=True
    )
    target_premium: Mapped[float] = mapped_column(Float, default=0.0)   # 开门红个人保费目标
    target_policies: Mapped[int] = mapped_column(Integer, default=0)    # 开门红个人件数目标

    user: Mapped[User] = relationship(back_populates="student", foreign_keys=[user_id])
    coach: Mapped[User | None] = relationship(foreign_keys=[coach_id])
    baseline: Mapped["StudentBaseline | None"] = relationship(
        back_populates="student", uselist=False, cascade="all, delete-orphan"
    )
    customers: Mapped[list["Customer"]] = relationship(back_populates="student")

    @property
    def name(self) -> str:
        return self.user.display_name if self.user else self.code


class StudentBaseline(Base, TimestampMixin):
    """开营基线快照（遗留问题 6）。开营当天不采就永远补不回来。"""

    __tablename__ = "student_baselines"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), unique=True)
    snapshot_date: Mapped[date] = mapped_column(Date, default=date.today)

    customer_total: Mapped[int] = mapped_column(Integer, default=0)
    tier_a: Mapped[int] = mapped_column(Integer, default=0)
    tier_b: Mapped[int] = mapped_column(Integer, default=0)
    tier_c: Mapped[int] = mapped_column(Integer, default=0)
    orphan_received: Mapped[int] = mapped_column(Integer, default=0)
    prior6m_policies: Mapped[float] = mapped_column(Float, default=0.0)   # 近6月月均件数
    prior6m_premium: Mapped[float] = mapped_column(Float, default=0.0)    # 近6月月均保费
    rank_at_start: Mapped[str | None] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(Text)

    student: Mapped[Student] = relationship(back_populates="baseline")


class StudentStatusLog(Base):
    """学员状态变更留痕。淘汰由线下决策，结果回填至此。"""

    __tablename__ = "student_status_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    old_status: Mapped[StudentStatus | None] = mapped_column(Enum(StudentStatus))
    new_status: Mapped[StudentStatus] = mapped_column(Enum(StudentStatus))
    reason: Mapped[str | None] = mapped_column(Text)
    operator_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---------------------------------------------------------------- 客户
class Customer(Base, TimestampMixin):
    """客户台账（脱敏）。

    §03 决策：姓名、手机、证件号、保单号一律不入库。
    alias 仅允许「张先生」这类无法定位到具体自然人的称呼，供学员自己辨认。
    """

    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)  # 客户编号，唯一标识
    student_id: Mapped[int | None] = mapped_column(ForeignKey("students.id"), index=True)
    ctype: Mapped[CustomerType] = mapped_column(Enum(CustomerType), index=True)

    alias: Mapped[str | None] = mapped_column(String(32))          # 脱敏称呼，非真实姓名
    tier: Mapped[Tier | None] = mapped_column(Enum(Tier), index=True)
    is_key: Mapped[bool] = mapped_column(Boolean, default=False)   # 开门红重点客户（每人 5 个）

    orphan_stage: Mapped[OrphanStage | None] = mapped_column(Enum(OrphanStage))
    own_stage: Mapped[OwnStage | None] = mapped_column(Enum(OwnStage))

    reject_count: Mapped[int] = mapped_column(Integer, default=0)      # 孤儿单拒绝回退次数
    objection_rounds: Mapped[int] = mapped_column(Integer, default=0)  # 自有客户方案异议轮次

    # 孤儿单资源属性（来自 X 公司导出，§17 资源要求）
    policy_premium: Mapped[float | None] = mapped_column(Float)   # 保费档位
    policy_due: Mapped[date | None] = mapped_column(Date)         # 到期/缴费日
    vip_level: Mapped[str | None] = mapped_column(String(16))
    has_addon_history: Mapped[bool] = mapped_column(Boolean, default=False)

    tags: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)

    student: Mapped[Student | None] = relationship(back_populates="customers")

    @property
    def stage(self) -> str:
        s = self.orphan_stage if self.ctype == CustomerType.ORPHAN else self.own_stage
        return s.value if s else ""


class CustomerStageLog(Base):
    """阶段变更日志。同时支撑漏斗转化率、周报「本周推进客户数」、个人复盘的轨迹回放。"""

    __tablename__ = "customer_stage_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    student_id: Mapped[int | None] = mapped_column(ForeignKey("students.id"), index=True)
    ctype: Mapped[CustomerType] = mapped_column(Enum(CustomerType))
    old_stage: Mapped[str | None] = mapped_column(String(32))
    new_stage: Mapped[str] = mapped_column(String(32))
    is_regression: Mapped[bool] = mapped_column(Boolean, default=False)  # 拒绝/异议导致的回退
    source: Mapped[str] = mapped_column(String(32), default="manual")    # manual|weekly|salon|import
    occurred_on: Mapped[date] = mapped_column(Date, default=date.today, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OrphanAssignment(Base, TimestampMixin):
    """孤儿单归属记录。§01 决策：不做分配引擎，只做台账与进展追踪。"""

    __tablename__ = "orphan_assignments"
    __table_args__ = (UniqueConstraint("customer_id", name="uq_orphan_customer"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    assigned_on: Mapped[date] = mapped_column(Date, default=date.today)
    batch: Mapped[str | None] = mapped_column(String(64))


# ---------------------------------------------------------------- 过程
class WeeklyReport(Base, TimestampMixin):
    """周报。§05 决策：每周一次，是全部过程数据的心跳。

    未提交 = 该周活动量记 0，这条规则让监控闭环有牙齿。
    """

    __tablename__ = "weekly_reports"
    __table_args__ = (UniqueConstraint("student_id", "week_no", name="uq_weekly_student_week"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    week_no: Mapped[int] = mapped_column(Integer, index=True)   # 1..12
    week_start: Mapped[date] = mapped_column(Date)
    week_end: Mapped[date] = mapped_column(Date)

    reach_count: Mapped[int] = mapped_column(Integer, default=0)      # 周触达客户数
    meeting_count: Mapped[int] = mapped_column(Integer, default=0)    # 周有效面谈数
    highlight: Mapped[str | None] = mapped_column(Text)               # 本周亮点
    blocker: Mapped[str | None] = mapped_column(Text)                 # 本周卡点

    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    is_late: Mapped[bool] = mapped_column(Boolean, default=False)

    @property
    def submitted(self) -> bool:
        return self.submitted_at is not None


class ActivityDetail(Base):
    """周报下挂的逐客户活动明细，用于核验触达与面谈的真实性。"""

    __tablename__ = "activity_details"

    id: Mapped[int] = mapped_column(primary_key=True)
    weekly_report_id: Mapped[int] = mapped_column(ForeignKey("weekly_reports.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    action: Mapped[str] = mapped_column(String(32))    # reach|meeting|plan|invite
    occurred_on: Mapped[date] = mapped_column(Date)
    summary: Mapped[str | None] = mapped_column(Text)


class Deliverable(Base, TimestampMixin):
    """提交物：KYC 完整档 / 保单检视报告 / 方案初稿。经教练审核通过后计入五维④。"""

    __tablename__ = "deliverables"

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    kind: Mapped[DeliverableKind] = mapped_column(Enum(DeliverableKind), index=True)

    title: Mapped[str] = mapped_column(String(128))
    content: Mapped[str | None] = mapped_column(Text)      # 结构化 KYC 字段的 JSON 文本
    file_path: Mapped[str | None] = mapped_column(String(255))

    state: Mapped[ReviewState] = mapped_column(Enum(ReviewState), default=ReviewState.SUBMITTED, index=True)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    review_comment: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    submitted_on: Mapped[date] = mapped_column(Date, default=date.today, index=True)
