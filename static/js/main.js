/* 
   KidBloom — Client Side Interactions, Animations, OTP Verification & Dark Mode Toggle
*/

function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
}

document.addEventListener('DOMContentLoaded', () => {
    // 1. Initialize AOS Animation Library if available
    if (typeof AOS !== 'undefined') {
        AOS.init({
            duration: 600,
            easing: 'ease-out',
            once: true
        });
    }

    // 2. Dark Mode Toggle
    const themeToggleBtn = document.getElementById('themeToggleBtn');
    const currentTheme = localStorage.getItem('kidbloom_theme') || 'light';

    if (currentTheme === 'dark') {
        document.documentElement.setAttribute('data-theme', 'dark');
        if (themeToggleBtn) themeToggleBtn.innerHTML = '<i class="fas fa-sun text-warning"></i>';
    }

    if (themeToggleBtn) {
        themeToggleBtn.addEventListener('click', () => {
            const theme = document.documentElement.getAttribute('data-theme');
            if (theme === 'dark') {
                document.documentElement.setAttribute('data-theme', 'light');
                localStorage.setItem('kidbloom_theme', 'light');
                themeToggleBtn.innerHTML = '<i class="fas fa-moon text-primary"></i>';
            } else {
                document.documentElement.setAttribute('data-theme', 'dark');
                localStorage.setItem('kidbloom_theme', 'dark');
                themeToggleBtn.innerHTML = '<i class="fas fa-sun text-warning"></i>';
            }
        });
    }

    // 3. Automatically inject CSRF hidden token into every same-origin POST form if missing
    const csrfToken = getCsrfToken();
    if (csrfToken) {
        document.querySelectorAll('form').forEach(form => {
            const method = (form.getAttribute('method') || 'GET').toUpperCase();
            if (method === 'POST' && !form.querySelector('input[name="csrf_token"]')) {
                const hidden = document.createElement('input');
                hidden.type = 'hidden';
                hidden.name = 'csrf_token';
                hidden.value = csrfToken;
                form.appendChild(hidden);
            }
        });
    }

    // 4. Counter Animation on Scroll for Hero/Stats
    const counters = document.querySelectorAll('.counter-value');
    if (counters.length > 0) {
        let animated = false;
        const animateCounters = () => {
            if (animated) return;
            const statsSection = document.getElementById('statsSection');
            if (!statsSection) return;
            const rect = statsSection.getBoundingClientRect();
            if (rect.top <= window.innerHeight * 0.95) {
                animated = true;
                counters.forEach(counter => {
                    const target = parseInt(counter.getAttribute('data-target') || '0', 10);
                    if (target <= 0) {
                        counter.innerText = '0';
                        return;
                    }
                    let count = 0;
                    const speed = Math.ceil(target / 30) || 1;
                    const updateCounter = () => {
                        count += speed;
                        if (count >= target) {
                            counter.innerText = target;
                        } else {
                            counter.innerText = count;
                            setTimeout(updateCounter, 25);
                        }
                    };
                    updateCounter();
                });
            }
        };
        window.addEventListener('scroll', animateCounters, { passive: true });
        animateCounters();
    }

    // 5. Auto-dismiss Bootstrap Alerts after 6s
    const alerts = document.querySelectorAll('.alert-dismissible');
    alerts.forEach(alert => {
        setTimeout(() => {
            if (typeof bootstrap !== 'undefined' && bootstrap.Alert) {
                const bsAlert = new bootstrap.Alert(alert);
                bsAlert.close();
            }
        }, 6000);
    });

    // 6. Enforce 10-digit numeric-only input on all telephone fields across modules
    const sanitizeTenDigitPhone = (value) => {
        let val = String(value || '').trim();
        if (val.startsWith('+91')) {
            val = val.slice(3);
        }
        return val.replace(/\D/g, '').slice(0, 10);
    };
    document.querySelectorAll('input[type="tel"]').forEach(telInput => {
        if (telInput.value) {
            telInput.value = sanitizeTenDigitPhone(telInput.value);
        }
        telInput.setAttribute('maxlength', '10');
        telInput.setAttribute('minlength', '10');
        telInput.setAttribute('inputmode', 'numeric');
        telInput.addEventListener('input', () => {
            const cleaned = sanitizeTenDigitPhone(telInput.value);
            if (telInput.value !== cleaned) {
                telInput.value = cleaned;
            }
        });
    });
});

// OTP verification helpers.
function sendOtp(recipient, type, displayBadgeId, purpose = 'register') {
    if (!recipient || !String(recipient).trim()) {
        alert('Please enter a valid recipient for OTP.');
        return;
    }
    const badge = document.getElementById(displayBadgeId);
    if (badge) {
        badge.className = 'small mt-2 text-muted';
        badge.textContent = 'Sending OTP…';
    }
    ['emailVerifyDisplay', 'forgotVerifyDisplay', 'hospVerifyDisplay'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.textContent = '';
    });
    fetch('/api/send-otp', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({ recipient: recipient, type: type, purpose: purpose })
    })
    .then(async res => {
        const data = await res.json();
        if (!res.ok || data.status !== 'success') throw new Error(data.message || 'OTP dispatch failed.');
        return data;
    })
    .then(data => {
        if (badge) {
            badge.className = 'small mt-2 text-success';
            badge.textContent = data.message || 'OTP sent. Check your messages.';
        }
    })
    .catch(err => {
        if (badge) {
            badge.className = 'small mt-2 text-danger';
            badge.textContent = err.message;
        } else {
            alert(err.message);
        }
    });
}

function verifyOtp(recipient, inputId, resultBadgeId, verifiedFlagId, type, purpose = 'register') {
    const input = document.getElementById(inputId);
    const otpInput = input ? input.value.trim() : '';
    const badge = document.getElementById(resultBadgeId);
    if (!otpInput) {
        alert('Please enter the 6-digit OTP.');
        return;
    }
    fetch('/api/verify-otp', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({ recipient: recipient, otp: otpInput, type: type || 'email', purpose: purpose })
    })
    .then(async res => {
        const data = await res.json();
        if (!res.ok || data.status !== 'success') throw new Error(data.message || 'OTP verification failed.');
        return data;
    })
    .then(data => {
        if (badge) {
            badge.className = 'small mt-1 text-success fw-semibold';
            badge.textContent = data.message;
        }
        if (verifiedFlagId && document.getElementById(verifiedFlagId)) {
            document.getElementById(verifiedFlagId).value = 'true';
        }
    })
    .catch(err => {
        if (badge) {
            badge.className = 'small mt-1 text-danger';
            badge.textContent = err.message;
        }
        if (verifiedFlagId && document.getElementById(verifiedFlagId)) {
            document.getElementById(verifiedFlagId).value = 'false';
        }
    });
}

document.addEventListener('DOMContentLoaded', function () {
    const email = document.getElementById('emailInput');
    const phone = document.getElementById('phoneInput');
    const forgotEmail = document.getElementById('forgotEmail');

    if (email) {
        email.addEventListener('input', function () {
            const flag = document.getElementById('emailVerified');
            const wasVerified = flag && flag.value === 'true';
            if (flag) flag.value = 'false';
            const status = document.getElementById('emailVerifyDisplay');
            if (status) {
                if (wasVerified) {
                    status.textContent = 'Email changed. Verify the new address.';
                    status.className = 'small mt-1 text-warning';
                } else {
                    status.textContent = '';
                }
            }
        });
    }
    if (phone) {
        phone.addEventListener('input', function () {
            const flag = document.getElementById('phoneVerified');
            if (flag) flag.value = 'false';
            const status = document.getElementById('phoneVerifyDisplay');
            if (status) {
                status.textContent = 'Mobile number changed. Verify the new number.';
                status.className = 'small mt-1 text-warning';
            }
        });
    }
    if (forgotEmail) {
        forgotEmail.addEventListener('input', function () {
            const flag = document.getElementById('resetEmailVerified');
            if (flag) flag.value = 'false';
            const status = document.getElementById('forgotVerifyDisplay');
            if (status) {
                status.textContent = 'Email changed. Request and verify OTP for this email.';
                status.className = 'small mt-1 text-warning';
            }
        });
    }
});
