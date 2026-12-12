"""SMTP email delivery for KidBloom OTPs."""
import smtplib
from email.message import EmailMessage
from flask import current_app


def send_email_otp(recipient, otp):
    """Send OTP by SMTP. Returns (success, safe_message)."""
    cfg = current_app.config
    required = ('SMTP_HOST', 'SMTP_USERNAME', 'SMTP_PASSWORD', 'MAIL_DEFAULT_SENDER')
    missing = [key for key in required if not str(cfg.get(key, '')).strip()]
    if cfg.get('MAIL_MODE', 'LIVE').upper() != 'LIVE':
        return False, 'Email delivery is disabled. Set MAIL_MODE=LIVE to enable real email.'
    if missing:
        current_app.logger.error('Email OTP not configured; missing settings: %s', ', '.join(missing))
        return False, 'Email service is not configured. Set SMTP credentials in your .env file and restart KidBloom.'

    smtp_host = str(cfg['SMTP_HOST']).strip()
    smtp_port = int(cfg.get('SMTP_PORT', 587))
    smtp_user = str(cfg['SMTP_USERNAME']).strip()
    smtp_pass = str(cfg['SMTP_PASSWORD']).strip()
    if 'gmail' in smtp_host.lower():
        # Google displays 16-char App Passwords with spaces; strip spaces automatically.
        smtp_pass = smtp_pass.replace(' ', '')
    sender = str(cfg['MAIL_DEFAULT_SENDER']).strip()

    msg = EmailMessage()
    msg['Subject'] = 'Your KidBloom verification code'
    msg['From'] = sender
    msg['To'] = recipient
    msg.set_content(
        f'Your KidBloom verification code is {otp}. It expires in 5 minutes. '
        'If you did not request this code, you can ignore this email.'
    )
    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            server.ehlo()
            if cfg.get('SMTP_USE_TLS', True):
                server.starttls()
                server.ehlo()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return True, 'Email OTP sent. Please check your inbox and spam folder.'
    except smtplib.SMTPAuthenticationError:
        current_app.logger.exception('SMTP authentication failed for %s', smtp_user)
        return False, 'SMTP authentication failed. Verify SMTP_USERNAME and your 16-character App Password in .env, then restart the app.'
    except OSError:
        current_app.logger.exception('SMTP network/connection failed (%s:%s)', smtp_host, smtp_port)
        return False, f'Could not connect to SMTP server {smtp_host}:{smtp_port}. Check internet/firewall access and try again.'
    except Exception:
        current_app.logger.exception('SMTP email OTP delivery failed')
        return False, 'Email could not be sent. Check SMTP settings and try again.'
