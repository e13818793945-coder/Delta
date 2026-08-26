"""应用配置。所有可变参数集中于此，通过环境变量覆盖。"""
from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "陪跑作战平台"
    secret_key: str = "dev-secret-change-me"
    access_token_expire_minutes: int = 720
    timezone: str = "Asia/Shanghai"

    database_url: str = "sqlite:///./data/peipao.db"

    cohort_name: str = "XXX·90天精英顾问特训营"
    cohort_start: date = date(2026, 9, 15)
    cohort_end: date = date(2026, 12, 15)

    sms_provider: str = "console"
    sms_access_key: str = ""
    sms_access_secret: str = ""
    sms_sign_name: str = ""

    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    ai_enabled: bool = False
    ai_base_url: str = ""
    ai_api_key: str = ""
    ai_model: str = "claude-opus-5"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return s


settings = get_settings()
