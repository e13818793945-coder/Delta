"""请求级依赖：当前用户、角色守卫、数据可见范围。

可见范围直接对应 §07 权限矩阵：
  学员   → 仅自己
  教练   → 所辖学员（Student.coach_id）
  项目经理 / 保司内勤 / 管理员 → 全体
"""
from collections.abc import Callable, Sequence

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Role, Student, User
from app.security import COOKIE_NAME, decode_token


class RedirectToLogin(Exception):
    """未登录时由全局异常处理器转为 302，而不是抛 401 给浏览器。"""


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise RedirectToLogin
    payload = decode_token(token)
    if not payload:
        raise RedirectToLogin
    user = db.get(User, int(payload["sub"]))
    if not user or not user.is_active:
        raise RedirectToLogin
    return user


def require_roles(*roles: Role) -> Callable[..., User]:
    def guard(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "无权访问该功能")
        return user

    return guard


# 常用组合
require_admin = require_roles(Role.ADMIN)
require_manager = require_roles(Role.MANAGER, Role.ADMIN)
require_coach = require_roles(Role.COACH, Role.MANAGER, Role.ADMIN)
require_student = require_roles(Role.STUDENT)
require_staff = require_roles(Role.COACH, Role.MANAGER, Role.ADMIN, Role.INSURER)


def visible_student_ids(db: Session, user: User) -> list[int] | None:
    """返回该用户可见的学员 id 列表；None 表示全体可见。"""
    if user.role == Role.STUDENT:
        sid = db.scalar(select(Student.id).where(Student.user_id == user.id))
        return [sid] if sid else []
    if user.role == Role.COACH:
        return list(db.scalars(select(Student.id).where(Student.coach_id == user.id)))
    return None


def scope_students(db: Session, user: User) -> Sequence[Student]:
    ids = visible_student_ids(db, user)
    stmt = select(Student)
    if ids is not None:
        stmt = stmt.where(Student.id.in_(ids or [-1]))
    return list(db.scalars(stmt.order_by(Student.code)))


def current_student(db: Session, user: User) -> Student:
    if user.role != Role.STUDENT:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "该功能仅对学员开放")
    student = db.scalar(select(Student).where(Student.user_id == user.id))
    if not student:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "当前账号未绑定学员档案")
    return student


def assert_can_see_student(db: Session, user: User, student_id: int) -> None:
    ids = visible_student_ids(db, user)
    if ids is not None and student_id not in ids:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "超出可见范围")
