import os
import logging
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# ── Telegram ──────────────────────────────────────────────────────────────────
TELEGRAM_TOKEN: str = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_USER_ID: int = int(os.getenv("TELEGRAM_USER_ID", "0"))

# ── OpenAI ────────────────────────────────────────────────────────────────────
OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
GPT_MODEL: str = "gpt-4o-mini"

# ── Paths ─────────────────────────────────────────────────────────────────────
DB_PATH: str = os.getenv("DB_PATH", "finbot.db")
GMAIL_CREDENTIALS_FILE: str = os.getenv("GMAIL_CREDENTIALS_FILE", "gmail_credentials.json")
GMAIL_TOKEN_FILE: str = os.getenv("GMAIL_TOKEN_FILE", "gmail_token.json")
EXCEL_PATH: str = os.getenv("EXCEL_PATH", "Dashboard 2026.xlsx")

# ── APIs externas ─────────────────────────────────────────────────────────────
DOLAR_API_URL: str = "https://dolarapi.com/v1/dolares"

# ── Scheduler intervals ───────────────────────────────────────────────────────
GMAIL_POLL_MINUTES: int = 5
TC_UPDATE_MINUTES: int = 30
ALERTA_COBRO_DIAS_ANTES: int = 2   # alerta 48hs antes del cobro

# ── Gmail ─────────────────────────────────────────────────────────────────────
SANTANDER_FROM: str = "mensajesyavisos@mails.santander.com.ar"

# ── Validación de config al arrancar ─────────────────────────────────────────
def validate_config() -> None:
    missing = []
    if not TELEGRAM_TOKEN:
        missing.append("TELEGRAM_TOKEN")
    if not OPENAI_API_KEY:
        missing.append("OPENAI_API_KEY")
    if TELEGRAM_USER_ID == 0:
        missing.append("TELEGRAM_USER_ID")
    if missing:
        raise EnvironmentError(
            "Faltan variables de entorno obligatorias: " + ", ".join(missing)
        )
    logger.info("Config OK — user_id=%s", TELEGRAM_USER_ID)
