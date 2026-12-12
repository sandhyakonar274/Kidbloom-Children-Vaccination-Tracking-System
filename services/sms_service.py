"""SMS delivery adapter for KidBloom (Fast2SMS-compatible API)."""
import logging
import re
from datetime import datetime, date, timedelta
import requests
from flask import current_app
from models import db, Notification, SmsDelivery, Parent, Child, VaccinationRecord

logger = logging.getLogger(__name__)


def normalize_phone_number(phone):
    """Return an Indian mobile number in E.164 format, or (None, error)."""
    if not phone:
        return None, 'Phone number is required.'
    raw = str(phone).strip()
    # Accept local 10-digit numbers, +91 numbers, and common formatting punctuation.
    digits = re.sub(r'[^0-9]', '', raw)
    try:
        country = str(current_app.config.get('SMS_COUNTRY_CODE', '91'))
    except (RuntimeError, AttributeError):
        country = '91'
    if digits.startswith('00'):
        digits = digits[2:]
    if digits.startswith(country) and len(digits) == len(country) + 10:
        national = digits[len(country):]
    elif len(digits) == 10:
        national = digits
    else:
        return None, 'Enter a valid 10-digit Indian mobile number, optionally prefixed with +91.'
    if not re.fullmatch(r'[6-9][0-9]{9}', national):
        return None, 'Invalid Indian mobile number.'
    return '+' + country + national, None


def validate_phone_number(phone):
    """Backward-compatible validation returning the E.164 phone number."""
    normalized, error = normalize_phone_number(phone)
    return (True, normalized) if normalized else (False, error)


def dispatch_sms(phone, message, parent_id=None, notification_type='System'):
    """Send an SMS in LIVE mode; otherwise log as simulated, never claim real delivery."""
    normalized, error = normalize_phone_number(phone)
    delivery = SmsDelivery(parent_id=parent_id, phone_number=normalized or str(phone or ''),
                           notification_type=notification_type, message=message,
                           status='Failed' if error else 'Queued', error_message=error)
    if error:
        logger.warning('SMS rejected: invalid recipient (%s)', error)
        db.session.add(delivery)
        db.session.commit()
        return False, error

    mode = current_app.config.get('SMS_MODE', 'SIMULATED').upper()
    api_key = current_app.config.get('SMS_API_KEY', '').strip()
    if mode != 'LIVE':
        delivery.status = 'Simulated'
        delivery.gateway_response = 'SMS_MODE is SIMULATED; no SMS was sent.'
        logger.info('SIMULATED SMS to %s, type=%s', normalized, notification_type)
        db.session.add(delivery)
        db.session.commit()
        return True, 'Simulated only; configure SMS_MODE=LIVE and SMS_API_KEY for real delivery.'
    if not api_key:
        delivery.status = 'Failed'
        delivery.error_message = 'SMS_MODE=LIVE but SMS_API_KEY is not configured.'
        logger.error('SMS dispatch disabled: missing SMS_API_KEY')
        db.session.add(delivery)
        db.session.commit()
        return False, delivery.error_message

    try:
        # Fast2SMS bulkV2 accepts a national number in `numbers`; keep E.164 for logs,
        # but send the normalized national number to this provider's API.
        national = normalized[1 + len(str(current_app.config.get('SMS_COUNTRY_CODE', '91'))):]
        route = current_app.config.get('SMS_ROUTE', 'q').lower()
        payload = {
            'route': route,
            'numbers': national
        }
        # Fast2SMS Quick SMS (route 'q') does NOT accept a custom sender_id.
        # Custom sender_id is only valid for DLT routes with approved templates.
        sender_id = current_app.config.get('SMS_SENDER_ID', '').strip()
        if route != 'q' and sender_id:
            payload['sender_id'] = sender_id

        if route == 'otp' and notification_type == 'Registration OTP':
            otp_match = re.search(r'\b\d{6}\b', message)
            if otp_match:
                payload['variables_values'] = otp_match.group(0)
            else:
                payload['message'] = '[KidBloom] ' + str(message)
                payload['language'] = 'english'
        else:
            payload['message'] = '[KidBloom] ' + str(message)
            payload['language'] = 'english'

        response = requests.post(
            current_app.config.get('SMS_GATEWAY_URL'),
            json=payload,
            headers={'authorization': api_key, 'Content-Type': 'application/json'},
            timeout=12
        )
        raw_text = response.text if isinstance(response.text, str) else str(response.text or '')
        delivery.gateway_response = raw_text[:2000]
        if response.ok:
            data = {}
            try: data = response.json()
            except ValueError: pass
            # Fast2SMS may return HTTP 200 with success=false.
            if data.get('return') is False or str(data.get('status', '')).lower() in ('error', 'failed'):
                delivery.status = 'Failed'
                delivery.error_message = str(data.get('message') or data.get('msg') or 'Gateway rejected the SMS')[:500]
                logger.error('SMS gateway rejected message to %s: %s', normalized, delivery.error_message)
            else:
                delivery.status = 'Sent'
                delivery.sent_at = datetime.utcnow()
        else:
            delivery.status = 'Failed'
            delivery.error_message = f'HTTP {response.status_code}: {response.text[:500]}'
            logger.error('SMS gateway HTTP error for %s: %s', normalized, delivery.error_message)
    except Exception as exc:
        delivery.status = 'Failed'
        delivery.error_message = str(exc)[:1000]
        logger.exception('SMS delivery exception for %s', normalized)
    db.session.add(delivery)
    db.session.commit()
    return delivery.status == 'Sent', delivery.error_message


def send_sms_reminder(parent, notification_type, title, message, scheduled_for=None):
    """Create an in-app notification and route the same message to the parent's phone."""
    db.session.add(Notification(parent_id=parent.id, title=title, message=message,
                                notification_type=notification_type))
    db.session.flush()
    return dispatch_sms(parent.phone, message, parent.id, notification_type)


def trigger_vaccine_reminders_for_all():
    """Send reminders for upcoming and missed vaccination records using this app's schema."""
    today = date.today()
    sent = 0
    records = VaccinationRecord.query.filter(VaccinationRecord.status.in_(['Upcoming', 'Missed'])).all()
    for record in records:
        parent = record.child.parent
        days = (record.due_date - today).days
        if days not in (7, 1) and not (days < 0 and record.status != 'Missed'):
            continue
        if days < 0:
            record.status = 'Missed'
            title = f'Missed Vaccine Alert: {record.vaccine.name}'
            kind = 'Missed'
            message = f'{record.child.name} has a missed {record.vaccine.name} vaccination scheduled for {record.due_date:%d %b %Y}. Please contact your healthcare provider.'
        else:
            title = f'Vaccine Reminder: {record.vaccine.name}'
            kind = 'Reminder'
            message = f'{record.child.name} is due for {record.vaccine.name} on {record.due_date:%d %b %Y}.'
        send_sms_reminder(parent, kind, title, message)
        sent += 1
    db.session.commit()
    return sent
