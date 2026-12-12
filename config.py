import os
from datetime import timedelta
from dotenv import load_dotenv

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, '.env'), override=True)


def _normalize_database_url(raw_url, sqlite_path):
    if not raw_url:
        return f"sqlite:///{sqlite_path}"
    url = raw_url.strip()
    if url.startswith('postgres://'):
        url = 'postgresql+psycopg2://' + url[len('postgres://'):]
    elif url.startswith('postgresql://'):
        url = 'postgresql+psycopg2://' + url[len('postgresql://'):]
    return url


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY') or os.urandom(32).hex()

    # Session & Cookie Security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'false').lower() in ('1', 'true', 'yes')
    PERMANENT_SESSION_LIFETIME = timedelta(hours=4)
    WTF_CSRF_ENABLED = os.environ.get('WTF_CSRF_ENABLED', 'true').lower() in ('1', 'true', 'yes')

    # Local SQLite default with clean PostgreSQL migration path via DATABASE_URL
    SQLITE_PATH = os.path.join(BASE_DIR, 'instance', 'kidbloom.db')
    SQLALCHEMY_DATABASE_URI = _normalize_database_url(os.environ.get('DATABASE_URL', ''), SQLITE_PATH)
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Upload directories
    UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads')
    QR_FOLDER = os.path.join(BASE_DIR, 'static', 'qr_codes')
    PDF_FOLDER = os.path.join(BASE_DIR, 'static', 'pdf_reports')
    BACKUP_FOLDER = os.path.join(BASE_DIR, 'backups')
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 MB max upload

    # SMS gateway (Fast2SMS-compatible). Defaults to SIMULATED until LIVE credentials are configured.
    SMS_MODE = os.environ.get('SMS_MODE', 'SIMULATED').upper()
    SMS_API_KEY = os.environ.get('SMS_API_KEY', '')
    SMS_SENDER_ID = os.environ.get('SMS_SENDER_ID', 'KIDBLM')
    SMS_ROUTE = os.environ.get('SMS_ROUTE', 'q')
    SMS_GATEWAY_URL = os.environ.get('SMS_GATEWAY_URL', 'https://www.fast2sms.com/dev/bulkV2')
    SMS_COUNTRY_CODE = os.environ.get('SMS_COUNTRY_CODE', '91')

    # Email OTP delivery (SMTP)
    MAIL_MODE = os.environ.get('MAIL_MODE', 'LIVE').upper()
    SMTP_HOST = os.environ.get('SMTP_HOST', '')
    SMTP_PORT = int(os.environ.get('SMTP_PORT', '587'))
    SMTP_USERNAME = os.environ.get('SMTP_USERNAME', '')
    SMTP_PASSWORD = os.environ.get('SMTP_PASSWORD', '')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER', os.environ.get('SMTP_USERNAME', ''))
    SMTP_USE_TLS = os.environ.get('SMTP_USE_TLS', 'true').lower() in ('1', 'true', 'yes')

    # OTP & Authentication Rate Limiting
    OTP_EXPIRY_SECONDS = int(os.environ.get('OTP_EXPIRY_SECONDS', '300'))
    OTP_RESEND_COOLDOWN_SECONDS = int(os.environ.get('OTP_RESEND_COOLDOWN_SECONDS', '60'))
    OTP_MAX_ATTEMPTS = int(os.environ.get('OTP_MAX_ATTEMPTS', '5'))
    AUTH_RATE_LIMIT_MAX = int(os.environ.get('AUTH_RATE_LIMIT_MAX', '15'))
    AUTH_RATE_LIMIT_WINDOW = int(os.environ.get('AUTH_RATE_LIMIT_WINDOW', '300'))

    # Razorpay Payment Gateway (use SANDBOX with rzp_test_ credentials before LIVE)
    RAZORPAY_MODE = os.environ.get('RAZORPAY_MODE', 'UNCONFIGURED').upper()
    RAZORPAY_KEY_ID = os.environ.get('RAZORPAY_KEY_ID', '').strip()
    RAZORPAY_KEY_SECRET = os.environ.get('RAZORPAY_KEY_SECRET', '').strip()
    RAZORPAY_WEBHOOK_SECRET = os.environ.get('RAZORPAY_WEBHOOK_SECRET', '').strip()

    # Inventory freshness threshold (hours / days)
    STOCK_STALE_DAYS = int(os.environ.get('STOCK_STALE_DAYS', '7'))
