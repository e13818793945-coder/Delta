"""双漏斗状态机（§04）。"""
import pytest

from app.models import CustomerStageLog, CustomerType, OrphanStage, OwnStage
from app.services import funnel


def test_advance_one_step(db, make_customer):
    c = make_customer("O-1")
    funnel.transition(db, c, OrphanStage.ICEBROKEN)
    db.flush()
    assert c.orphan_stage == OrphanStage.ICEBROKEN
    assert db.query(CustomerStageLog).count() == 1


def test_cannot_skip_a_stage(db, make_customer):
    c = make_customer("O-2")
    with pytest.raises(funnel.StageError, match="不能跳级"):
        funnel.transition(db, c, OrphanStage.CLOSED)
    assert c.orphan_stage == OrphanStage.PENDING


def test_regression_counts_rejections(db, make_customer):
    c = make_customer("O-3")
    funnel.transition(db, c, OrphanStage.ICEBROKEN)
    funnel.transition(db, c, OrphanStage.REVIEWED)
    funnel.transition(db, c, OrphanStage.PENDING)   # 客户拒绝，回退
    db.flush()
    assert c.reject_count == 1
    assert db.query(CustomerStageLog).filter_by(is_regression=True).count() == 1


def test_objection_rounds_on_own_funnel(db, make_customer):
    c = make_customer("C-1", CustomerType.OWN)
    for stage in (OwnStage.TIERED, OwnStage.LOCKED, OwnStage.KYC_DONE,
                  OwnStage.PLAN_DRAFT, OwnStage.PLAN_PRESENTED):
        funnel.transition(db, c, stage)
    funnel.transition(db, c, OwnStage.PLAN_DRAFT)   # 异议，退回改方案
    assert c.objection_rounds == 1
    assert c.reject_count == 0


def test_stage_must_belong_to_own_funnel(db, make_customer):
    c = make_customer("O-4")
    with pytest.raises(funnel.StageError, match="不属于该客户类型"):
        funnel.transition(db, c, OwnStage.LOCKED)


def test_funnel_counts_are_independent(db, make_customer):
    a = make_customer("O-5")
    b = make_customer("C-2", CustomerType.OWN)
    funnel.transition(db, a, OrphanStage.ICEBROKEN)
    rows = funnel.funnel_counts([a, b], CustomerType.ORPHAN)
    reached = {r["stage"]: r["reached"] for r in rows}
    assert reached["icebroken"] == 1        # 只统计孤儿单，自有客户不混入
    assert reached["reviewed"] == 0
