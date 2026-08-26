"""模型汇总导出。§07 的 18 张实体表全部在此注册。"""
from app.models.base import (
    Base, CustomerType, DeliverableKind, Light, OrphanStage, OwnStage, ReportKind,
    ReviewState, Role, StudentStatus, Tier, utcnow,
)
from app.models.core import (
    ActivityDetail, Customer, CustomerStageLog, Deliverable, OrphanAssignment,
    Student, StudentBaseline, StudentStatusLog, User, WeeklyReport,
)
from app.models.ops import (
    AlertLog, CalendarEntry, GeneratedReport, InsightReport, KbQuery,
    NotificationLog, ScoreSnapshot, ThresholdConfig,
)
from app.models.program import (
    CoachBooking, CoachSlot, CorrectiveAction, DiagnosisRecord, PerfImportBatch,
    PolicyAttribution, Salon, SalonInvite, TrainingEnrollment, TrainingSession,
)

__all__ = [
    "Base", "utcnow",
    # 枚举
    "Role", "StudentStatus", "CustomerType", "OrphanStage", "OwnStage", "Tier",
    "Light", "DeliverableKind", "ReviewState", "ReportKind",
    # 主体
    "User", "Student", "StudentBaseline", "StudentStatusLog",
    # 客户
    "Customer", "CustomerStageLog", "OrphanAssignment",
    # 过程
    "WeeklyReport", "ActivityDetail", "Deliverable",
    # 培训 / 辅导 / 沙龙
    "TrainingSession", "TrainingEnrollment",
    "CoachSlot", "CoachBooking", "DiagnosisRecord", "CorrectiveAction",
    "Salon", "SalonInvite",
    # 业绩
    "PerfImportBatch", "PolicyAttribution",
    # 计算与运营
    "ThresholdConfig", "ScoreSnapshot", "AlertLog", "CalendarEntry", "NotificationLog",
    # AI 与输出
    "InsightReport", "KbQuery", "GeneratedReport",
]
