"""Jinja2 环境与全局过滤器。"""
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, settings
from app.models import Light, Role
from app.services.funnel import stage_label
from app.services.scoring import current_week

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))

ROLE_LABEL = {
    Role.STUDENT: "学员", Role.COACH: "教练", Role.MANAGER: "项目经理",
    Role.INSURER: "保司内勤", Role.ADMIN: "系统管理员",
}
LIGHT_LABEL = {Light.GREEN: "绿灯", Light.YELLOW: "黄灯", Light.RED: "红灯"}


def money(v) -> str:
    try:
        return f"{float(v):,.0f}"
    except (TypeError, ValueError):
        return "0"


def pct(v) -> str:
    try:
        return f"{float(v):.1f}%"
    except (TypeError, ValueError):
        return "0.0%"


def dt(v, fmt: str = "%m-%d %H:%M") -> str:
    return v.strftime(fmt) if v else "—"


templates.env.filters.update(money=money, pct=pct, dt=dt, stage_label=stage_label)
templates.env.globals.update(
    app_name=settings.app_name,
    cohort_name=settings.cohort_name,
    ROLE_LABEL=ROLE_LABEL,
    LIGHT_LABEL=LIGHT_LABEL,
    current_week=current_week,
)


def render(request, name: str, ctx: dict | None = None, status_code: int = 200):
    return templates.TemplateResponse(
        request=request, name=name, context=ctx or {}, status_code=status_code
    )
