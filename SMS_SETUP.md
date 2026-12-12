# KidBloom OTP, SMS and email setup

## Real email OTP delivery

1. Copy `.env.example` to `.env`.
2. Set `MAIL_MODE=LIVE`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `MAIL_DEFAULT_SENDER`.
3. For Gmail, use an app password where available; your normal account password may not work.
4. Restart the Flask application after changing `.env`.

The app does not return OTPs to the browser. Email OTPs expire after 5 minutes. A missing SMTP configuration or provider failure returns a clear error rather than claiming that email was sent.

## Real mobile OTP and reschedule notifications

Set `SMS_MODE=LIVE` and a valid `SMS_API_KEY`. Confirm your Fast2SMS account supports the selected API route, sender ID and message/template requirements. Indian transactional messaging may require approved templates and DLT setup. `Sent` means the provider accepted the request; it does not prove that the handset received or displayed the message. Provider delivery reports are needed for final delivery status.

In `SIMULATED` mode no real SMS is sent. The app no longer returns simulated OTP codes to the browser, so real phone verification requires live provider credentials.

## Rescheduling capacity

Every hospital/date/time combination has a maximum of 10 reserved bookings. The server validates the capacity and the database has unique seat constraints to prevent concurrent submissions from claiming the same seat. Pending and approved requests reserve a space; rejected requests release it. A database backup is recommended before running an updated version.

## Environment file safety

Keep `.env` private and never commit it to GitHub. `.env.example` contains placeholders only.
