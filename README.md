# KidBloom — Real-World Child Vaccination & Hospital Coordination Platform

KidBloom is a **B2B2C Child Vaccination Management, Verified Hospital Availability & Razorpay Subscription Platform** built with **Flask**, **SQLAlchemy**, **SQLite / PostgreSQL**, **Bootstrap 5**, **Chart.js**, and **ReportLab**.

---

## Core Platform Workflows

### 1. Parent Portal (Free Access)
- **Verified Registration & Password Reset:** Email OTP verification (`smtplib` TLS when configured), `+91` phone validation, explicit guardian consent, and OTP-gated password resets.
- **DOB Schedule Engine:** Auto-generates the National Universal Immunization Programme (UIP) schedule (`UIP-India-2026.1`) from birth to 5 years and syncs overdue doses to `Missed`.
- **Verified Hospital Search & Stock Transparency:** Searches **Admin-verified hospitals only**, displaying real batch counts, `last_updated` timestamps, and **"Availability not confirmed"** warnings if batch stock is unverified or stale (`> STOCK_STALE_DAYS`). Parents can flag inaccurate details via **Report Incorrect Info**.
- **End-to-End Appointments:** Book vaccination appointments at verified hospitals with confirmed available stock; cancel anytime to release reserved doses.
- **Growth, QR Cards & PDFs:** Height/weight/head circumference charts, tokenized zero-PII QR verification (`/verify-card/<token>`) with token rotation, and ReportLab PDF immunization reports.

### 2. Hospital Representative Portal (`/hospital/register`, `/hospital/login`)
- **Institutional Onboarding & Admin Verification:** Hospitals register with license numbers, address/PIN, operating hours, OTP-verified representative email, and supporting documents. Only `Verified` hospitals appear in public searches.
- **Batch-Level Vaccine Inventory (`/hospital/inventory`):** Track `InventoryBatch` (manufacturer, batch number, available, reserved, administered, expiry, received date) and an append-only `StockMovement` ledger. Negative stock is blocked.
- **Appointment Confirmation & Stock Reservation (`/hospital/appointments`):** Confirming a parent's appointment atomically reserves 1 dose from the earliest-expiring verified non-stale batch; rejecting/cancelling releases it.
- **Linked Doctor Management (`/hospital/staff`):** Manage hospital-linked doctors within active subscription limits.
- **Razorpay Subscriptions & Invoices (`/hospital/subscription`):** View plans (`Basic ₹499`, `Standard ₹999`, `Premium ₹1,999`), create Razorpay orders, verify payments server-side via HMAC-SHA256 + webhooks, and view printable invoices.

### 3. Doctor Portal (`/doctor/login` — No Public Self-Signup)
- Strictly hospital-linked (`hospital_id` isolation).
- View confirmed appointments (`/doctor/appointments`), administer vaccines (atomically moving `reserved_quantity` → `administered_quantity` and marking `VaccinationRecord` as `Completed`), review missed/pending approvals, manage reschedules, and issue diet/medical care plans.

### 4. Administrator Console (`/admin/login` — CLI Provisioned Only)
- **No Hardcoded Admin Credentials:** Initial admin is created via protected Flask CLI (`flask create-admin`).
- Verify/expire/reject hospitals and uploaded documents (`/admin/hospitals`), resolve user-submitted issue reports, monitor Razorpay subscriptions & audited CSR/NGO exception grants (`/admin/subscriptions`), monitor stale batches (`/admin/inventory`), inspect immutable `AuditLog` entries (`/admin/audit-logs`), export CSVs, and download sanitized JSON backups (`/admin/backup/download`).

---

## Setup & Configuration

### 1. Install Dependencies
```powershell
pip install -r requirements.txt
```

### 2. Configure Environment (`.env`)
Copy `.env.example` to `.env` and fill in your credentials (**never commit `.env`**):
- `SECRET_KEY`: long random string
- `DATABASE_URL`: optional PostgreSQL URL (`postgresql+psycopg2://user:pass@host:5432/kidbloom`); leave blank to use local SQLite (`instance/kidbloom.db`).
- **Email OTP:** `MAIL_MODE=LIVE`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_DEFAULT_SENDER`.
- **SMS (Fast2SMS):** `SMS_MODE=SIMULATED` (logs only) or `SMS_MODE=LIVE` + `SMS_API_KEY`.
- **Razorpay (Sandbox first):** `RAZORPAY_MODE=SANDBOX`, `RAZORPAY_KEY_ID=rzp_test_...`, `RAZORPAY_KEY_SECRET=...`, `RAZORPAY_WEBHOOK_SECRET=...`.

### 3. Create Initial Administrator (Protected CLI)
No default admin password exists in source code. Create your administrator account securely:
```powershell
flask --app app create-admin
```
*(Or set `ADMIN_EMAIL`, `ADMIN_NAME`, and `ADMIN_INITIAL_PASSWORD` in your environment for non-interactive provisioning; minimum 10 characters required.)*

### 4. Run Application & Scheduled Maintenance
```powershell
python app.py
```
To expire elapsed subscriptions and queue renewal reminders (run via cron/Task Scheduler):
```powershell
flask --app app check-expirations
```
To create a local SQLite snapshot backup:
```powershell
flask --app app backup-db
```

### 5. Run Automated Tests
```powershell
python -m unittest tests/test_enhancements.py tests/test_realworld_platform.py -v
```
*(If `pytest` is installed, run `pytest -v` to run all test suites including `tests/test_audit_fixes.py`.)*

---

## Razorpay Sandbox → Production Checklist
1. **Sandbox Testing:** Create a Razorpay Test account, generate `rzp_test_` Key ID & Secret, set `RAZORPAY_MODE=SANDBOX`, and configure a webhook pointing to `https://<your-domain>/webhooks/razorpay` for `payment.captured`, `order.paid`, and `payment.failed` events.
2. **Production Activation:** Complete Razorpay business KYC verification, switch to `rzp_live_` keys + live webhook secret, set `RAZORPAY_MODE=LIVE`, deploy behind HTTPS/TLS with PostgreSQL, and verify a ₹1/live test transaction before onboarding paying clinics.
