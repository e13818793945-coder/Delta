"""模型基类与公共枚举。"""
from datetime import datetime, timezone
import enum

from sqlalchemy import DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Role(str, enum.Enum):
    """§07 权限矩阵中的五种角色。"""

    STUDENT = "student"        # 学员
    COACH = "coach"            # 教练 / 主教练
    MANAGER = "manager"        # 项目经理 / 主理人
    INSURER = "insurer"        # 保司内勤（只读）
    ADMIN = "admin"            # 系统管理员


class StudentStatus(str, enum.Enum):
    """遗留问题 5：淘汰不做流程，但状态字段必须留，否则报表分母口径会断。"""

    ACTIVE = "active"          # 在营
    WARNING = "warning"        # 黄灯
    CRITICAL = "critical"      # 红灯
    EXITED = "exited"          # 已退出
    REPLACEMENT = "replacement"  # 替补进入


class CustomerType(str, enum.Enum):
    ORPHAN = "orphan"          # 孤儿单客户
    OWN = "own"                # 自有存量客户


class OrphanStage(str, enum.Enum):
    """孤儿单漏斗（§04）：待建联 → 已破冰 → 保单检视 → 服务关系 → 加保意向 → 成交。"""

    PENDING = "pending"
    ICEBROKEN = "icebroken"
    REVIEWED = "reviewed"
    SERVICED = "serviced"
    INTENT = "intent"
    CLOSED = "closed"


class OwnStage(str, enum.Enum):
    """自有客户漏斗（§04）：待分层 → 已分层 → 锁定A类 → KYC完成 → 方案设计 → 方案呈现 → 成交/转介绍。"""

    PENDING = "pending"
    TIERED = "tiered"
    LOCKED = "locked"
    KYC_DONE = "kyc_done"
    PLAN_DRAFT = "plan_draft"
    PLAN_PRESENTED = "plan_presented"
    CLOSED = "closed"


class Tier(str, enum.Enum):
    A = "A"
    B = "B"
    C = "C"


class Light(str, enum.Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class DeliverableKind(str, enum.Enum):
    """五维④「方案产出」计数的三类硬产出。"""

    KYC_PROFILE = "kyc_profile"        # KYC 完整档
    POLICY_REVIEW = "policy_review"    # 保单检视报告
    PLAN_DRAFT = "plan_draft"          # 方案初稿


class ReviewState(str, enum.Enum):
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"


class ReportKind(str, enum.Enum):
    WEEKLY = "weekly"          # 周报播报
    MONTHLY = "monthly"        # 月报
    MILESTONE = "milestone"    # 里程碑检视报告
    PERSONAL = "personal"      # 个人复盘报告
    FINAL = "final"            # 结营总报告
