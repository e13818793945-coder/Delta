"""登录、登出、修改密码。"""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.deps import get_current_user
from app.models import User
from app.security import COOKIE_NAME, create_token, hash_password, verify_password
from app.templating import render

router = APIRouter()


@router.get("/login")
def login_page(request: Request):
    return render(request, "login.html", {"error": None})


@router.post("/login")
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.scalar(select(User).where(User.username == username.strip()))
    if not user or not user.is_active or not verify_password(password, user.password_hash):
        return render(request, "login.html", {"error": "用户名或密码不正确"})

    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(
        COOKIE_NAME,
        create_token(user.id, user.role.value),
        httponly=True,
        samesite="lax",
        max_age=settings.access_token_expire_minutes * 60,
    )
    return resp


@router.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE_NAME)
    return resp


@router.get("/password")
def password_page(request: Request, user: User = Depends(get_current_user)):
    return render(request, "password.html", {"user": user, "msg": None, "error": None})


@router.post("/password")
def change_password(
    request: Request,
    old: str = Form(...),
    new: str = Form(...),
    confirm: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = {"user": user, "msg": None, "error": None}
    if not verify_password(old, user.password_hash):
        ctx["error"] = "原密码不正确"
    elif len(new) < 8:
        ctx["error"] = "新密码至少 8 位"
    elif new != confirm:
        ctx["error"] = "两次输入的新密码不一致"
    else:
        user.password_hash = hash_password(new)
        db.commit()
        ctx["msg"] = "密码已更新"
    return render(request, "password.html", ctx)
