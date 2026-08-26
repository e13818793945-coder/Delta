"""双漏斗状态机（§04）。

两条漏斗各自独立，不合并计算总转化率——合并会掩盖真实卡点。
两条回退边（孤儿单拒绝、自有客户异议）是刻意保留的：
它们把「卡在哪一步、卡了几轮」变成可查询的数据。
"""
from datetime import date

from sqlalchemy.orm import Session

from app.models import Customer, CustomerStageLog, CustomerType, OrphanStage, OwnStage

ORPHAN_ORDER: list[OrphanStage] = [
    OrphanStage.PENDING,
    OrphanStage.ICEBROKEN,
    OrphanStage.REVIEWED,
    OrphanStage.SERVICED,
    OrphanStage.INTENT,
    OrphanStage.CLOSED,
]

OWN_ORDER: list[OwnStage] = [
    OwnStage.PENDING,
    OwnStage.TIERED,
    OwnStage.LOCKED,
    OwnStage.KYC_DONE,
    OwnStage.PLAN_DRAFT,
    OwnStage.PLAN_PRESENTED,
    OwnStage.CLOSED,
]

ORPHAN_LABELS = {
    OrphanStage.PENDING: "待建联",
    OrphanStage.ICEBROKEN: "已破冰",
    OrphanStage.REVIEWED: "保单检视完成",
    OrphanStage.SERVICED: "服务关系建立",
    OrphanStage.INTENT: "加保意向",
    OrphanStage.CLOSED: "成交",
}

OWN_LABELS = {
    OwnStage.PENDING: "待分层",
    OwnStage.TIERED: "A/B/C 已分层",
    OwnStage.LOCKED: "锁定 A 类",
    OwnStage.KYC_DONE: "KYC 完成",
    OwnStage.PLAN_DRAFT: "方案设计",
    OwnStage.PLAN_PRESENTED: "方案呈现",
    OwnStage.CLOSED: "成交 / 转介绍",
}

# 每一步的推进条件，展示在界面上，避免学员随手乱点
ORPHAN_TRIGGERS = {
    OrphanStage.ICEBROKEN: "首次接通",
    OrphanStage.REVIEWED: "已出具保单检视",
    OrphanStage.SERVICED: "续期或权益触达完成",
    OrphanStage.INTENT: "客户认同保障缺口",
    OrphanStage.CLOSED: "签单",
}
OWN_TRIGGERS = {
    OwnStage.TIERED: "分层表已提交",
    OwnStage.LOCKED: "教练核准为重点客户",
    OwnStage.KYC_DONE: "KYC 档经教练审核合格",
    OwnStage.PLAN_DRAFT: "方案初稿已提交",
    OwnStage.PLAN_PRESENTED: "方案已面呈客户",
    OwnStage.CLOSED: "签单或产生转介绍",
}


class StageError(ValueError):
    """非法的阶段流转。"""


def _order(ctype: CustomerType) -> list:
    return ORPHAN_ORDER if ctype == CustomerType.ORPHAN else OWN_ORDER


def labels_for(ctype: CustomerType) -> dict:
    return ORPHAN_LABELS if ctype == CustomerType.ORPHAN else OWN_LABELS


def stage_label(customer: Customer) -> str:
    if customer.ctype == CustomerType.ORPHAN:
        return ORPHAN_LABELS.get(customer.orphan_stage, "—")
    return OWN_LABELS.get(customer.own_stage, "—")


def current_stage(customer: Customer):
    return customer.orphan_stage if customer.ctype == CustomerType.ORPHAN else customer.own_stage


def allowed_next(customer: Customer) -> list:
    """可前进一步，或回退到任一更早阶段（拒绝 / 异议）。"""
    order = _order(customer.ctype)
    cur = current_stage(customer)
    if cur is None:
        return [order[0]]
    idx = order.index(cur)
    nxt = order[idx + 1 : idx + 2]
    return list(nxt) + order[:idx]


def transition(
    db: Session,
    customer: Customer,
    new_stage,
    *,
    source: str = "manual",
    occurred_on: date | None = None,
) -> CustomerStageLog:
    """执行一次阶段流转，写入变更日志，并累计回退计数。"""
    order = _order(customer.ctype)
    if new_stage not in order:
        raise StageError("阶段不属于该客户类型的漏斗")

    cur = current_stage(customer)
    if cur == new_stage:
        raise StageError("客户已处于该阶段")

    cur_idx = order.index(cur) if cur else -1
    new_idx = order.index(new_stage)
    if new_idx > cur_idx + 1:
        raise StageError(f"不能跳级：必须先完成「{labels_for(customer.ctype)[order[cur_idx + 1]]}」")

    is_regression = new_idx < cur_idx
    if is_regression:
        if customer.ctype == CustomerType.ORPHAN:
            customer.reject_count += 1
        else:
            customer.objection_rounds += 1

    if customer.ctype == CustomerType.ORPHAN:
        customer.orphan_stage = new_stage
    else:
        customer.own_stage = new_stage

    log = CustomerStageLog(
        customer_id=customer.id,
        student_id=customer.student_id,
        ctype=customer.ctype,
        old_stage=cur.value if cur else None,
        new_stage=new_stage.value,
        is_regression=is_regression,
        source=source,
        occurred_on=occurred_on or date.today(),
    )
    db.add(log)
    return log


def funnel_counts(customers: list[Customer], ctype: CustomerType) -> list[dict]:
    """按阶段汇总人数，并给出相对首阶段的留存率。"""
    order = _order(ctype)
    labels = labels_for(ctype)
    subset = [c for c in customers if c.ctype == ctype]
    total = len(subset)
    rows = []
    for stage in order:
        cur = current_stage_of(subset, stage)
        reached = sum(1 for c in subset if _reached(c, stage, order))
        rows.append(
            {
                "stage": stage.value,
                "label": labels[stage],
                "count": cur,
                "reached": reached,
                "rate": round(reached / total * 100, 1) if total else 0.0,
            }
        )
    return rows


def current_stage_of(subset: list[Customer], stage) -> int:
    return sum(1 for c in subset if current_stage(c) == stage)


def _reached(customer: Customer, stage, order: list) -> bool:
    cur = current_stage(customer)
    if cur is None:
        return False
    return order.index(cur) >= order.index(stage)
