"""Razorpay payment gateway integration, webhook idempotency & subscription lifecycle."""
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta
import requests
from flask import current_app
from models import (
    db, Hospital, SubscriptionPlan, HospitalSubscription,
    PaymentTransaction, Invoice, WebhookEvent, Notification
)
from utils import record_audit_log


DEFAULT_PLANS = [
    {
        'code': 'basic',
        'name': 'Basic',
        'price_inr': 499,
        'billing_period_days': 30,
        'max_doctors': 1,
        'benefits': [
            'Verified hospital listing',
            'Digital vaccination records',
            '1 hospital-linked doctor account',
            'Basic batch stock management'
        ]
    },
    {
        'code': 'standard',
        'name': 'Standard',
        'price_inr': 999,
        'billing_period_days': 30,
        'max_doctors': 5,
        'benefits': [
            'Everything in Basic',
            'Up to 5 hospital-linked doctor accounts',
            'QR-based vaccination records & verification',
            'Appointment booking & stock reservation',
            'Parent reminders & growth monitoring'
        ]
    },
    {
        'code': 'premium',
        'name': 'Premium',
        'price_inr': 1999,
        'billing_period_days': 30,
        'max_doctors': 25,
        'benefits': [
            'Everything in Standard',
            'Up to 25 healthcare-worker / doctor accounts',
            'Full stock movement ledger & audit reports',
            'Priority onboarding & analytics exports'
        ]
    }
]


def ensure_subscription_plans():
    """Seed reference subscription plans if absent (pricing catalog only; no fake subscriptions)."""
    if SubscriptionPlan.query.count() == 0:
        for p in DEFAULT_PLANS:
            db.session.add(SubscriptionPlan(
                code=p['code'],
                name=p['name'],
                price_inr=p['price_inr'],
                billing_period_days=p['billing_period_days'],
                max_doctors=p['max_doctors'],
                benefits_json=json.dumps(p['benefits']),
                is_active=True
            ))
        db.session.commit()


def get_gateway_status():
    mode = current_app.config.get('RAZORPAY_MODE', 'UNCONFIGURED').upper()
    key_id = current_app.config.get('RAZORPAY_KEY_ID', '').strip()
    key_secret = current_app.config.get('RAZORPAY_KEY_SECRET', '').strip()
    webhook_secret = current_app.config.get('RAZORPAY_WEBHOOK_SECRET', '').strip()
    configured = mode in ('SANDBOX', 'LIVE') and bool(key_id) and bool(key_secret)
    return {
        'mode': mode,
        'configured': configured,
        'key_id': key_id if configured else '',
        'webhook_configured': bool(webhook_secret),
        'is_live': mode == 'LIVE' and configured
    }


def create_razorpay_order(hospital, plan, idempotency_key=None):
    """
    Create a Razorpay order server-side for the requested subscription plan.
    Returns (transaction, error_message). Never fakes a gateway order if unconfigured.
    """
    status = get_gateway_status()
    if not status['configured']:
        return None, (
            'Razorpay gateway is not configured. Set RAZORPAY_MODE=SANDBOX (with rzp_test_ keys) '
            'or RAZORPAY_MODE=LIVE (after KYC) in .env to enable payments.'
        )

    if not idempotency_key:
        idempotency_key = f"kb_ord_{hospital.id}_{plan.code}_{uuid.uuid4().hex[:12]}"

    existing = PaymentTransaction.query.filter_by(idempotency_key=idempotency_key).first()
    if existing:
        return existing, None

    amount_paise = int(plan.price_inr) * 100
    receipt = f"kb_h{hospital.id}_{plan.code}_{int(datetime.utcnow().timestamp())}"

    try:
        resp = requests.post(
            'https://api.razorpay.com/v1/orders',
            auth=(current_app.config['RAZORPAY_KEY_ID'], current_app.config['RAZORPAY_KEY_SECRET']),
            json={
                'amount': amount_paise,
                'currency': 'INR',
                'receipt': receipt[:40],
                'notes': {
                    'hospital_id': str(hospital.id),
                    'hospital_name': hospital.name[:100],
                    'plan_code': plan.code
                }
            },
            timeout=15
        )
        data = resp.json() if resp.content else {}
        if not resp.ok or not data.get('id'):
            err_msg = data.get('error', {}).get('description') or f'Gateway error HTTP {resp.status_code}'
            return None, err_msg
    except Exception as exc:
        current_app.logger.exception('Razorpay order creation failed')
        return None, f'Unable to reach Razorpay API: {exc}'

    txn = PaymentTransaction(
        hospital_id=hospital.id,
        plan_id=plan.id,
        gateway='razorpay',
        razorpay_order_id=data['id'],
        amount_paise=amount_paise,
        currency='INR',
        status='Created',
        idempotency_key=idempotency_key
    )
    db.session.add(txn)
    record_audit_log(
        'payment_order_created',
        'payment_transaction',
        None,
        f'Order {data["id"]} created for {hospital.name} ({plan.name}, ₹{plan.price_inr})'
    )
    db.session.commit()
    return txn, None


def verify_razorpay_signature(order_id, payment_id, signature):
    """Server-side HMAC-SHA256 verification of Razorpay checkout payment signature."""
    secret = current_app.config.get('RAZORPAY_KEY_SECRET', '').strip()
    if not secret or not order_id or not payment_id or not signature:
        return False
    payload = f"{order_id}|{payment_id}".encode('utf-8')
    expected = hmac.new(secret.encode('utf-8'), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature).strip())


def verify_webhook_signature(raw_body, header_signature):
    """Verify Razorpay webhook X-Razorpay-Signature against raw request payload."""
    secret = current_app.config.get('RAZORPAY_WEBHOOK_SECRET', '').strip()
    if not secret or not raw_body or not header_signature:
        return False
    expected = hmac.new(secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(header_signature).strip())


def activate_subscription_from_payment(transaction, payment_id, signature=None, verified_via='signature'):
    """
    Idempotently mark transaction Paid, activate/renew HospitalSubscription, and issue Invoice.
    Never creates duplicate invoices or double-extends if already Paid.
    """
    if transaction.status == 'Paid':
        return transaction.subscription, transaction.invoice

    if payment_id:
        duplicate = PaymentTransaction.query.filter(
            PaymentTransaction.razorpay_payment_id == payment_id,
            PaymentTransaction.id != transaction.id
        ).first()
        if duplicate:
            raise ValueError('Duplicate payment ID detected; transaction already processed.')

    now = datetime.utcnow()
    hospital = Hospital.query.get(transaction.hospital_id)
    plan = SubscriptionPlan.query.get(transaction.plan_id)

    # Extend from current expiry if renewing an active subscription on the same/higher plan
    current_sub = hospital.active_subscription
    if current_sub and current_sub.expires_at and current_sub.expires_at > now:
        start_dt = now
        end_dt = current_sub.expires_at + timedelta(days=plan.billing_period_days)
        current_sub.status = 'Expired'  # Replaced by renewed term
    else:
        start_dt = now
        end_dt = now + timedelta(days=plan.billing_period_days)

    sub = HospitalSubscription(
        hospital_id=hospital.id,
        plan_id=plan.id,
        status='Active',
        starts_at=start_dt,
        expires_at=end_dt
    )
    db.session.add(sub)
    db.session.flush()

    transaction.subscription_id = sub.id
    transaction.razorpay_payment_id = payment_id
    transaction.razorpay_signature = signature
    transaction.status = 'Paid'
    transaction.verified_via = verified_via
    transaction.paid_at = now

    hospital.subscription_plan = plan.name
    hospital.subscription_status = 'Active'

    inv_num = f"INV-{now.strftime('%Y%m%d')}-{transaction.id:05d}"
    amount_inr = round(transaction.amount_paise / 100.0, 2)
    invoice = Invoice(
        invoice_number=inv_num,
        transaction_id=transaction.id,
        hospital_id=hospital.id,
        plan_name=plan.name,
        amount_inr=amount_inr,
        tax_inr=0.0,
        total_inr=amount_inr,
        billing_period_start=start_dt,
        billing_period_end=end_dt
    )
    db.session.add(invoice)
    db.session.add(Notification(
        hospital_id=hospital.id,
        title=f'{plan.name} Subscription Activated',
        message=f'Payment verified ({payment_id}). Invoice {inv_num} issued. Active until {end_dt:%d %b %Y}.',
        notification_type='Billing'
    ))
    record_audit_log(
        'subscription_payment_verified',
        'hospital_subscription',
        sub.id,
        f'{hospital.name}: {plan.name} (₹{amount_inr}) verified via {verified_via}, payment_id={payment_id}'
    )
    db.session.commit()
    return sub, invoice


def record_failed_payment(order_id, payment_id=None, reason='Payment failed at gateway'):
    txn = PaymentTransaction.query.filter_by(razorpay_order_id=order_id).first()
    if not txn or txn.status == 'Paid':
        return txn
    txn.status = 'Failed'
    if payment_id:
        txn.razorpay_payment_id = payment_id
    txn.failure_reason = str(reason)[:500]
    record_audit_log('subscription_payment_failed', 'payment_transaction', txn.id, f'Order {order_id}: {txn.failure_reason}')
    db.session.commit()
    return txn


def sync_expired_subscriptions():
    """Expire elapsed subscriptions and revoke paid-plan flags on hospitals."""
    now = datetime.utcnow()
    expired_subs = HospitalSubscription.query.filter(
        HospitalSubscription.status == 'Active',
        HospitalSubscription.expires_at < now
    ).all()
    if not expired_subs:
        return 0

    for sub in expired_subs:
        sub.status = 'Expired'
        hosp = Hospital.query.get(sub.hospital_id)
        if hosp and not hosp.active_subscription:
            hosp.subscription_status = 'Expired'
            hosp.subscription_plan = 'None'
            db.session.add(Notification(
                hospital_id=hosp.id,
                title='Subscription Expired',
                message='Your KidBloom institutional subscription has expired. Renew your plan to restore paid features.',
                notification_type='Billing'
            ))
            record_audit_log('subscription_expired', 'hospital', hosp.id, f'{hosp.name} subscription expired')
    db.session.commit()
    return len(expired_subs)


def check_and_send_renewal_reminders(days_before=5):
    """Send renewal reminders once per subscription term within `days_before` of expiry."""
    now = datetime.utcnow()
    threshold = now + timedelta(days=days_before)
    due_subs = HospitalSubscription.query.filter(
        HospitalSubscription.status == 'Active',
        HospitalSubscription.expires_at >= now,
        HospitalSubscription.expires_at <= threshold,
        HospitalSubscription.renewal_reminder_sent_at.is_(None)
    ).all()
    for sub in due_subs:
        hosp = Hospital.query.get(sub.hospital_id)
        if hosp:
            db.session.add(Notification(
                hospital_id=hosp.id,
                title='Subscription Renewal Reminder',
                message=f'Your {sub.plan.name} plan expires on {sub.expires_at:%d %b %Y}. Renew early to avoid interruption.',
                notification_type='Billing'
            ))
            sub.renewal_reminder_sent_at = now
    if due_subs:
        db.session.commit()
    return len(due_subs)


def is_hospital_paid_feature_enabled(hospital, required_tier='Basic'):
    """Check whether hospital currently holds an active paid/audited subscription >= required_tier."""
    sync_expired_subscriptions()
    sub = hospital.active_subscription if hospital else None
    if not sub:
        return False
    tiers = {'Basic': 1, 'Standard': 2, 'Premium': 3}
    current_rank = tiers.get(sub.plan.name, 0) if sub.plan else 0
    return current_rank >= tiers.get(required_tier, 1)
