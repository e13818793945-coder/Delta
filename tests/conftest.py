"""测试夹具：每个测试跑在独立的内存库上。"""
import os
import tempfile
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("SECRET_KEY", "test-secret")

from app.models import (  # noqa: E402
    Base, Customer, CustomerType, OrphanStage, OwnStage, Role, Student, Tier, User,
)
from app.security import hash_password  # noqa: E402
from app.services.scoring import ensure_thresholds  # noqa: E402


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, future=True)()
    ensure_thresholds(session)
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def student(db) -> Student:
    user = User(
        username="s001", display_name="测试学员",
        password_hash=hash_password("pw"), role=Role.STUDENT,
    )
    db.add(user)
    db.flush()
    s = Student(user_id=user.id, code="S001", target_premium=300000.0)
    db.add(s)
    db.flush()
    return s


@pytest.fixture
def make_customer(db, student):
    def _make(code: str, ctype: CustomerType = CustomerType.ORPHAN) -> Customer:
        c = Customer(
            code=code, student_id=student.id, ctype=ctype,
            orphan_stage=OrphanStage.PENDING if ctype == CustomerType.ORPHAN else None,
            own_stage=OwnStage.PENDING if ctype == CustomerType.OWN else None,
            tier=Tier.A if ctype == CustomerType.OWN else None,
        )
        db.add(c)
        db.flush()
        return c

    return _make
