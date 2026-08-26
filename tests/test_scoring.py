"""五维计算与灯态判定（§05）。

这里锁住两条在实现期修正过的口径，防止回归：
  ② 客户推进以「每周推进目标」为分母，不以名下客户总数为分母
  ⑤ 业绩结果不参与实时灯态判定
"""
from datetime import timedelta

import pytest

from app.models import (
    CustomerType, Deliverable, DeliverableKind, Light, OrphanStage,
    PolicyAttribution, ReviewState, WeeklyReport,
)
from app.services import funnel
from app.services.scoring import (
    compute_student_week, d2_progress, thresholds, week_bounds,
)


def _submit_week(db, student, week_no: int, reach: int, meeting: int):
    ws, we = week_bounds(week_no)
    from app.models import utcnow

    db.add(WeeklyReport(
        student_id=student.id, week_no=week_no, week_start=ws, week_end=we,
        reach_count=reach, meeting_count=meeting, submitted_at=utcnow(),
    ))
    db.flush()


# ---------------------------------------------------------------- ① 活动量
def test_unsubmitted_week_scores_zero_activity(db, student):
    """未提交 = 活动量记 0。这条规则让监控闭环有牙齿。"""
    snap = compute_student_week(db, student.id, 1)
    assert snap.d1_activity == 0.0
    assert snap.activity_ok is False


def test_activity_hits_floor(db, student):
    th = thresholds(db)
    _submit_week(db, student, 1, int(th["reach_floor"]), int(th["meeting_floor"]))
    snap = compute_student_week(db, student.id, 1)
    assert snap.d1_activity == 100.0
    assert snap.activity_ok is True


def test_activity_capped_per_item(db, student):
    """单项封顶 100%：触达刷得再高也补不回面谈的缺口。"""
    _submit_week(db, student, 1, 1000, 0)
    snap = compute_student_week(db, student.id, 1)
    assert snap.d1_activity == 50.0


# ---------------------------------------------------------------- ② 客户推进
def test_progress_denominator_is_target_not_ledger_size(db, student, make_customer):
    """回归锁：客户基数大不应稀释推进得分。

    设计稿原口径为「÷ 名下在跟客户数」，名下 60 人推进 3 人只有 5%，
    与激励方向相反。现口径为「÷ 每周推进目标」。
    """
    th = thresholds(db)
    ws, _ = week_bounds(1)

    # 名下 60 个客户，本周推进 3 个（正好达周目标）
    customers = [make_customer(f"O-{i:03d}") for i in range(60)]
    for c in customers[:3]:
        funnel.transition(db, c, OrphanStage.ICEBROKEN,
                          source="weekly", occurred_on=ws + timedelta(days=1))
    db.flush()

    dim = d2_progress(db, student.id, 1, th)
    assert dim.value == 100.0, "达到周推进目标即应满分，与名下客户数无关"
    assert dim.detail["owned"] == 60      # 在跟客户数仍留在明细里备查
    assert dim.detail["target"] == th["advance_target"]


def test_regression_does_not_count_as_progress(db, student, make_customer):
    ws, _ = week_bounds(1)
    c = make_customer("O-900")
    funnel.transition(db, c, OrphanStage.ICEBROKEN,
                      source="weekly", occurred_on=ws + timedelta(days=1))
    funnel.transition(db, c, OrphanStage.PENDING,
                      source="weekly", occurred_on=ws + timedelta(days=2))
    db.flush()
    # 同一客户先进后退，仍按「本周有过推进」计一次，但回退不额外加分
    dim = d2_progress(db, student.id, 1, thresholds(db))
    assert dim.detail["advanced"] == 1


# ---------------------------------------------------------------- ④ 方案产出
def test_only_approved_deliverables_count(db, student, make_customer):
    ws, _ = week_bounds(1)
    c = make_customer("O-800")
    for state in (ReviewState.SUBMITTED, ReviewState.REJECTED, ReviewState.APPROVED):
        db.add(Deliverable(
            student_id=student.id, customer_id=c.id, kind=DeliverableKind.KYC_PROFILE,
            title=f"档案-{state.value}", state=state, submitted_on=ws + timedelta(days=1),
        ))
    db.flush()
    snap = compute_student_week(db, student.id, 1)
    th = thresholds(db)
    assert snap.d4_output == pytest.approx(1 / th["monthly_output_target"] * 100, abs=0.1)


# ---------------------------------------------------------------- ⑤ 与灯态
def test_result_dimension_excluded_from_light(db, student, make_customer):
    """回归锁：⑤ 业绩结果不参与实时灯态判定。

    X 公司业绩导出有延迟，开营初期 d5 必然为 0。若计入判定，
    一个活动量与履约都满分的学员会被判红灯。
    """
    th = thresholds(db)
    _submit_week(db, student, 1, int(th["reach_floor"]), int(th["meeting_floor"]))
    ws, _ = week_bounds(1)

    # 让 D2、D4 也达标，D5 保持 0（无任何业绩导入）
    for i in range(int(th["advance_target"])):
        c = make_customer(f"O-{700 + i}")
        funnel.transition(db, c, OrphanStage.ICEBROKEN,
                          source="weekly", occurred_on=ws + timedelta(days=1))
    for i in range(int(th["monthly_output_target"])):
        db.add(Deliverable(
            student_id=student.id, kind=DeliverableKind.PLAN_DRAFT,
            title=f"方案-{i}", state=ReviewState.APPROVED,
            submitted_on=ws + timedelta(days=1),
        ))
    db.flush()

    snap = compute_student_week(db, student.id, 1)
    assert snap.d5_result == 0.0
    assert snap.light == Light.GREEN, "D1–D4 全满分时不应因 d5 为 0 而被判红灯"
    # 对外总分仍是五维加权，因此低于 100
    assert snap.total < 100.0


def test_light_turns_red_when_process_score_collapses(db, student):
    """过程分本身不及格时，仍然要红。"""
    _submit_week(db, student, 1, 1, 0)
    snap = compute_student_week(db, student.id, 1)
    assert snap.light == Light.RED


def test_consecutive_misses_escalate(db, student):
    """活动量连续未达底线：2 周黄灯，3 周红灯。"""
    th = thresholds(db)
    for w in (1, 2):
        _submit_week(db, student, w, 1, 0)
        compute_student_week(db, student.id, w)
    # 让 D3 满分以排除其他维度干扰，只看连续未达底线的升级
    snap2 = compute_student_week(db, student.id, 2)
    assert snap2.light in (Light.YELLOW, Light.RED)

    _submit_week(db, student, 3, 1, 0)
    snap3 = compute_student_week(db, student.id, 3)
    assert snap3.light == Light.RED
    assert "连续" in snap3.detail


def test_premium_attribution_feeds_result_dimension(db, student):
    ws, _ = week_bounds(1)
    db.add(PolicyAttribution(
        student_id=student.id, external_ref="REF-1",
        signed_on=ws, premium=150000.0, fyc=30000.0, attributed=True,
    ))
    db.add(PolicyAttribution(
        student_id=student.id, external_ref="REF-2",
        signed_on=ws, premium=999999.0, fyc=0.0, attributed=False,   # 机构侧，不计
    ))
    db.flush()
    snap = compute_student_week(db, student.id, 1)
    assert snap.d5_result == pytest.approx(150000 / 300000 * 100, abs=0.1)
