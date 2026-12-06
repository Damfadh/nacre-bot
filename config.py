"""
Konfigurasi utama bot - membaca dari file .env
"""
import os
from dotenv import load_dotenv

load_dotenv()

# Token Bot Telegram
BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")

# Gemini AI
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")

# Database PostgreSQL (Neon)
DATABASE_URL: str = os.getenv("DATABASE_URL", "")

# Admin IDs (list of int)
_admin_ids_raw = os.getenv("ADMIN_IDS", "")
ADMIN_IDS: list[int] = [
    int(uid.strip())
    for uid in _admin_ids_raw.split(",")
    if uid.strip().isdigit()
]

# Google Sheets (untuk sistem arsip dokumentasi)
SHEETS_ID: str = os.getenv("SHEETS_ID", "")
SHEETS_CREDENTIALS_FILE: str = os.getenv("SHEETS_CREDENTIALS_FILE", "credentials.json")

# Validasi konfigurasi wajib
def validate_config() -> None:
    missing = []
    if not BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not DATABASE_URL:
        missing.append("DATABASE_URL")
    if missing:
        raise ValueError(
            f"❌ Variabel berikut belum diset di .env: {', '.join(missing)}\n"
            "Salin .env.example ke .env dan isi nilainya."
        )
