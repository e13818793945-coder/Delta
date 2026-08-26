"""批量导入：入营名单、孤儿单台账、业绩归因（§03、§09）。

统一走 CSV / XLSX。所有导入都在脱敏边界之内——
含姓名、手机、证件号、保单号的列会被显式拒绝，而不是静默丢弃。
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Customer, CustomerType, OrphanAssignment, OrphanStage, OwnStage,
    PerfImportBatch, PolicyAttribution, Role, Salon, SalonInvite, Student, Tier, User,
)
from app.security import hash_password

# 脱敏边界：这些字段一旦出现在表头，整份文件拒绝导入。
FORBIDDEN_HEADERS = {
    "姓名", "客户姓名", "name", "手机", "手机号", "电话", "phone", "mobile",
    "身份证", "证件号", "idcard", "id_card", "保单号", "policy_no", "policyno",
}


@dataclass
class ImportResult:
    total: int = 0
    ok: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    batch_id: int | None = None

    def fail(self, row_no: int, msg: str) -> None:
        self.failed += 1
        if len(self.errors) < 50:
            self.errors.append(f"第 {row_no} 行：{msg}")


def read_rows(content: bytes, filename: str) -> list[dict[str, str]]:
    """解析 CSV 或 XLSX，返回统一的 dict 列表，并做脱敏边界校验。"""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        rows = _read_xlsx(content)
    else:
        rows = _read_csv(content)
    if rows:
        bad = {h for h in rows[0] if h.strip().lower() in FORBIDDEN_HEADERS}
        if bad:
            raise ValueError(
                f"文件包含越过脱敏边界的字段：{'、'.join(sorted(bad))}。"
                "请在 X 公司侧移除这些列后再导入。"
            )
    return rows


def _read_csv(content: bytes) -> list[dict[str, str]]:
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("无法识别文件编码，请另存为 UTF-8 或 GBK 的 CSV")
    return [dict(r) for r in csv.DictReader(io.StringIO(text))]


def _read_xlsx(content: bytes) -> list[dict[str, str]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    try:
        headers = [str(h).strip() if h is not None else "" for h in next(it)]
    except StopIteration:
        return []
    out = []
    for row in it:
        if row is None or all(c is None for c in row):
            continue
        out.append({headers[i]: _cell(row[i]) if i < len(row) else "" for i in range(len(headers))})
    return out


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v).strip()


def _pick(row: dict, *names: str) -> str:
    for n in names:
        for k, v in row.items():
            if k and k.strip().lower() == n.lower():
                return (v or "").strip()
    return ""


def _to_float(s: str) -> float:
    try:
        return float(str(s).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def _to_date(s: str) -> date | None:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- 入营名单
def import_students(db: Session, rows: list[dict], default_password: str = "peipao@2026") -> ImportResult:
    """§01 决策：选拔线下完成，系统只做名单录入。

    表头：学员编号 / 姓名 / 登录名 / 手机 / 邮箱 / 机构 / 入司日期 / 职级 / 教练 / 保费目标 / 件数目标
    """
    res = ImportResult()
    coaches = {u.display_name: u.id for u in db.scalars(select(User).where(User.role == Role.COACH))}

    for i, row in enumerate(rows, start=2):
        res.total += 1
        code = _pick(row, "学员编号", "code")
        name = _pick(row, "姓名", "display_name", "name")
        if not code or not name:
            res.fail(i, "缺少学员编号或姓名")
            continue
        if db.scalar(select(Student).where(Student.code == code)):
            res.fail(i, f"学员编号 {code} 已存在")
            continue

        username = _pick(row, "登录名", "username") or code.lower()
        if db.scalar(select(User).where(User.username == username)):
            res.fail(i, f"登录名 {username} 已被占用")
            continue

        user = User(
            username=username,
            display_name=name,
            password_hash=hash_password(default_password),
            role=Role.STUDENT,
            phone=_pick(row, "手机", "phone") or None,
            email=_pick(row, "邮箱", "email") or None,
        )
        db.add(user)
        db.flush()

        db.add(
            Student(
                user_id=user.id,
                coach_id=coaches.get(_pick(row, "教练", "coach")),
                code=code,
                branch=_pick(row, "机构", "branch") or None,
                join_date=_to_date(_pick(row, "入司日期", "join_date")),
                rank=_pick(row, "职级", "rank") or None,
                target_premium=_to_float(_pick(row, "保费目标", "target_premium")),
                target_policies=int(_to_float(_pick(row, "件数目标", "target_policies"))),
            )
        )
        db.flush()   # 让同批次后续行的重复校验能看到这一条
        res.ok += 1

    db.commit()
    return res


# ---------------------------------------------------------------- 孤儿单台账
def import_orphans(db: Session, rows: list[dict], batch: str = "") -> ImportResult:
    """§01 决策：不做分配引擎，只做台账与进展追踪。归属列直接给定。"""
    res = ImportResult()
    students = {s.code: s for s in db.scalars(select(Student))}

    for i, row in enumerate(rows, start=2):
        res.total += 1
        code = _pick(row, "客户编号", "code")
        if not code:
            res.fail(i, "缺少客户编号")
            continue
        if db.scalar(select(Customer).where(Customer.code == code)):
            res.fail(i, f"客户编号 {code} 已存在")
            continue

        owner_code = _pick(row, "归属学员", "student_code")
        student = students.get(owner_code)
        if owner_code and not student:
            res.fail(i, f"找不到学员编号 {owner_code}")
            continue

        customer = Customer(
            code=code,
            student_id=student.id if student else None,
            ctype=CustomerType.ORPHAN,
            alias=_pick(row, "称呼", "alias") or None,
            orphan_stage=OrphanStage.PENDING,
            policy_premium=_to_float(_pick(row, "保费", "premium")) or None,
            policy_due=_to_date(_pick(row, "到期日", "due")),
            vip_level=_pick(row, "VIP等级", "vip") or None,
            has_addon_history=_pick(row, "加保记录", "addon") in ("是", "1", "true", "Y", "y"),
            note=_pick(row, "备注", "note") or None,
        )
        db.add(customer)
        db.flush()

        if student:
            db.add(
                OrphanAssignment(
                    customer_id=customer.id, student_id=student.id, batch=batch or None
                )
            )
        res.ok += 1

    db.commit()
    return res


# ---------------------------------------------------------------- 自有客户
def import_own_customers(db: Session, rows: list[dict], student: Student) -> ImportResult:
    """学员自己录入的存量客户（≥30 人）。"""
    res = ImportResult()
    tier_map = {"A": Tier.A, "B": Tier.B, "C": Tier.C}

    for i, row in enumerate(rows, start=2):
        res.total += 1
        code = _pick(row, "客户编号", "code")
        if not code:
            res.fail(i, "缺少客户编号")
            continue
        if db.scalar(select(Customer).where(Customer.code == code)):
            res.fail(i, f"客户编号 {code} 已存在")
            continue

        tier = tier_map.get(_pick(row, "分层", "tier").upper())
        db.add(
            Customer(
                code=code,
                student_id=student.id,
                ctype=CustomerType.OWN,
                alias=_pick(row, "称呼", "alias") or None,
                tier=tier,
                own_stage=OwnStage.TIERED if tier else OwnStage.PENDING,
                tags=_pick(row, "标签", "tags") or None,
                note=_pick(row, "备注", "note") or None,
            )
        )
        res.ok += 1

    db.commit()
    return res


# ---------------------------------------------------------------- 业绩归因
def import_performance(
    db: Session, rows: list[dict], filename: str, period: tuple[date, date], operator_id: int | None
) -> ImportResult:
    """遗留问题 2 的归因规则在此实装：

    只有出现在该学员沙龙邀约名单上的客户，其成交才归因于该学员；
    非邀约客户的成交计入机构侧（attributed=False），不进个人五维。
    """
    res = ImportResult()
    batch = PerfImportBatch(
        filename=filename, period_start=period[0], period_end=period[1], operator_id=operator_id
    )
    db.add(batch)
    db.flush()

    students = {s.code: s for s in db.scalars(select(Student))}
    customers = {c.code: c for c in db.scalars(select(Customer))}

    for i, row in enumerate(rows, start=2):
        res.total += 1
        ref = _pick(row, "流水号", "external_ref", "ref")
        if not ref:
            res.fail(i, "缺少流水号")
            continue
        if db.scalar(select(PolicyAttribution).where(PolicyAttribution.external_ref == ref)):
            res.fail(i, f"流水号 {ref} 已导入过")
            continue

        student = students.get(_pick(row, "学员编号", "student_code"))
        if not student:
            res.fail(i, "找不到对应学员编号")
            continue

        signed = _to_date(_pick(row, "签单日期", "signed_on"))
        if not signed:
            res.fail(i, "签单日期格式无法识别")
            continue

        cust_code = _pick(row, "客户编号", "customer_code")
        customer = customers.get(cust_code) if cust_code else None

        salon_id, attributed, note = None, True, None
        salon_seq = _pick(row, "沙龙场次", "salon_seq")
        if salon_seq:
            salon = db.scalar(select(Salon).where(Salon.seq == int(_to_float(salon_seq))))
            if salon:
                salon_id = salon.id
                invite = None
                if customer:
                    invite = db.scalar(
                        select(SalonInvite).where(
                            SalonInvite.salon_id == salon.id,
                            SalonInvite.customer_id == customer.id,
                            SalonInvite.student_id == student.id,
                        )
                    )
                if not invite:
                    attributed = False
                    note = "非该学员邀约名单上的客户，计入机构侧"

        db.add(
            PolicyAttribution(
                batch_id=batch.id,
                student_id=student.id,
                customer_id=customer.id if customer else None,
                external_ref=ref,
                signed_on=signed,
                premium=_to_float(_pick(row, "保费", "premium")),
                fyc=_to_float(_pick(row, "FYC", "fyc")),
                product=_pick(row, "产品", "product") or None,
                salon_id=salon_id,
                attributed=attributed,
                attribution_note=note,
            )
        )
        db.flush()   # 同上：同批次内重复流水号必须在这一行就被拦下
        res.ok += 1

    batch.row_total, batch.row_ok, batch.row_failed = res.total, res.ok, res.failed
    if res.errors:
        batch.note = "\n".join(res.errors[:20])
    db.commit()
    res.batch_id = batch.id
    return res
