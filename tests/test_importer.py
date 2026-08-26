"""导入的脱敏边界与沙龙归因规则（§03、遗留问题 2）。"""
from datetime import date, timedelta

import pytest

from app.config import settings
from app.models import Customer, CustomerType, PolicyAttribution, Salon, SalonInvite
from app.services import importer


def _csv(text: str) -> bytes:
    return text.encode("utf-8")


# ---------------------------------------------------------------- 脱敏边界
@pytest.mark.parametrize("header", ["姓名", "手机号", "身份证", "保单号", "phone", "policy_no"])
def test_forbidden_headers_reject_whole_file(header):
    """含身份字段的文件整份拒绝，而不是静默丢列。"""
    with pytest.raises(ValueError, match="脱敏边界"):
        importer.read_rows(_csv(f"客户编号,{header}\nC-1,张三\n"), "x.csv")


def test_clean_headers_pass():
    rows = importer.read_rows(_csv("客户编号,称呼,保费\nC-1,张先生,50000\n"), "x.csv")
    assert rows[0]["客户编号"] == "C-1"


def test_gbk_encoded_csv_is_readable():
    content = "客户编号,称呼\nC-2,李女士\n".encode("gbk")
    rows = importer.read_rows(content, "x.csv")
    assert rows[0]["称呼"] == "李女士"


# ---------------------------------------------------------------- 名单与台账
def test_import_students_rejects_duplicate_code(db):
    rows = [
        {"学员编号": "S001", "姓名": "甲", "登录名": "u1"},
        {"学员编号": "S001", "姓名": "乙", "登录名": "u2"},
    ]
    res = importer.import_students(db, rows)
    assert res.ok == 1 and res.failed == 1
    assert "已存在" in res.errors[0]


def test_import_orphans_requires_known_student(db, student):
    rows = [
        {"客户编号": "O-1", "归属学员": "S001", "保费": "80000"},
        {"客户编号": "O-2", "归属学员": "S999"},
    ]
    res = importer.import_orphans(db, rows, batch="B1")
    assert res.ok == 1 and res.failed == 1
    c = db.query(Customer).filter_by(code="O-1").one()
    assert c.ctype == CustomerType.ORPHAN and c.policy_premium == 80000.0


# ---------------------------------------------------------------- 沙龙归因
def _salon(db):
    s = Salon(seq=1, title="年度检视", audience="孤儿单", held_on=settings.cohort_start)
    db.add(s)
    db.flush()
    return s


def test_salon_sale_attributed_only_when_on_invite_list(db, student, make_customer):
    """遗留问题 2：沙龙不限学员客户参加，只有邀约名单上的成交才归个人。"""
    salon = _salon(db)
    invited = make_customer("O-100")
    walk_in = make_customer("O-200")
    db.add(SalonInvite(salon_id=salon.id, student_id=student.id, customer_id=invited.id))
    db.flush()

    rows = [
        {"流水号": "R1", "学员编号": "S001", "客户编号": "O-100",
         "签单日期": str(settings.cohort_start), "保费": "200000", "沙龙场次": "1"},
        {"流水号": "R2", "学员编号": "S001", "客户编号": "O-200",
         "签单日期": str(settings.cohort_start), "保费": "300000", "沙龙场次": "1"},
    ]
    res = importer.import_performance(
        db, rows, "perf.csv", (settings.cohort_start, settings.cohort_end), None
    )
    assert res.ok == 2

    r1 = db.query(PolicyAttribution).filter_by(external_ref="R1").one()
    r2 = db.query(PolicyAttribution).filter_by(external_ref="R2").one()
    assert r1.attributed is True
    assert r2.attributed is False
    assert "非该学员邀约" in r2.attribution_note


def test_non_salon_sale_is_attributed(db, student):
    """不带沙龙场次的常规成交，正常归因。"""
    rows = [{"流水号": "R9", "学员编号": "S001",
             "签单日期": str(settings.cohort_start), "保费": "100000"}]
    importer.import_performance(
        db, rows, "perf.csv", (settings.cohort_start, settings.cohort_end), None
    )
    assert db.query(PolicyAttribution).filter_by(external_ref="R9").one().attributed is True


def test_duplicate_external_ref_is_skipped(db, student):
    rows = [{"流水号": "R1", "学员编号": "S001",
             "签单日期": str(settings.cohort_start), "保费": "100000"}]
    period = (settings.cohort_start, settings.cohort_end)
    importer.import_performance(db, rows, "a.csv", period, None)
    res = importer.import_performance(db, rows, "b.csv", period, None)
    assert res.ok == 0 and res.failed == 1
    assert "已导入过" in res.errors[0]


def test_duplicate_ref_within_one_file_is_reported_not_crashed(db, student):
    """同一文件内重复流水号应记为失败行，而不是让整批导入崩溃。"""
    rows = [
        {"流水号": "R1", "学员编号": "S001",
         "签单日期": str(settings.cohort_start), "保费": "100000"},
        {"流水号": "R1", "学员编号": "S001",
         "签单日期": str(settings.cohort_start), "保费": "200000"},
    ]
    res = importer.import_performance(
        db, rows, "perf.csv", (settings.cohort_start, settings.cohort_end), None
    )
    assert res.ok == 1 and res.failed == 1
    assert db.query(PolicyAttribution).filter_by(external_ref="R1").count() == 1
