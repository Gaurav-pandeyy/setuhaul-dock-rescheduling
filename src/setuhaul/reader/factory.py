from setuhaul.config import settings
from setuhaul.reader.openrouter import OpenRouterReader
from setuhaul.reader.rules import RulesReader
from setuhaul.db import pool


def get_reader():
    if settings.llm_enabled and settings.openrouter_api_key:
        def within_budget():
            with pool.connection() as conn:
                used=conn.execute("SELECT COALESCE(sum(cost_usd),0) AS used FROM llm_usage "
                                   "WHERE created_at::date=(now() AT TIME ZONE 'Asia/Kolkata')::date").fetchone()["used"]
            return float(used) < settings.llm_daily_usd_cap
        def record(model,input_tokens,output_tokens,cost):
            with pool.connection() as conn, conn.transaction():
                conn.execute("INSERT INTO llm_usage(model,input_tokens,output_tokens,cost_usd) VALUES(%s,%s,%s,%s)",
                             (model,input_tokens,output_tokens,cost))
        return OpenRouterReader(settings.openrouter_api_key, settings.openrouter_model,
                                settings.llm_timeout_seconds, budget_check=within_budget,
                                record_usage=record)
    return RulesReader()
