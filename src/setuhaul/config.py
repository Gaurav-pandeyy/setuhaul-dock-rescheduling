from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql://setuhaul:setuhaul@localhost:5432/setuhaul"
    llm_enabled: bool = False
    llm_timeout_seconds: float = 8
    llm_daily_usd_cap: float = 1.0
    openrouter_api_key: str = ""
    openrouter_model: str = "google/gemini-2.5-flash"
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = "replace-me"
    session_secret: str = "replace-me"
    planner_password: str = ""
    operations_lead_password: str = ""
    otel_exporter: str = "console"
    otel_exporter_otlp_endpoint: str = ""
    app_time: str = ""


settings = Settings()
