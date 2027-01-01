"""
Configuration module for IGCSE Tutor application.
Loads settings from environment variables with sensible defaults.
Follows SonarQube standards for secure configuration management.
"""

import os
from pathlib import Path

# Load variables from a local .env file if python-dotenv is available.
# Keys already set in the real environment take precedence over the file.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ===== API Configuration =====
anthropic_key = os.getenv("ANTHROPIC_API_KEY")

# The Claude model for every caller: the chat and quiz agents, the quiz
# generator, essay evaluation, and Pearson paper extraction. This is the only
# place a model id is written down, so switching model is a single edit or a
# CLAUDE_MODEL entry in the environment/.env. tests/test_model_config.py fails
# if any other module hardcodes one.
claude_model = os.getenv("CLAUDE_MODEL", "claude-opus-5")

# A small, cheap model for condensing the older part of long chats.
claude_summary_model = os.getenv("CLAUDE_SUMMARY_MODEL", "claude-haiku-5-5")

# Most earlier conversation, in estimated tokens, sent with a chat message.
chat_history_token_limit = int(os.getenv("CHAT_HISTORY_TOKEN_LIMIT", 8000))

# Chats are deleted after this many days.
chat_retention_days = int(os.getenv("CHAT_RETENTION_DAYS", 30))

fastapi_url = os.getenv("FASTAPI_URL", "http://localhost:8000")
# Filled in on the privacy policy page. Gaps are highlighted there until set.
operator_name = os.getenv("OPERATOR_NAME", "").strip()
privacy_email = os.getenv("PRIVACY_EMAIL", "").strip()
hosting_details = os.getenv("HOSTING_DETAILS", "").strip()
privacy_policy_reviewed = os.getenv("PRIVACY_POLICY_REVIEWED", "false").strip().lower() == "true"

# Whether creating an account needs an invite code from an admin.
invite_only = os.getenv("INVITE_ONLY", "true").strip().lower() != "false"

# The address users open the app at; links in emails start with it.
public_url = (os.getenv("PUBLIC_URL") or fastapi_url).rstrip("/")
fastapi_host = os.getenv("FASTAPI_HOST", "0.0.0.0")
fastapi_port = int(os.getenv("FASTAPI_PORT", 8000))

# ===== Database Configuration =====
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# PostgreSQL connection string. Set it on a hosted server; leave it unset to use
# the SQLite file below for local development.
database_url = os.getenv("DATABASE_URL", "").strip()

# Database path (SQLite), used only when DATABASE_URL is unset
database_path = os.getenv("DATABASE_PATH", str(DATA_DIR / "igcse_tutor.db"))

# PostgreSQL connection pool. Keep size + overflow under the server's limit.
db_pool_size = int(os.getenv("DB_POOL_SIZE", 5))
db_max_overflow = int(os.getenv("DB_MAX_OVERFLOW", 10))

# ===== Authentication Configuration =====
# Token expiration time in hours
token_expiry_hours = int(os.getenv("TOKEN_EXPIRY_HOURS", 24))

# Session cleanup interval in hours (delete expired sessions)
session_cleanup_interval = int(os.getenv("SESSION_CLEANUP_INTERVAL", 24))

# Maximum login attempts before lockout
max_login_attempts = int(os.getenv("MAX_LOGIN_ATTEMPTS", 5))

# Minutes a failed login counts towards the lockout
login_lockout_minutes = int(os.getenv("LOGIN_LOCKOUT_MINUTES", 15))

# Requests per user per day (UTC) that may call Claude: chat, quizzes, essays
ai_daily_request_limit = int(os.getenv("AI_DAILY_REQUEST_LIMIT", 50))

# Password requirements (SonarQube S2053 compliance)
min_password_length = int(os.getenv("MIN_PASSWORD_LENGTH", 8))
require_password_complexity = os.getenv("REQUIRE_PASSWORD_COMPLEXITY", "true").lower() == "true"

# ===== Data File Configuration =====
default_data_path = os.path.join(BASE_DIR, "src/data", "premier-league-matches.csv")
file_path = os.getenv("DATA_FILE_PATH", default_data_path)

# ===== Feature Flags =====
# Offline mode support
enable_offline_mode = os.getenv("ENABLE_OFFLINE_MODE", "true").lower() == "true"

# Quiz generation (fresh each time)
enable_quiz_generation = os.getenv("ENABLE_QUIZ_GENERATION", "true").lower() == "true"

# Admin panel access
enable_admin_panel = os.getenv("ENABLE_ADMIN_PANEL", "true").lower() == "true"

# Quiz history retention in days
quiz_history_retention_days = int(os.getenv("QUIZ_HISTORY_RETENTION_DAYS", 60))

# Audit log retention in days
audit_log_retention_days = int(os.getenv("AUDIT_LOG_RETENTION_DAYS", 90))

# ===== Security Configuration =====
# Enable prompt injection detection
enable_injection_detection = os.getenv("ENABLE_INJECTION_DETECTION", "true").lower() == "true"

# Enable response validation
enable_response_validation = os.getenv("ENABLE_RESPONSE_VALIDATION", "true").lower() == "true"

# Maximum query length (characters)
max_query_length = int(os.getenv("MAX_QUERY_LENGTH", 1000))

# Offline cache expiry in hours
offline_cache_expiry_hours = int(os.getenv("OFFLINE_CACHE_EXPIRY_HOURS", 7 * 24))  # 7 days

# ===== Logging Configuration =====
log_level = os.getenv("LOG_LEVEL", "INFO")
log_file = os.getenv("LOG_FILE", str(DATA_DIR / "igcse_tutor.log"))

# ===== Development Settings =====
debug_mode = os.getenv("DEBUG_MODE", "false").lower() == "true"
sql_echo = os.getenv("SQL_ECHO", "false").lower() == "true"