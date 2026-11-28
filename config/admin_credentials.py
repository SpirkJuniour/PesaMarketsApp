"""
Secure Administrator Credential Loader & Provisioner for PesaMarkets.

This module is the single authoritative location in the codebase responsible
for reading and provisioning the master administrator account.

Credentials are read strictly from environment variables (configured in the
owner-only `.env` file at the project root) and are never exposed in templates,
public APIs, logs, or standard command output.
"""

import os
from pathlib import Path


def _load_env_if_needed():
    env_path = Path(__file__).resolve().parent.parent / '.env'
    if env_path.exists():
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, val = line.split('=', 1)
                    key = key.strip()
                    val = val.strip().strip("'\"")
                    if key not in os.environ:
                        os.environ[key] = val


def get_admin_credentials():
    """
    Returns a dictionary containing the configured administrator credentials
    from the secure environment configuration (`.env`).
    Raises RuntimeError if required credentials are missing.
    """
    _load_env_if_needed()

    username = os.environ.get('PESA_ADMIN_USERNAME', '').strip()
    email = os.environ.get('PESA_ADMIN_EMAIL', '').strip()
    password = os.environ.get('PESA_ADMIN_PASSWORD', '').strip()

    if not username or not password:
        raise RuntimeError(
            "Administrator credentials (PESA_ADMIN_USERNAME, PESA_ADMIN_PASSWORD) "
            "are not configured in the protected .env file."
        )

    if not email:
        email = 'admin@pesamarkets.com'

    return {
        'username': username,
        'email': email,
        'password': password,
    }


def ensure_admin_account():
    """
    Creates or updates the master administrator superuser account using the
    credentials stored in the protected `.env` file.
    Returns the User instance (never returns or logs plaintext passwords).
    """
    from decimal import Decimal
    from django.contrib.auth.models import User
    from markets.models import UserProfile, Portfolio

    creds = get_admin_credentials()

    admin_user, _ = User.objects.get_or_create(
        username=creds['username'],
        defaults={
            'email': creds['email'],
            'first_name': 'System',
            'last_name': 'Administrator',
            'is_staff': True,
            'is_superuser': True,
            'is_active': True,
        }
    )
    admin_user.email = creds['email']
    admin_user.is_staff = True
    admin_user.is_superuser = True
    admin_user.is_active = True
    admin_user.set_password(creds['password'])
    admin_user.save()

    admin_profile, _ = UserProfile.objects.get_or_create(
        user=admin_user,
        defaults={
            'tier': 'Institutional Admin',
            'cash_balance_usd': Decimal('0.00'),
            'kyc_verified': True,
            'email_verified': True,
            'otp_enabled': False,
        }
    )
    admin_profile.tier = 'Institutional Admin'
    admin_profile.kyc_verified = True
    admin_profile.email_verified = True
    admin_profile.otp_enabled = False
    admin_profile.save()

    Portfolio.objects.get_or_create(
        user=admin_user,
        defaults={
            'name': 'Treasury Operations Portfolio',
            'cash_balance_usd': Decimal('0.00'),
        }
    )

    return admin_user
