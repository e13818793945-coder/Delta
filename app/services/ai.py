"""AI 能力：一客一策洞察报告 + 知识助手问答（§01 决策：一期只接这两项）。

§03 约束：输入仅为脱敏结构化 KYC 字段，报告抬头只能是客户编号。
遗留问题 7：AI 未启用或调用失败时自动降级为人工模式，不阻断业务流程。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Customer, Deliverable, InsightReport, KbQuery, User, utcnow

log = logging.getLogger("peipao.ai")

INSIGHT_SYSTEM = """你是一位资深保险客户经营顾问，为代理人撰写「一客一策」洞察报告。

严格约束：
1. 你收到的客户资料已脱敏，只有客户编号，没有姓名与联系方式。报告抬头必须使用客户编号。
2. 不要编造资料中没有的信息。资料缺失处，明确写出「待补充」并说明为什么这项重要。
3. 报告面向的是要去见客户的代理人，写他能直接用的东西，不写正确但无法执行的套话。

报告结构：
一、客户画像速览
二、需求缺口判断（按优先级排序，每项说明判断依据）
三、切入策略与开场话术（给出可直接使用的表述）
四、可能的异议与应对
五、下一步动作清单（3 条以内，具体到本周可做）
六、信息补充清单（还需要问到什么）"""

KB_SYSTEM = """你是保险专家智囊团的知识助手，服务对象是正在陪跑训练营的绩优代理人。

回答要求：
1. 可理解、可表达、可转化为服务触点——代理人要能把你的回答转述给客户。
2. 涉及法律、税务、监管的判断，说明依据与适用边界，不确定处明确标注。
3. 不承诺收益，不做违反保险销售规范的表述。
4. 先给结论，再给依据，最后给一段可直接对客户说的话术参考。"""


def ai_available() -> bool:
    return bool(settings.ai_enabled and settings.ai_api_key)


def _client():
    import anthropic

    kwargs = {"api_key": settings.ai_api_key}
    if settings.ai_base_url:
        kwargs["base_url"] = settings.ai_base_url
    return anthropic.Anthropic(**kwargs)


def _ask(system: str, prompt: str, max_tokens: int = 16000) -> str:
    """单次调用。异常在此收敛为 RuntimeError，由调用方决定如何降级。"""
    import anthropic

    try:
        client = _client()
        resp = client.messages.create(
            model=settings.ai_model,
            max_tokens=max_tokens,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        if resp.stop_reason == "refusal":
            detail = getattr(resp, "stop_details", None)
            raise RuntimeError(f"模型拒绝生成：{getattr(detail, 'category', '未知原因')}")
        return "\n".join(b.text for b in resp.content if b.type == "text").strip()
    except anthropic.AuthenticationError:
        raise RuntimeError("AI 密钥无效，请检查 AI_API_KEY")
    except anthropic.RateLimitError:
        raise RuntimeError("AI 服务限流，请稍后重试")
    except anthropic.APIStatusError as exc:
        raise RuntimeError(f"AI 服务返回错误 {exc.status_code}")
    except anthropic.APIConnectionError:
        raise RuntimeError("无法连接 AI 服务，请检查网络或出境策略")


# ---------------------------------------------------------------- 洞察报告
def _build_prompt(customer: Customer, kyc: Deliverable | None) -> str:
    lines = [
        f"客户编号：{customer.code}",
        f"客户类型：{'孤儿单客户' if customer.ctype.value == 'orphan' else '自有存量客户'}",
        f"当前分层：{customer.tier.value if customer.tier else '未分层'}",
        f"当前经营阶段：{customer.stage or '未开始'}",
    ]
    if customer.policy_premium:
        lines.append(f"在保保费档位：{customer.policy_premium} 元")
    if customer.policy_due:
        lines.append(f"保单到期/缴费日：{customer.policy_due}")
    if customer.vip_level:
        lines.append(f"VIP 等级：{customer.vip_level}")
    if customer.has_addon_history:
        lines.append("有过加保记录：是")
    if customer.reject_count:
        lines.append(f"历史拒绝次数：{customer.reject_count}")
    if customer.objection_rounds:
        lines.append(f"方案异议轮次：{customer.objection_rounds}")
    if customer.tags:
        lines.append(f"标签：{customer.tags}")
    if customer.note:
        lines.append(f"经营备注：{customer.note}")

    if kyc and kyc.content:
        lines.append("\n结构化 KYC 资料：")
        try:
            data = json.loads(kyc.content)
            for k, v in data.items():
                if v not in (None, "", []):
                    lines.append(f"  {k}：{v}")
        except (json.JSONDecodeError, AttributeError):
            lines.append(kyc.content)
    else:
        lines.append("\n（尚未提交结构化 KYC 资料，请在报告中指出这对判断的影响）")

    lines.append("\n请据此撰写这位客户的一客一策洞察报告。")
    return "\n".join(lines)


def generate_insight(
    db: Session, customer: Customer, kyc: Deliverable | None = None
) -> InsightReport:
    """生成洞察报告。AI 不可用时创建 manual 占位，交由教练人工出具。"""
    report = InsightReport(
        customer_id=customer.id,
        student_id=customer.student_id,
        deliverable_id=kyc.id if kyc else None,
        mode="ai" if ai_available() else "manual",
    )
    db.add(report)

    if not ai_available():
        report.status = "pending"
        report.content = (
            "AI 洞察报告未启用（降级为人工模式）。\n\n"
            "本条已进入教练待办队列，请由教练依据 KYC 资料人工出具洞察报告。\n"
            "启用方式：在 .env 中设置 AI_ENABLED=true 并填入 AI_API_KEY。"
        )
        db.commit()
        return report

    try:
        report.content = _ask(INSIGHT_SYSTEM, _build_prompt(customer, kyc))
        report.status = "done"
        report.generated_at = utcnow()
    except RuntimeError as exc:
        log.warning("洞察报告生成失败 customer=%s: %s", customer.code, exc)
        report.status = "failed"
        report.mode = "manual"
        report.error = str(exc)[:200]
        report.content = f"AI 生成失败：{exc}\n\n已降级为人工模式，请教练接手出具。"

    db.commit()
    return report


# ---------------------------------------------------------------- 知识助手
CATEGORIES = ["客户案例分析", "专业知识解答", "产品逻辑梳理", "面谈策略建议", "市场热点应对"]


def ask_kb(db: Session, user: User, category: str, question: str) -> KbQuery:
    """知识助手问答。一期只做问答，专家工单二期再上。"""
    entry = KbQuery(
        user_id=user.id,
        category=category if category in CATEGORIES else CATEGORIES[1],
        question=question,
        mode="ai" if ai_available() else "manual",
    )
    db.add(entry)

    if not ai_available():
        entry.answer = (
            "知识助手未启用。请将该问题发至专家赋能群，由主理人判断类型后对接领域专家解答。\n"
            "（一期决策：专家提问工单二期再做，当前仍走微信群。）"
        )
        db.commit()
        return entry

    try:
        entry.answer = _ask(KB_SYSTEM, f"【{entry.category}】{question}", max_tokens=8000)
    except RuntimeError as exc:
        entry.mode = "manual"
        entry.answer = f"AI 暂不可用（{exc}）。请转发至专家赋能群人工解答。"

    db.commit()
    return entry
