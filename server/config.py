"""
config.py - Centralised configuration for the chat application.
Values are loaded from environment variables with sensible defaults.
"""

import os
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Server settings
# ---------------------------------------------------------------------------
HOST: str = os.getenv("CHAT_HOST", "localhost")
PORT: int = int(os.getenv("CHAT_PORT", "8765"))

# ---------------------------------------------------------------------------
# Database settings
# ---------------------------------------------------------------------------
BASE_DIR: str = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_DIR: str = os.path.join(BASE_DIR, "database")
DB_PATH: str = os.path.join(DB_DIR, "chat.db")
DATABASE_URL: str = os.getenv("DATABASE_URL", f"sqlite:///{DB_PATH}")

# ---------------------------------------------------------------------------
# Security settings
# ---------------------------------------------------------------------------
SECRET_KEY: str = os.getenv("SECRET_KEY", "change-me-in-production")
TOKEN_EXPIRE_HOURS: int = int(os.getenv("TOKEN_EXPIRE_HOURS", "24"))

# ---------------------------------------------------------------------------
# WebSocket settings
# ---------------------------------------------------------------------------
MAX_MESSAGE_SIZE: int = int(os.getenv("MAX_MESSAGE_SIZE", str(2**20)))  # 1 MB
PING_INTERVAL: int = int(os.getenv("PING_INTERVAL", "30"))
PING_TIMEOUT: int = int(os.getenv("PING_TIMEOUT", "10"))

# ---------------------------------------------------------------------------
# Message history settings
# ---------------------------------------------------------------------------
MAX_HISTORY_MESSAGES: int = int(os.getenv("MAX_HISTORY_MESSAGES", "100"))
MAX_MESSAGE_LENGTH: int = int(os.getenv("MAX_MESSAGE_LENGTH", "4000"))
