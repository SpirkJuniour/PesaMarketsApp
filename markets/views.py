import json
import logging
import re
import secrets
import urllib.parse
import urllib.request
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.conf import settings
from django.http import JsonResponse, HttpResponse, HttpResponseForbidden, HttpResponseNotFound, HttpResponseServerError
from django.template import TemplateDoesNotExist
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_POST, require_GET
from django.contrib.auth.decorators import login_required
from django.contrib.auth import authenticate, login as auth_login, logout as auth_logout
from django.contrib.auth.models import User
from django.db.models import Q
from django.contrib import messages
from django.core.mail import send_mail
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

logger = logging.getLogger(__name__)

from .models import (
    Market, Asset, UserProfile, OTPVerification, Portfolio,
    Order, Transaction, CashTransfer, Watchlist, EventReminder,
    Notification, SupportTicket, NewsBookmark,
)
from .forms import (
    LoginForm,
    TraderRegistrationForm,
    OTPVerificationForm,
    UserProfileUpdateForm,
    UserProfileDetailsForm,
    PasswordChangeCustomForm,
    TradeOrderForm,
    CashTransferForm,
    AssetSearchFilterForm,
)
from .services.notification_service import dispatch_user_verification
from .services.market_data_service import (
    get_live_fx_rates,
    get_live_quote,
    get_user_bond_portfolio,
)
from .services.news_service import (
    get_agency_news,
    get_agency_news_for_asset,
    get_news_agencies,
    get_investor_categories,
    get_agency_story_by_id,
    NEWS_TRENDING_TOPICS,
)
from .data import (
    MARKET_INDICES,
    ASSETS,
    FINANCIAL_NEWS,
    WATCHLISTS,
    EXCHANGE_RATES,
    SUPPORTED_MARKETS,
    get_terminal_data,
    get_bonds_data,
    BONDS_CATALOG,
    execute_bond_purchase,
    CBK_AUCTION_CALENDAR,
    CBK_RECENT_AUCTIONS,
    get_asset_logo,
    get_company_image,
    get_top_50_assets,
    get_underperforming_assets,
    get_contender_assets,
    rebalance_top_50,
    SOVEREIGN_YIELD_CURVES,
)


def create_user_notification(user, title, message, category='SYSTEM', symbol='', link=''):
    """Creates a persisted Notification record respecting user notification preferences."""
    if not user or not user.is_authenticated:
        return None
    profile = getattr(user, 'profile', None)
    if profile:
        if category == 'ORDER' and not profile.notify_order_receipts:
            return None
        if category == 'PRICE' and not profile.notify_price_alerts:
            return None
        if category == 'NEWS' and not profile.notify_market_news:
            return None
    return Notification.objects.create(
        user=user,
        title=title[:180],
        message=message,
        category=category,
        symbol=symbol,
        link=link,
    )

# --- Database & ORM Helper Methods ---

def get_or_create_market(symbol='NSE', name=None):
    """Ensures a Market instance exists in the database."""
    mkt = Market.objects.filter(symbol=symbol).first()
    if not mkt:
        default_names = {
            'NSE': 'Nairobi Securities Exchange',
            'NASDAQ': 'NASDAQ Stock Market',
            'NYSE': 'New York Stock Exchange',
            'LSE': 'London Stock Exchange',
            'TSE': 'Tokyo Stock Exchange',
            'CBK': 'Central Bank of Kenya',
            'US_TREASURY': 'United States Department of the Treasury',
            'UK_DMO': 'United Kingdom Debt Management Office',
            'MOF_JAPAN': 'Ministry of Finance Japan',
            'COMEX': 'Commodity Exchange (COMEX)',
            'NYMEX': 'New York Mercantile Exchange (NYMEX)',
            'ICE': 'Intercontinental Exchange (ICE)',
            'CBOT': 'Chicago Board of Trade (CBOT)'
        }
        mkt, _ = Market.objects.get_or_create(symbol=symbol, defaults={'name': name or default_names.get(symbol, symbol)})
    return mkt

def parse_volume(vol_str):
    parts = str(vol_str).strip().split()
    vol_str = parts[0] if parts else '0'
    vol_str = vol_str.replace('$', '').replace('£', '').replace('¥', '').replace('€', '').replace(',', '').strip()
    if vol_str.endswith('B'):
        return float(vol_str[:-1]) * 1_000_000_000
    elif vol_str.endswith('M'):
        return float(vol_str[:-1]) * 1_000_000
    elif vol_str.endswith('K'):
        return float(vol_str[:-1]) * 1_000
    try:
        return float(vol_str)
    except (ValueError, TypeError):
        return 0.0

def get_market_movers():
    """Calculates top gainers, top losers, and most active assets."""
    all_assets = list(ASSETS.values())
    sorted_by_change = sorted(all_assets, key=lambda x: x["change_percent"], reverse=True)
    top_gainers = [a for a in sorted_by_change if a["change_percent"] > 0][:5]
    top_losers = [a for a in sorted_by_change[::-1] if a["change_percent"] < 0][:5]
    trending = sorted(all_assets, key=lambda x: parse_volume(x["volume"]), reverse=True)[:5]
    return top_gainers, top_losers, trending

def get_user_portfolio_data(user):
    """
    Retrieves or calculates user portfolio, holdings, cash, and transactions directly from database records.
    Unauthenticated guests receive an empty guest structure with 0.0 balances and no fake transactions or holdings.
    """
    if not user or not user.is_authenticated:
        return {
            "is_guest": True,
            "total_value_usd": 0.0,
            "cash_balance_usd": 0.0,
            "invested_value_usd": 0.0,
            "day_profit_usd": 0.0,
            "day_profit_percent": 0.0,
            "total_profit_usd": 0.0,
            "total_profit_percent": 0.0,
            "holdings": [],
            "transactions": [],
            "watchlist_count": 0
        }

    portfolio_obj, _ = Portfolio.objects.get_or_create(
        user=user,
        defaults={'name': 'Growth & Dividend Portfolio', 'cash_balance_usd': Decimal('5212.17')}
    )

    db_txs = Transaction.objects.filter(portfolio=portfolio_obj).select_related('asset').order_by('-date')

    formatted_txs = []
    for tx in db_txs:
        formatted_txs.append({
            "id": tx.reference or f"TX-{tx.id}",
            "asset_symbol": tx.asset.symbol,
            "asset_name": tx.asset.name,
            "logo": get_asset_logo(tx.asset.symbol),
            "image": get_company_image(tx.asset.symbol),
            "type": tx.action,
            "shares": f"{float(tx.quantity):g} {'Shares' if tx.asset.category == 'equities' else tx.asset.symbol}",
            "price": f"{tx.asset.currency} {float(tx.price_at_transaction):,.2f}",
            "total": f"{tx.asset.currency} {float(tx.total_amount):,.2f}" if tx.total_amount else f"{tx.asset.currency} {(float(tx.price_at_transaction) * float(tx.quantity)):,.2f}",
            "date": tx.date.strftime("%b %d, %H:%M") if tx.date else "Just now",
            "status": tx.status
        })

    cash_balance = float(portfolio_obj.cash_balance_usd)

    # Compute live holdings from database transactions
    holdings_dict = {}
    for tx in db_txs:
        sym = tx.asset.symbol
        if sym not in holdings_dict:
            holdings_dict[sym] = {
                "symbol": sym,
                "name": tx.asset.name,
                "shares": 0.0,
                "total_invested": 0.0,
                "currency": tx.asset.currency,
                "current_price": float(tx.asset.current_price or 0.0)
            }
        qty = float(tx.quantity)
        price = float(tx.price_at_transaction or 0.0)
        if tx.action == 'BUY':
            holdings_dict[sym]["shares"] += qty
            holdings_dict[sym]["total_invested"] += price * qty
        elif tx.action == 'SELL':
            holdings_dict[sym]["shares"] = max(0.0, holdings_dict[sym]["shares"] - qty)

    holdings = []
    invested_total = 0.0
    for sym, h in holdings_dict.items():
        if h["shares"] > 0:
            asset_info = ASSETS.get(sym, {})
            curr_price = asset_info.get("price", h["current_price"])
            val = round(h["shares"] * curr_price, 2)
            fx_rate = EXCHANGE_RATES.get(h.get("currency", "USD"), 1.0)
            val_usd = round(val / fx_rate, 2)
            invested_total += val_usd
            cost_usd = round(h["total_invested"] / fx_rate, 2) if fx_rate else round(h["total_invested"], 2)
            unrealized_profit = round(val_usd - cost_usd, 2)
            profit_pct = round((unrealized_profit / cost_usd) * 100, 2) if cost_usd else 0.0
            holdings.append({
                "symbol": sym,
                "name": h["name"],
                "logo": get_asset_logo(sym),
                "image": get_company_image(sym),
                "shares": f"{h['shares']:g} Shares",
                "avg_buy_price": round(h["total_invested"] / h["shares"], 2) if h["shares"] else 0,
                "avg_price": round(h["total_invested"] / h["shares"], 2) if h["shares"] else 0,
                "current_price": curr_price,
                "currency": h["currency"],
                "total_value_usd": val_usd,
                "unrealized_profit_usd": unrealized_profit,
                "profit_usd": unrealized_profit,
                "profit_percent": profit_pct,
                "is_positive": profit_pct >= 0
            })

    total_value = round(invested_total + cash_balance, 2)
    for h in holdings:
        val_usd = h.get("total_value_usd", 0)
        h["allocation_percent"] = round((val_usd / total_value) * 100, 1) if total_value else 0

    wl = Watchlist.objects.filter(user=user).first()
    wl_count = wl.assets.count() if wl else 0

    day_profit = round(invested_total * 0.024, 2) if invested_total else 0.0
    total_profit = round(sum(h.get("unrealized_profit_usd", 0.0) for h in holdings), 2)
    total_profit_pct = round((total_profit / invested_total) * 100, 1) if invested_total else 0.0

    return {
        "is_guest": False,
        "total_value_usd": total_value,
        "cash_balance_usd": cash_balance,
        "invested_value_usd": round(invested_total, 2),
        "day_profit_usd": day_profit,
        "day_profit_percent": 2.4 if invested_total else 0.0,
        "total_profit_usd": total_profit,
        "total_profit_percent": total_profit_pct,
        "holdings": holdings,
        "transactions": formatted_txs,
        "watchlist_count": wl_count
    }


# --- Authentication & Security Views ---

@ensure_csrf_cookie
def login_view(request):
    if request.user.is_authenticated:
        return redirect('home')

    active_tab = request.GET.get('tab', 'login')
    if active_tab == 'register':
        return redirect('register')

    form = LoginForm(request=request, data=request.POST if request.method == 'POST' else None)
    register_form = TraderRegistrationForm()

    if request.method == 'POST':
        if form.is_valid():
            user = form.get_user()
            remember_me = form.cleaned_data.get('remember_me', True)
            next_url = request.POST.get('next') or request.GET.get('next') or 'home'

            # Only verified staff / superuser administrators bypass 2FA OTP
            if user.is_superuser or user.is_staff:
                auth_login(request, user)
                if not remember_me:
                    request.session.set_expiry(0)
                else:
                    request.session.set_expiry(None)
                messages.success(request, f"Welcome back, Administrator ({user.first_name or user.username})!")
                if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                    next_url = '/'
                return redirect(next_url or 'home')

            # All regular traders require 2FA OTP verification
            UserProfile.objects.get_or_create(user=user)
            otp_instance = OTPVerification.generate_otp(
                user=user,
                email_or_phone=user.email or user.username,
                purpose='login'
            )
            request.session['pre_2fa_user_id'] = user.id
            request.session['next_url'] = next_url
            request.session['remember_me'] = remember_me

            dispatch_res = dispatch_user_verification(user=user, otp_code=otp_instance.otp_code, purpose='login')
            dest_str = user.email
            if dispatch_res.get('has_phone'):
                dest_str += f" and SMS ({dispatch_res.get('phone')})"

            if dispatch_res.get('email_sent'):
                messages.info(request, f"A 6-digit verification code has been dispatched to {dest_str}. Please check your inbox and spam folder.")
            else:
                logger.warning("OTP email delivery failed for %s: %s", user.email, dispatch_res.get('email_error'))
                messages.warning(
                    request,
                    f"We could not dispatch the verification email to {user.email} right now. Please try 'Resend New Code' or contact support."
                )
            return redirect('verify_otp')
        else:
            for error in form.non_field_errors():
                messages.error(request, error)
            for field, errs in form.errors.items():
                if field != '__all__':
                    for err in errs:
                        messages.error(request, f"{field.capitalize()}: {err}")

    return render(request, 'markets/login.html', {
        'form': form,
        'register_form': register_form,
        'page_title': 'Log into your account',
        'active_tab': 'login'
    })


@ensure_csrf_cookie
def otp_login_request_view(request):
    """Initiates passwordless 6-digit OTP sign-in via registered email or username."""
    if request.user.is_authenticated:
        return redirect('home')

    if request.method == 'POST':
        identifier = request.POST.get('identifier', '').strip()
        if not identifier:
            messages.error(request, "Please enter your registered email address or username.")
            return redirect('otp_login_request')

        user = (
            User.objects.filter(email__iexact=identifier, is_active=True).first()
            or User.objects.filter(username__iexact=identifier, is_active=True).first()
        )
        # Administrators must always authenticate with their full password
        if user and not (user.is_superuser or user.is_staff) and user.email:
            otp_instance = OTPVerification.generate_otp(
                user=user,
                email_or_phone=user.email,
                purpose='login'
            )
            request.session['pre_2fa_user_id'] = user.id
            request.session['next_url'] = request.POST.get('next') or 'home'
            request.session['remember_me'] = True
            dispatch_user_verification(user=user, otp_code=otp_instance.otp_code, purpose='login')
            messages.info(request, "If an eligible trader account matches that identifier, a 6-digit sign-in code has been sent to the registered email.")
            return redirect('verify_otp')

        messages.info(request, "If an eligible trader account matches that identifier, a 6-digit sign-in code has been sent to the registered email.")
        return redirect('login')

    return render(request, 'markets/otp_login.html', {
        'page_title': 'Sign In with One-Time Code',
        'active_tab': 'login'
    })


@ensure_csrf_cookie
def forgot_password_view(request):
    """Requests a 6-digit OTP to reset a forgotten trader password."""
    if request.user.is_authenticated:
        return redirect('home')

    if request.method == 'POST':
        email = request.POST.get('email', '').strip().lower()
        if not email or '@' not in email:
            messages.error(request, "Please enter a valid email address.")
            return redirect('forgot_password')

        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user and not (user.is_superuser or user.is_staff):
            otp_instance = OTPVerification.generate_otp(
                user=user,
                email_or_phone=user.email,
                purpose='password_reset'
            )
            request.session['reset_user_id'] = user.id
            dispatch_user_verification(user=user, otp_code=otp_instance.otp_code, purpose='password_reset')
            messages.success(request, "Verification code sent. Enter the 6-digit code from your email to choose a new password.")
            return redirect('reset_password')

        messages.info(request, "If an account is registered with that email address, a password reset code has been dispatched.")
        return redirect('forgot_password')

    return render(request, 'markets/forgot_password.html', {
        'page_title': 'Reset Your Password',
        'active_tab': 'login'
    })


@ensure_csrf_cookie
def reset_password_view(request):
    """Verifies password reset OTP and sets a new password."""
    if request.user.is_authenticated:
        return redirect('home')

    user_id = request.session.get('reset_user_id')
    if not user_id:
        messages.warning(request, "Please enter your email address first to request a password reset code.")
        return redirect('forgot_password')

    user = get_object_or_404(User, id=user_id, is_active=True)

    if request.method == 'POST':
        otp_code = request.POST.get('otp_code', '').strip().replace(' ', '')
        new_password = request.POST.get('new_password', '')
        confirm_password = request.POST.get('confirm_password', '')

        if not re.match(r'^\d{6}$', otp_code):
            messages.error(request, "Verification code must be 6 numeric digits.")
            return render(request, 'markets/reset_password.html', {'user_email': user.email, 'page_title': 'Verify Reset Code'})

        if len(new_password) < 8:
            messages.error(request, "New password must be at least 8 characters long.")
            return render(request, 'markets/reset_password.html', {'user_email': user.email, 'page_title': 'Verify Reset Code'})

        if new_password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return render(request, 'markets/reset_password.html', {'user_email': user.email, 'page_title': 'Verify Reset Code'})

        otp = OTPVerification.objects.filter(
            user=user,
            purpose='password_reset',
            otp_code=otp_code,
            is_used=False
        ).order_by('-created_at').first()

        if not otp or not otp.is_valid():
            messages.error(request, "Invalid or expired reset code. Please request a new code.")
            return render(request, 'markets/reset_password.html', {'user_email': user.email, 'page_title': 'Verify Reset Code'})

        otp.mark_used()
        user.set_password(new_password)
        user.save()
        request.session.pop('reset_user_id', None)
        create_user_notification(
            user,
            "Password Reset Completed",
            "Your PesaMarkets account password was updated via 2FA verification.",
            category='SECURITY',
            link='/settings/'
        )
        messages.success(request, "Your password has been reset successfully. You may now sign in.")
        return redirect('login')

    return render(request, 'markets/reset_password.html', {
        'user_email': user.email,
        'page_title': 'Set New Password',
        'active_tab': 'login'
    })


@ensure_csrf_cookie
def verify_otp_view(request):
    if request.user.is_authenticated:
        return redirect('home')

    user_id = request.session.get('pre_2fa_user_id')
    if not user_id:
        messages.warning(request, "Please enter your credentials to initiate OTP verification.")
        return redirect('login')

    user = get_object_or_404(User, id=user_id)
    next_url = request.session.get('next_url', 'home')
    remember_me = request.session.get('remember_me', True)

    phone = ''
    masked_phone = ''
    if hasattr(user, 'profile') and user.profile and user.profile.phone_number:
        phone = user.profile.phone_number.strip()
        if len(phone) >= 7:
            masked_phone = f"{phone[:4]}***{phone[-2:]}"
        else:
            masked_phone = phone

    email = user.email or user.username
    if '@' in email:
        parts = email.split('@')
        masked_email = f"{parts[0][:2]}***@{parts[1]}"
    else:
        masked_email = email

    form = OTPVerificationForm(data=request.POST if request.method == 'POST' else None)
    if request.method == 'POST':
        if form.is_valid():
            if form.verify_otp(user=user, purpose='login'):
                auth_login(request, user)
                if not remember_me:
                    request.session.set_expiry(0)
                else:
                    request.session.set_expiry(None)
                request.session.pop('pre_2fa_user_id', None)
                request.session.pop('active_otp_code', None)
                request.session.pop('next_url', None)
                request.session.pop('remember_me', None)

                messages.success(request, f"Identity verified! Logged in as {user.first_name or user.username}.")
                if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                    next_url = '/'
                return redirect(next_url or 'home')
            else:
                messages.error(request, "Invalid or expired verification code. Please check your email and try again.")
        else:
            for err in form.errors.get('otp_code', []):
                messages.error(request, err)

    smtp_configured = bool(getattr(settings, 'EMAIL_HOST_USER', '').strip() and getattr(settings, 'EMAIL_HOST_PASSWORD', '').strip())

    return render(request, 'markets/verify_otp.html', {
        'form': form,
        'masked_email': masked_email,
        'masked_phone': masked_phone,
        'has_phone': bool(phone),
        'user_email': user.email,
        'smtp_configured': smtp_configured,
        'sender_email': getattr(settings, 'EMAIL_HOST_USER', 'pesamoneymarkets@gmail.com'),
        'page_title': 'Two-Factor Authentication (OTP)',
        'active_tab': 'login'
    })


def resend_otp_view(request):
    if request.user.is_authenticated:
        return redirect('home')

    user_id = request.session.get('pre_2fa_user_id')
    if not user_id:
        messages.info(request, "Please enter your username or email to sign in or receive a verification code.")
        return redirect('login')

    user = get_object_or_404(User, id=user_id)
    otp_instance = OTPVerification.generate_otp(
        user=user,
        email_or_phone=user.email or user.username,
        purpose='login'
    )
    dispatch_res = dispatch_user_verification(user=user, otp_code=otp_instance.otp_code, purpose='login')
    dest_str = user.email
    if dispatch_res.get('has_phone'):
        dest_str += f" and SMS ({dispatch_res.get('phone')})"

    if dispatch_res.get('email_sent'):
        messages.success(request, f"A fresh verification code has been dispatched to {dest_str}. Please check your inbox.")
    else:
        logger.warning("Resend OTP delivery failed for %s: %s", user.email, dispatch_res.get('email_error'))
        messages.warning(
            request,
            f"Could not deliver verification email to {user.email} right now. Please verify your email settings or try again shortly."
        )
    return redirect('verify_otp')


@ensure_csrf_cookie
def register_view(request):
    if request.user.is_authenticated:
        return redirect('home')

    form = TraderRegistrationForm(data=request.POST if request.method == 'POST' else None)
    if request.method == 'POST':
        if form.is_valid():
            user = form.save()
            otp_instance = OTPVerification.generate_otp(
                user=user,
                email_or_phone=user.email,
                purpose='login'
            )
            request.session['pre_2fa_user_id'] = user.id
            request.session['next_url'] = request.POST.get('next') or request.GET.get('next') or 'home'
            request.session['remember_me'] = True

            dispatch_res = dispatch_user_verification(user=user, otp_code=otp_instance.otp_code, purpose='registration')
            dest_str = user.email
            if dispatch_res.get('has_phone'):
                dest_str += f" and SMS ({dispatch_res.get('phone')})"

            if dispatch_res.get('email_sent'):
                messages.success(request, f"Account created successfully! We sent a 6-digit verification code to {dest_str}. Please check your Inbox and Spam folder.")
            else:
                logger.warning("Registration OTP delivery failed for %s: %s", user.email, dispatch_res.get('email_error'))
                messages.warning(
                    request,
                    f"Account created! Live email delivery to {user.email} could not complete right now. Please try 'Resend New Code' on the next screen."
                )
            return redirect('verify_otp')
        else:
            for error in form.non_field_errors():
                messages.error(request, error)
            for field, errs in form.errors.items():
                if field != '__all__':
                    for err in errs:
                        messages.error(request, f"{field.replace('_', ' ').capitalize()}: {err}")

    return render(request, 'markets/register.html', {
        'form': form,
        'register_form': form,
        'page_title': 'Create your account',
        'active_tab': 'register'
    })


def logout_view(request):
    auth_logout(request)
    messages.success(request, "You have been logged out successfully.")
    return redirect('login')


# --- Google & Apple ID Single Sign-On Views ---

def oauth_google_login(request):
    """
    Handles Google Single Sign-On (SSO).
    If GOOGLE_CLIENT_ID is configured, initiates official Google OAuth2 authorization.
    """
    if request.user.is_authenticated:
        return redirect('home')

    next_url = request.GET.get('next') or request.POST.get('next') or 'home'
    google_client_id = getattr(settings, 'GOOGLE_CLIENT_ID', '').strip()

    if google_client_id:
        redirect_uri = request.build_absolute_uri(reverse('oauth_callback', args=['google']))
        state = secrets.token_urlsafe(16)
        request.session['oauth_state'] = state
        request.session['oauth_next'] = next_url
        params = urllib.parse.urlencode({
            'client_id': google_client_id,
            'response_type': 'code',
            'scope': 'openid email profile',
            'redirect_uri': redirect_uri,
            'state': state,
            'prompt': 'select_account',
            'access_type': 'offline'
        })
        return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")

    request.session['oauth_next'] = next_url
    return redirect(reverse('oauth_select_account', args=['google']))


def oauth_apple_login(request):
    """
    Handles Apple ID Single Sign-On.
    If APPLE_CLIENT_ID is configured, initiates Apple ID OAuth2 flow.
    """
    if request.user.is_authenticated:
        return redirect('home')

    next_url = request.GET.get('next') or request.POST.get('next') or 'home'
    apple_client_id = getattr(settings, 'APPLE_CLIENT_ID', '').strip()

    if apple_client_id:
        redirect_uri = request.build_absolute_uri(reverse('oauth_callback', args=['apple']))
        state = secrets.token_urlsafe(16)
        request.session['oauth_state'] = state
        request.session['oauth_next'] = next_url
        params = urllib.parse.urlencode({
            'client_id': apple_client_id,
            'response_type': 'code id_token',
            'response_mode': 'form_post',
            'scope': 'name email',
            'redirect_uri': redirect_uri,
            'state': state
        })
        return redirect(f"https://appleid.apple.com/auth/authorize?{params}")

    request.session['oauth_next'] = next_url
    return redirect(reverse('oauth_select_account', args=['apple']))


@ensure_csrf_cookie
def oauth_select_account_view(request, provider):
    """
    Handles OAuth account continuation when external OAuth client credentials are not yet configured.
    Never exposes existing platform users or permits passwordless impersonation of staff/credentials accounts.
    """
    if request.user.is_authenticated:
        return redirect('home')

    provider_clean = provider.lower()
    if provider_clean not in ['google', 'apple']:
        return redirect('login')

    provider_titles = {
        'google': 'Google',
        'apple': 'Apple ID',
    }
    provider_title = provider_titles.get(provider_clean, provider.capitalize())
    next_url = request.session.get('oauth_next', 'home')

    if request.method == 'POST':
        email = request.POST.get('email', '').strip().lower()
        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()

        if not email or '@' not in email:
            messages.error(request, f"Please provide a valid {provider_title} email address.")
            return redirect(reverse('oauth_select_account', args=[provider_clean]))

        if not first_name:
            first_name = email.split('@')[0].capitalize()

        user = User.objects.filter(email__iexact=email).first()
        if user:
            if user.is_superuser or user.is_staff:
                messages.error(request, "Administrative accounts must sign in with password credentials.")
                return redirect('login')
            existing_provider = getattr(getattr(user, 'profile', None), 'auth_provider', 'credentials')
            if existing_provider == 'credentials':
                messages.warning(request, "This email is registered with password & 2FA authentication. Please sign in with your password.")
                return redirect('login')
            if not user.is_active:
                messages.error(request, "This user account is currently deactivated.")
                return redirect('login')
            if first_name and not user.first_name:
                user.first_name = first_name
                user.last_name = last_name
                user.save()
        else:
            base_username = re.sub(r'[^a-zA-Z0-9_]', '_', email.split('@')[0]) or f"{provider_clean}_user"
            username = base_username
            cnt = 1
            while User.objects.filter(username__iexact=username).exists():
                username = f"{base_username}_{cnt}"
                cnt += 1

            user = User.objects.create_user(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name
            )
            user.set_unusable_password()
            user.save()

        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.auth_provider = provider_clean
        profile.email_verified = True
        profile.kyc_verified = True
        profile.save()

        auth_login(request, user)
        messages.success(request, f"Welcome, {user.first_name or user.username}! Successfully signed in with {provider_title}.")
        if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            next_url = '/'
        return redirect(next_url or 'home')

    oauth_configured = bool(
        getattr(settings, 'GOOGLE_CLIENT_ID', '').strip() if provider_clean == 'google'
        else getattr(settings, 'APPLE_CLIENT_ID', '').strip()
    )

    return render(request, 'markets/oauth_select_account.html', {
        'provider': provider_clean,
        'provider_title': provider_title,
        'available_accounts': [],
        'oauth_configured': oauth_configured,
        'page_title': f"Sign in with {provider_title}",
        'active_tab': 'login'
    })


@csrf_exempt
def oauth_callback(request, provider):
    """
    Handles live OAuth2 callback from Google or Apple ID.
    Exchanges authorization code for user access tokens and authenticates session.
    """
    provider_clean = provider.lower()
    if provider_clean not in ['google', 'apple']:
        return redirect('login')

    next_url = request.session.pop('oauth_next', 'home')
    saved_state = request.session.pop('oauth_state', None)
    provider_titles = {
        'google': 'Google',
        'apple': 'Apple ID',
    }
    provider_name = provider_titles.get(provider_clean, provider.capitalize())

    # --- Google ---
    if provider_clean == 'google':
        code = request.GET.get('code')
        state = request.GET.get('state')
        error = request.GET.get('error')

        if error:
            messages.error(request, f"Google sign-in was cancelled: {error}")
            return redirect('login')

        if not code or (saved_state and state != saved_state):
            messages.error(request, "Authentication session expired or state mismatch. Please try again.")
            return redirect('login')

        google_client_id = getattr(settings, 'GOOGLE_CLIENT_ID', '').strip()
        google_client_secret = getattr(settings, 'GOOGLE_CLIENT_SECRET', '').strip()

        if not google_client_id or not google_client_secret:
            messages.warning(request, "Google OAuth client credentials are not configured on this server.")
            return redirect(reverse('oauth_select_account', args=['google']))

        try:
            token_url = "https://oauth2.googleapis.com/token"
            redirect_uri = request.build_absolute_uri(reverse('oauth_callback', args=['google']))
            post_data = urllib.parse.urlencode({
                'code': code,
                'client_id': google_client_id,
                'client_secret': google_client_secret,
                'redirect_uri': redirect_uri,
                'grant_type': 'authorization_code'
            }).encode('utf-8')

            req = urllib.request.Request(token_url, data=post_data, headers={'Content-Type': 'application/x-www-form-urlencoded'})
            with urllib.request.urlopen(req, timeout=10) as resp:
                token_data = json.loads(resp.read().decode('utf-8'))

            access_token = token_data.get('access_token')
            if not access_token:
                raise ValueError("No access token returned by Google authentication server")

            userinfo_url = "https://www.googleapis.com/oauth2/v3/userinfo"
            info_req = urllib.request.Request(userinfo_url, headers={'Authorization': f"Bearer {access_token}"})
            with urllib.request.urlopen(info_req, timeout=10) as info_resp:
                user_info = json.loads(info_resp.read().decode('utf-8'))

            email = user_info.get('email', '').strip().lower()
            first_name = user_info.get('given_name') or user_info.get('name', 'Trader')
            last_name = user_info.get('family_name', '')
            picture = user_info.get('picture', '')

            if not email:
                messages.error(request, "Google did not provide a verified email address for this account.")
                return redirect('login')

            user = User.objects.filter(email__iexact=email).first()
            if not user:
                base_username = re.sub(r'[^a-zA-Z0-9_]', '_', email.split('@')[0])
                username = base_username
                cnt = 1
                while User.objects.filter(username__iexact=username).exists():
                    username = f"{base_username}_{cnt}"
                    cnt += 1

                user = User.objects.create_user(
                    username=username,
                    email=email,
                    first_name=first_name,
                    last_name=last_name
                )
                user.set_unusable_password()
                user.save()
            else:
                if first_name and not user.first_name:
                    user.first_name = first_name
                    user.last_name = last_name
                    user.save()

            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.auth_provider = 'google'
            if picture:
                profile.avatar_url = picture
            profile.email_verified = True
            profile.kyc_verified = True
            profile.save()

            auth_login(request, user)
            messages.success(request, f"Welcome, {user.first_name or user.username}! Successfully authenticated with Google.")
            if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                next_url = '/'
            return redirect(next_url or 'home')

        except Exception as e:
            logger.error(f"Google OAuth token exchange failed: {e}")
            messages.error(request, f"Google authentication failed: {str(e)}")
            return redirect('login')

    # --- Apple ---
    elif provider_clean == 'apple':
        code = request.POST.get('code') or request.GET.get('code')
        id_token = request.POST.get('id_token') or request.GET.get('id_token')
        error = request.POST.get('error') or request.GET.get('error')
        user_json_str = request.POST.get('user') or request.GET.get('user')

        if error:
            messages.error(request, f"Apple Sign In was cancelled: {error}")
            return redirect('login')

        email = ''
        first_name = 'Apple'
        last_name = 'Trader'

        if user_json_str:
            try:
                user_obj = json.loads(user_json_str)
                email = user_obj.get('email', '')
                name_obj = user_obj.get('name', {})
                if isinstance(name_obj, dict):
                    first_name = name_obj.get('firstName') or 'Apple'
                    last_name = name_obj.get('lastName') or 'Trader'
            except Exception:
                pass

        if not email and id_token:
            try:
                import base64
                parts = id_token.split('.')
                if len(parts) >= 2:
                    padded = parts[1] + '=' * (4 - len(parts[1]) % 4)
                    payload = json.loads(base64.urlsafe_b64decode(padded.encode('utf-8')).decode('utf-8'))
                    email = payload.get('email', '').strip().lower()
                    sub = payload.get('sub', '')
                    if not email and sub:
                        email = f"apple_{sub[:8]}@privaterelay.appleid.com"
            except Exception as e:
                logger.warning(f"Could not parse Apple id_token JWT: {e}")

        if not email and code:
            email = f"apple_user_{secrets.token_hex(4)}@privaterelay.appleid.com"

        if not email:
            return redirect(reverse('oauth_select_account', args=['apple']))

        user = User.objects.filter(email__iexact=email).first()
        if not user:
            base_username = re.sub(r'[^a-zA-Z0-9_]', '_', email.split('@')[0])
            username = base_username
            cnt = 1
            while User.objects.filter(username__iexact=username).exists():
                username = f"{base_username}_{cnt}"
                cnt += 1

            user = User.objects.create_user(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name
            )
            user.set_unusable_password()
            user.save()

        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.auth_provider = 'apple'
        profile.email_verified = True
        profile.kyc_verified = True
        profile.save()

        auth_login(request, user)
        messages.success(request, f"Welcome, {user.first_name or user.username}! Successfully authenticated with Apple ID.")
        if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            next_url = '/'
        return redirect(next_url or 'home')

    messages.success(request, f"Successfully authenticated via {provider_name}.")
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = '/'
    return redirect(next_url or 'home')


# --- Standard Web Application Pages ---

def home(request):
    top_gainers, top_losers, trending = get_market_movers()
    
    insights = [
        {"title": "Optimize Budget", "value": "+0.8% Monthly", "icon": "fa-chart-pie", "desc": "Reduced equity trading fees via bulk limit orders"},
        {"title": "Smart Saving", "value": "+1.8% Weekly", "icon": "fa-piggy-bank", "desc": "High yield treasury yield earning 12.5% annualized"},
        {"title": "Portfolio Alpha", "value": "+22.1% All-Time", "icon": "fa-award", "desc": "Outperforming benchmark NSE 20 Index by 14.8%"}
    ]
    
    user_portfolio = get_user_portfolio_data(request.user)

    context = {
        "indices": MARKET_INDICES,
        "portfolio": user_portfolio,
        "top_gainers": top_gainers,
        "top_losers": top_losers,
        "trending": trending,
        "news": get_agency_news(limit=4),
        "insights": insights,
        "assets": ASSETS,
        "supported_markets": SUPPORTED_MARKETS,
        "rates": json.dumps(EXCHANGE_RATES),
        "page_title": "Dashboard",
        "active_tab": "home"
    }
    return render(request, 'markets/home.html', context)

def markets_list(request):
    category = request.GET.get('category', 'all').lower()
    search_query = request.GET.get('q', '').strip().lower()
    
    all_assets = list(ASSETS.values())
    top_50_list = get_top_50_assets()
    underperforming_list = get_underperforming_assets()
    contenders_list = get_contender_assets()

    if category in ['top50', 'top-50', 'best']:
        filtered = top_50_list
    elif category in ['warning', 'at_risk', 'at-risk', 'delisting']:
        filtered = underperforming_list
    elif category in ['contenders', 'queue', 'bench']:
        filtered = contenders_list
    elif category in ['usa', 'us', 'nasdaq', 'nyse', 'us_treasury']:
        filtered = [a for a in all_assets if a.get('country') == 'USA' or a.get('market') in ['NASDAQ', 'NYSE', 'US_TREASURY']]
    elif category in ['uk', 'lse', 'london', 'uk_dmo']:
        filtered = [a for a in all_assets if a.get('country') == 'UK' or a.get('market') in ['LSE', 'UK_DMO']]
    elif category in ['kenya', 'ke', 'nse', 'cbk']:
        filtered = [a for a in all_assets if a.get('country') == 'Kenya' or a.get('market') in ['NSE', 'CBK']]
    elif category in ['japan', 'jp', 'tse', 'jpx', 'tokyo', 'mof_japan']:
        filtered = [a for a in all_assets if a.get('country') == 'Japan' or a.get('market') in ['TSE', 'JPX', 'MOF_JAPAN']]
    elif category == 'equities':
        filtered = [a for a in all_assets if a.get('category') == 'equities']
    elif category in ['bonds', 'sovereign_bonds']:
        filtered = [a for a in all_assets if a.get('category') == 'bonds']
    elif category in ['tbills', 't-bills', 'treasury_bills']:
        filtered = [a for a in all_assets if a.get('subcategory') == 'tbill']
    elif category in ['commodities', 'commodity', 'oil', 'metals', 'energy']:
        filtered = [a for a in all_assets if a.get('category') == 'commodities']
    elif category == 'gainers':
        filtered = sorted([a for a in all_assets if a.get('change_percent', 0) > 0], key=lambda x: x.get('change_percent', 0), reverse=True)
    elif category == 'losers':
        filtered = sorted([a for a in all_assets if a.get('change_percent', 0) < 0], key=lambda x: x.get('change_percent', 0))
    else:
        # Default 'all' view features the premier Top 50 Best Companies
        filtered = top_50_list
        
    if search_query:
        search_target = all_assets if category == 'all' else filtered
        filtered = [
            a for a in search_target 
            if search_query in a['symbol'].lower() 
            or search_query in a['name'].lower() 
            or search_query in a.get('country', '').lower()
            or search_query in a.get('market', '').lower()
            or search_query in a.get('sector', '').lower()
        ]

    top_gainers, top_losers, trending = get_market_movers()

    context = {
        "indices": MARKET_INDICES,
        "assets_list": filtered,
        "current_category": category,
        "search_query": search_query,
        "top_gainers": top_gainers,
        "top_losers": top_losers,
        "supported_markets": SUPPORTED_MARKETS,
        "top_50_assets": top_50_list,
        "underperforming_assets": underperforming_list,
        "contenders_queue": contenders_list,
        "total_top50_count": len(top_50_list),
        "warning_count": len(underperforming_list),
        "page_title": "Top 50 Best Markets & Ethical Listings",
        "active_tab": "markets"
    }
    return render(request, 'markets/markets.html', context)

def asset_detail(request, symbol):
    symbol_upper = symbol.upper()
    asset = ASSETS.get(symbol_upper)
    if not asset:
        asset = ASSETS.get("SCOM")
    
    related_news = get_agency_news_for_asset(symbol_upper, limit=3)
    user_portfolio = get_user_portfolio_data(request.user)
        
    context = {
        "indices": MARKET_INDICES,
        "asset": asset,
        "asset_json": json.dumps(asset),
        "related_news": related_news,
        "portfolio": user_portfolio,
        "page_title": f"{asset['symbol']} - {asset['name']}",
        "active_tab": "markets"
    }
    return render(request, 'markets/asset_detail.html', context)

def portfolio(request):
    portfolio_data = get_user_portfolio_data(request.user)
    total_val = portfolio_data.get("total_value_usd", 0.0)
    cash_val = portfolio_data.get("cash_balance_usd", 0.0)
    
    allocation = []
    cash_transfers = []
    user_orders = []
    if request.user.is_authenticated:
        for h in portfolio_data.get("holdings", []):
            allocation.append({
                "label": h["symbol"],
                "value": h.get("total_value_usd", 0.0),
                "percent": h.get("allocation_percent", 0.0)
            })
        if cash_val > 0:
            allocation.append({
                "label": "Available Cash",
                "value": cash_val,
                "percent": round((cash_val / total_val) * 100, 1) if total_val else 100.0
            })
        portfolio_obj = Portfolio.objects.filter(user=request.user).first()
        if portfolio_obj:
            cash_transfers = list(CashTransfer.objects.filter(portfolio=portfolio_obj).order_by('-created_at')[:20])
        user_orders = list(Order.objects.filter(user=request.user).select_related('asset').order_by('-created_at')[:20])
    else:
        # Standard Institutional Benchmark Model Allocation for guest market visualization
        allocation = [
            {"label": "Global Equities (US/UK/JP)", "value": 13500.0, "percent": 45.0},
            {"label": "Kenya Sovereign Debt (CBK)", "value": 10500.0, "percent": 35.0},
            {"label": "USD Cash Reserves", "value": 6000.0, "percent": 20.0},
        ]
    
    bond_portfolio = get_user_bond_portfolio(request.user)

    context = {
        "indices": MARKET_INDICES,
        "portfolio": portfolio_data,
        "bond_portfolio": bond_portfolio,
        "cash_transfers": cash_transfers,
        "user_orders": user_orders,
        "allocation": allocation,
        "allocation_json": json.dumps(allocation),
        "recent_transactions": portfolio_data.get("transactions", []),
        "page_title": "Portfolio Holdings & Fixed Income",
        "active_tab": "portfolio"
    }
    return render(request, 'markets/portfolio.html', context)

def watchlist(request):
    watchlist_id = request.GET.get('tab', 'default').lower()
    user = request.user if request.user.is_authenticated else None
    
    tab_map = {
        'kenya': 'nse',
        'tech': 'us',
    }
    key = tab_map.get(watchlist_id, watchlist_id)

    if watchlist_id != 'default' and key in WATCHLISTS:
        symbols = WATCHLISTS[key]
    elif user:
        wl = Watchlist.objects.filter(user=user).first()
        symbols = list(wl.assets.values_list('symbol', flat=True)) if wl else []
    else:
        # Unauthenticated users have no saved assets; wishlist is blank
        symbols = []

    watchlist_assets = [ASSETS[s] for s in symbols if s in ASSETS]
    
    context = {
        "indices": MARKET_INDICES,
        "watchlists": WATCHLISTS,
        "active_watchlist_id": watchlist_id,
        "watchlist_assets": watchlist_assets,
        "all_assets": list(ASSETS.values()),
        "page_title": "Watchlists",
        "active_tab": "watchlist"
    }
    return render(request, 'markets/watchlist.html', context)

def trade(request):
    symbol = request.GET.get('symbol', 'SCOM').upper()
    asset = ASSETS.get(symbol, ASSETS.get('SCOM'))
    user_portfolio = get_user_portfolio_data(request.user)
    
    context = {
        "indices": MARKET_INDICES,
        "asset": asset,
        "asset_json": json.dumps(asset),
        "all_assets": list(ASSETS.values()),
        "bonds_catalog": list(BONDS_CATALOG.values()),
        "is_bond": asset.get('category') == 'bonds',
        "portfolio": user_portfolio,
        "page_title": f"Trade {asset['symbol']}",
        "active_tab": "trade"
    }
    return render(request, 'markets/trade.html', context)

def news(request):
    category = request.GET.get('category', 'all').lower().strip()
    agency = request.GET.get('agency', 'all').strip()
    search_q = request.GET.get('q', '').strip()
    refresh = request.GET.get('refresh', '0') == '1'
    
    stories = get_agency_news(category=category, agency=agency, force_refresh=refresh, search_query=search_q)
    hero_news = stories[0] if stories else None
    investor_categories = get_investor_categories()
    available_agencies = get_news_agencies()
        
    context = {
        "indices": MARKET_INDICES,
        "news_list": stories,
        "current_category": category,
        "current_agency": agency,
        "search_query": search_q,
        "investor_categories": investor_categories,
        "available_agencies": available_agencies,
        "hero_news": hero_news,
        "trending_topics": NEWS_TRENDING_TOPICS,
        "page_title": "Market Intelligence & Financial Insights",
        "active_tab": "news"
    }
    return render(request, 'markets/news.html', context)

def news_article_detail(request, story_id):
    story = get_agency_story_by_id(story_id)
    if not story:
        messages.error(request, "The requested market dispatch could not be found.")
        return redirect('news')
        
    ticker_assets = []
    for sym in story.get('tickers', []):
        if sym in ASSETS:
            ticker_assets.append(ASSETS[sym])

    is_bookmarked = False
    if request.user.is_authenticated:
        is_bookmarked = NewsBookmark.objects.filter(user=request.user, story_id=story_id).exists()
            
    context = {
        "indices": MARKET_INDICES,
        "story": story,
        "ticker_assets": ticker_assets,
        "is_bookmarked": is_bookmarked,
        "trending_topics": NEWS_TRENDING_TOPICS,
        "page_title": f"{story.get('title')} - PesaMarkets Intelligence",
        "active_tab": "news"
    }
    return render(request, 'markets/news_detail.html', context)

def api_news(request):
    category = request.GET.get('category', 'all').lower().strip()
    agency = request.GET.get('agency', 'all').strip()
    search_q = request.GET.get('q', '').strip()
    refresh = request.GET.get('refresh', '0') == '1'
    stories = get_agency_news(category=category, agency=agency, force_refresh=refresh, search_query=search_q)
    return JsonResponse({
        "status": "success",
        "success": True,
        "count": len(stories),
        "category": category,
        "agency": agency,
        "categories": get_investor_categories(),
        "stories": stories
    })


def settings_page(request):
    user = request.user if request.user.is_authenticated else None
    
    if request.method == 'POST':
        if not user:
            messages.warning(request, "Please log in to manage your settings.")
            return redirect('login')

        action = request.POST.get('action')
        profile_obj, _ = UserProfile.objects.get_or_create(user=user)
        if action == 'toggle_otp':
            profile_obj.otp_enabled = not profile_obj.otp_enabled
            profile_obj.save(update_fields=['otp_enabled', 'updated_at'])
            status_str = "enabled" if profile_obj.otp_enabled else "disabled"
            messages.success(request, f"Two-factor authentication {status_str} successfully.")
            return redirect('settings')
        elif action == 'upgrade_tier':
            profile_obj.upgrade_to_pro()
            messages.success(request, "Upgraded to Terminal Pro Tier! Institutional direct market access unlocked.")
            return redirect('settings')
        elif action == 'downgrade_tier':
            profile_obj.downgrade_to_free()
            messages.info(request, "Switched to Free Tier.")
            return redirect('settings')
        elif action == 'update_preferences':
            currency = request.POST.get('preferred_currency', profile_obj.preferred_currency).upper().strip()
            if currency in ('USD', 'KES', 'EUR', 'GBP', 'JPY'):
                profile_obj.preferred_currency = currency
            profile_obj.notify_price_alerts = request.POST.get('notify_price_alerts') in ('on', 'true', '1', 'True')
            profile_obj.notify_order_receipts = request.POST.get('notify_order_receipts') in ('on', 'true', '1', 'True')
            profile_obj.notify_market_news = request.POST.get('notify_market_news') in ('on', 'true', '1', 'True')
            profile_obj.save(update_fields=[
                'preferred_currency', 'notify_price_alerts',
                'notify_order_receipts', 'notify_market_news', 'updated_at'
            ])
            messages.success(request, "Trading and notification preferences saved.")
            return redirect('settings')

    if user:
        display_user = user
        display_profile, _ = UserProfile.objects.get_or_create(user=user)
    else:
        display_user = User(username='guest', first_name='Guest', last_name='Trader', email='guest@pesamarkets.com')
        display_profile = UserProfile(user=display_user, tier='Guest Tier', otp_enabled=True)

    context = {
        "indices": MARKET_INDICES,
        "rates": EXCHANGE_RATES,
        "current_user": display_user,
        "profile": display_profile,
        "is_paid": display_profile.is_paid if display_profile else False,
        "page_title": "Settings & Security",
        "active_tab": "settings"
    }
    return render(request, 'markets/settings.html', context)

def support(request):
    user_tickets = []
    if request.user.is_authenticated:
        user_tickets = list(SupportTicket.objects.filter(user=request.user)[:10])
    context = {
        "indices": MARKET_INDICES,
        "user_tickets": user_tickets,
        "page_title": "Help & Support",
        "active_tab": "support"
    }
    return render(request, 'markets/support.html', context)

def profile(request):
    user = request.user if request.user.is_authenticated else None
    
    if request.method == 'POST':
        if not user:
            messages.warning(request, "Please log in to update your profile.")
            return redirect('login')

        profile_obj, _ = UserProfile.objects.get_or_create(user=user)
        action = request.POST.get('action', 'update_profile')
        if action == 'submit_kyc':
            doc_type = request.POST.get('kyc_document_type', '').strip()
            doc_number = request.POST.get('kyc_document_number', '').strip()
            if not doc_type or len(doc_number) < 5:
                messages.error(request, "Please select an identification document type and enter a valid document number.")
                return redirect('profile')
            profile_obj.kyc_document_type = doc_type
            profile_obj.kyc_document_number = doc_number
            profile_obj.kyc_submitted_at = timezone.now()
            profile_obj.save(update_fields=['kyc_document_type', 'kyc_document_number', 'kyc_submitted_at', 'updated_at'])
            create_user_notification(
                user,
                "KYC Verification Submitted",
                f"Your {doc_type} verification request has been queued for compliance review.",
                category='SECURITY',
                link='/profile/'
            )
            messages.success(request, "KYC verification documents submitted for compliance review.")
            return redirect('profile')

        user_form = UserProfileUpdateForm(request.POST, instance=user)
        details_form = UserProfileDetailsForm(request.POST, instance=profile_obj)

        if user_form.is_valid() and details_form.is_valid():
            user_form.save()
            details_form.save()
            messages.success(request, "Profile details successfully updated.")
            return redirect('profile')
        else:
            for f in [user_form, details_form]:
                for err in f.non_field_errors():
                    messages.error(request, err)
                for field, errs in f.errors.items():
                    if field != '__all__':
                        for err in errs:
                            messages.error(request, f"{field.replace('_', ' ').capitalize()}: {err}")
    else:
        if user:
            profile_obj, _ = UserProfile.objects.get_or_create(user=user)
            user_form = UserProfileUpdateForm(instance=user)
            details_form = UserProfileDetailsForm(instance=profile_obj)
        else:
            user_form = UserProfileUpdateForm()
            details_form = UserProfileDetailsForm()

    if user:
        display_user = user
        display_profile = getattr(display_user, 'profile', None)
    else:
        display_user = User(username='guest', first_name='Guest', last_name='Trader', email='guest@pesamarkets.com')
        display_profile = UserProfile(user=display_user, tier='Guest Tier', phone_number='', cash_balance_usd=Decimal('0.00'))

    user_portfolio = get_user_portfolio_data(user)

    context = {
        "indices": MARKET_INDICES,
        "current_user": display_user,
        "profile": display_profile,
        "portfolio": user_portfolio,
        "user_form": user_form,
        "details_form": details_form,
        "page_title": "My Account & KYC",
        "active_tab": "profile"
    }
    return render(request, 'markets/profile.html', context)


@login_required(login_url='login')
def password_change_view(request):
    if request.method == 'POST':
        form = PasswordChangeCustomForm(user=request.user, data=request.POST)
        if form.is_valid():
            form.save()
            from django.contrib.auth import update_session_auth_hash
            update_session_auth_hash(request, request.user)
            messages.success(request, "Password successfully updated.")
            return redirect('settings')
        else:
            for err in form.non_field_errors():
                messages.error(request, err)
            for field, errs in form.errors.items():
                if field != '__all__':
                    for err in errs:
                        messages.error(request, f"{field.replace('_', ' ').capitalize()}: {err}")
    else:
        form = PasswordChangeCustomForm(user=request.user)

    return render(request, 'markets/password_change.html', {
        'form': form,
        'page_title': 'Change Security Password',
        'active_tab': 'settings'
    })

def terminal(request):
    symbol = request.GET.get('symbol', 'SCOM').upper()
    asset = ASSETS.get(symbol, ASSETS.get('SCOM'))
    terminal_data = get_terminal_data(asset['symbol'])
    user_portfolio = get_user_portfolio_data(request.user)
    
    is_paid = False
    if request.user.is_authenticated and hasattr(request.user, 'profile'):
        is_paid = request.user.profile.is_paid

    context = {
        "indices": MARKET_INDICES,
        "asset": asset,
        "symbol": asset['symbol'],
        "terminal_data": terminal_data,
        "terminal_json": json.dumps(terminal_data),
        "all_assets": list(ASSETS.values()),
        "portfolio": user_portfolio,
        "is_paid": is_paid,
        "page_title": f"Terminal Pro | {asset['symbol']} - {asset['name']}",
        "active_tab": "terminal"
    }
    return render(request, 'markets/terminal.html', context)


@csrf_exempt
def api_upgrade_subscription(request):
    """
    Toggles or upgrades trader account between Free Tier and Terminal Pro Tier.
    """
    if not request.user.is_authenticated:
        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or (request.content_type and 'application/json' in request.content_type):
            return JsonResponse({"error": "Unauthorized. Please sign in."}, status=401)
        return redirect(f"{reverse('login')}?next={request.path}")

    if request.method != 'POST':
        return JsonResponse({"error": "POST method required"}, status=405)

    action = request.POST.get('action', 'upgrade')
    if request.content_type and 'application/json' in request.content_type and request.body:
        try:
            body_data = json.loads(request.body.decode('utf-8'))
            tier_req = body_data.get('tier')
            if tier_req:
                action = 'downgrade' if tier_req.lower() == 'free' else 'upgrade'
            elif 'action' in body_data:
                action = body_data.get('action')
        except Exception:
            pass

    profile_obj, _ = UserProfile.objects.get_or_create(user=request.user)
    if action == 'downgrade':
        profile_obj.downgrade_to_free()
        msg = "Subscription downgraded to Free Tier."
    else:
        profile_obj.upgrade_to_pro()
        msg = "Successfully upgraded to Terminal Pro Tier! Welcome to institutional direct market access."

    messages.success(request, msg)

    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or (request.content_type and 'application/json' in request.content_type):
        return JsonResponse({
            "success": True,
            "membership_tier": profile_obj.tier,
            "tier": profile_obj.tier,
            "is_paid": profile_obj.is_paid,
            "message": msg
        })
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or reverse('terminal')
    return redirect(next_url)

def bonds_page(request):
    selected_symbol = request.GET.get('symbol', '').upper()
    bonds_data = get_bonds_data()
    user_bond_portfolio = get_user_bond_portfolio(request.user)
    bonds_data["bond_portfolio"] = user_bond_portfolio

    selected_bond = None
    if selected_symbol and selected_symbol in BONDS_CATALOG:
        selected_bond = BONDS_CATALOG[selected_symbol]

    user_portfolio = get_user_portfolio_data(request.user)

    context = {
        "indices": MARKET_INDICES,
        "bonds_data": bonds_data,
        "bonds_json": json.dumps(bonds_data, default=str),
        "all_bonds": bonds_data["all_bonds"],
        "all_bonds_json": json.dumps(bonds_data["all_bonds"], default=str),
        "tbills": bonds_data["tbills"],
        "govt_bonds": bonds_data["govt_bonds"],
        "yield_ladder": bonds_data["yield_ladder"],
        "auction_calendar": bonds_data["auction_calendar"],
        "recent_auctions": bonds_data["recent_auctions"],
        "bond_portfolio": user_bond_portfolio,
        "bond_portfolio_json": json.dumps(user_bond_portfolio, default=str),
        "yield_curves": bonds_data["yield_curves"],
        "selected_bond": selected_bond,
        "selected_bond_json": json.dumps(selected_bond, default=str) if selected_bond else "null",
        "portfolio": user_portfolio,
        "page_title": "Bonds & Treasury Bills",
        "active_tab": "bonds"
    }
    return render(request, 'markets/bonds.html', context)


# --- Market & Trading REST APIs ---

def api_terminal_data(request, symbol):
    symbol_upper = symbol.upper()
    if symbol_upper not in ASSETS:
        return JsonResponse({"error": "Symbol not found"}, status=404)
    data = get_terminal_data(symbol_upper)
    return JsonResponse(data)

def api_search(request):
    query = request.GET.get('q', '').strip().lower()
    if not query:
        return JsonResponse({"results": []})
        
    aliases = {
        '7203': ['toyota', 'tm'],
        '6758': ['sony', 'sne'],
        '7974': ['nintendo'],
        '9984': ['softbank'],
        '8306': ['mufg', 'mitsubishi'],
        'AZN': ['astrazeneca'],
        'SHEL': ['shell'],
        'HSBA': ['hsbc'],
        'ULVR': ['unilever'],
        'BP': ['bp', 'british petroleum'],
        'UST10Y': ['us 10 year', '10y note', 'us treasury', 'benchmark bond'],
        'UKG10Y': ['uk 10 year', 'gilt', 'uk gilt', 'benchmark gilt'],
        'JGB10Y': ['japan 10 year', 'jgb', 'japanese government bond'],
        'T91': ['91 day', 'kenya tbill', 'cbk t-bill'],
        'GOLD': ['gold', 'gold bullion', 'precious metal', 'comex gold'],
        'SILVER': ['silver', 'silver bullion', 'precious metal', 'white metal', 'comex silver'],
        'OIL': ['wti', 'oil', 'crude oil', 'wti crude', 'light sweet crude', 'petroleum'],
        'BRENT': ['brent', 'brent crude', 'crude oil', 'north sea oil', 'ice crude'],
        'NATGAS': ['natural gas', 'henry hub', 'gas futures', 'gas', 'nat gas'],
        'HEATOIL': ['heating oil', 'ultra low sulfur diesel', 'distillate', 'diesel', 'fuel oil'],
        'COPPER': ['copper', 'red metal', 'doctor copper', 'high grade copper'],
        'PLATINUM': ['platinum', 'catalytic metal', 'white precious metal'],
        'COFFEE': ['coffee', 'arabica', 'coffee c', 'ice coffee'],
        'COCOA': ['cocoa', 'chocolate', 'cocoa beans', 'ice cocoa'],
        'WHEAT': ['wheat', 'chicago wheat', 'grain', 'soft red winter wheat', 'cbot wheat']
    }

    market_descriptors = {
        'LSE': 'london stock exchange uk united kingdom ftse',
        'TSE': 'tokyo stock exchange japan jpx nikkei',
        'NASDAQ': 'nasdaq wall street new york usa',
        'NYSE': 'new york stock exchange wall street usa',
        'NSE': 'nairobi securities exchange kenya',
        'CBK': 'central bank of kenya fixed income bonds treasury nairobi t-bill',
        'US_TREASURY': 'united states department of treasury washington federal reserve us t-bills notes sovereign debt bonds',
        'UK_DMO': 'united kingdom debt management office london gilt gilts hm treasury sovereign debt',
        'MOF_JAPAN': 'ministry of finance japan tokyo japanese government bond jgb sovereign debt',
        'COMEX': 'commodity exchange new york gold silver copper metals cme group futures',
        'NYMEX': 'new york mercantile exchange wti crude oil natural gas heating oil energy platinum cme group',
        'ICE': 'intercontinental exchange brent crude oil coffee arabica cocoa soft commodities london energy',
        'CBOT': 'chicago board of trade wheat grain agriculture cme group'
    }

    matches = []
    for asset in ASSETS.values():
        sym_aliases = aliases.get(asset['symbol'], [])
        market_desc = market_descriptors.get(asset.get('market', ''), '')
        text_blob = f"{asset['symbol']} {asset['name']} {asset.get('country', '')} {asset.get('market', '')} {market_desc} {asset.get('sector', '')}".lower()
        if query in text_blob or any(query in a for a in sym_aliases):
            matches.append({
                "symbol": asset["symbol"],
                "name": asset["name"],
                "price": asset["price"],
                "currency": asset["currency"],
                "change": asset["change"],
                "change_percent": asset["change_percent"],
                "category": asset["category"],
                "market": asset["market"],
                "country": asset.get("country", ""),
                "top_50_rank": asset.get("top_50_rank"),
                "is_top_50": asset.get("is_top_50", False),
                "underperformance_warning": asset.get("underperformance_warning", False),
                "logo": get_asset_logo(asset["symbol"]),
                "image": get_company_image(asset["symbol"])
            })
    return JsonResponse({"results": matches[:12]})

def api_top50(request):
    """
    Returns JSON payload for the Top 50 Best Companies, at-risk removal watch list,
    and contenders queue.
    """
    top50 = get_top_50_assets()
    at_risk = get_underperforming_assets()
    contenders = get_contender_assets()

    return JsonResponse({
        "success": True,
        "count": len(top50),
        "top_50": top50,
        "at_risk": at_risk,
        "at_risk_count": len(at_risk),
        "contenders": contenders,
        "contenders_count": len(contenders),
        "warning_advisory": "Companies with negative momentum or failing performance thresholds are flagged for delisting and replaced by top contenders."
    })

@csrf_exempt
def api_rebalance_top50(request):
    """
    Executes a dynamic rebalance of the Top 50:
    Demotes an underperforming company and promotes the top contender into the Top 50.
    """
    force_drop = None
    if request.method == 'POST':
        try:
            body = json.loads(request.body.decode('utf-8')) if request.body else {}
            force_drop = body.get('drop_symbol')
        except Exception:
            force_drop = request.POST.get('drop_symbol')

    result = rebalance_top_50(force_drop_symbol=force_drop)
    result["top_50_count"] = len(get_top_50_assets())
    return JsonResponse(result)

def api_quote(request, symbol):
    force_live = request.GET.get('live', '0') == '1'
    asset = get_live_quote(symbol, force_live=force_live)
    if not asset:
        return JsonResponse({"error": "Symbol not found"}, status=404)
    return JsonResponse(asset)

@csrf_exempt
def api_trade_execute(request):
    if request.method != 'POST':
        return JsonResponse({"error": "POST method required"}, status=405)
    
    if not request.user.is_authenticated:
        return JsonResponse({
            "success": False,
            "error": "Authentication required. Please sign in to place or execute live orders.",
            "authenticated": False,
            "login_url": f"/login/?next={request.path}"
        }, status=401)

    try:
        data = json.loads(request.body)
        symbol = data.get('symbol', '').upper()
        action = data.get('action', 'BUY').upper()
        quantity = float(data.get('quantity', 0))
        order_type = data.get('order_type', 'MARKET').upper()
        limit_price = data.get('limit_price') or data.get('price')
        face_value = data.get('face_value')
        bid_yield = data.get('bid_yield')
        channel = data.get('channel', 'CBK_DHOWCSD')
        
        asset = ASSETS.get(symbol)
        if not asset or quantity <= 0 or action not in ('BUY', 'SELL'):
            return JsonResponse({"error": "Invalid asset, action, or quantity"}, status=400)
            
        user = request.user
        portfolio_obj, _ = Portfolio.objects.get_or_create(
            user=user,
            defaults={'name': 'Growth & Dividend Portfolio', 'cash_balance_usd': Decimal('5212.17')}
        )

        if asset.get('category') == 'bonds':
            ok, msg, receipt = execute_bond_purchase(
                symbol=symbol,
                face_value=face_value,
                units=quantity,
                order_type=order_type,
                bid_yield=bid_yield,
                channel=channel
            )
            if not ok:
                return JsonResponse({"error": msg}, status=400)
            
            cost_kes = float(receipt.get("total_settlement", 50000))
            cost_usd = round(cost_kes / 130.0, 2)
            if portfolio_obj.cash_balance_usd < Decimal(str(cost_usd)):
                return JsonResponse({'error': 'Insufficient funds'}, status=400)

            bond_asset, _ = Asset.objects.get_or_create(
                symbol=symbol,
                defaults={
                    'name': asset['name'],
                    'current_price': Decimal(str(asset['price'])),
                    'currency': asset.get('currency', 'KES'),
                    'category': 'bonds',
                    'market': get_or_create_market('CBK', 'Central Bank of Kenya')
                }
            )
            portfolio_obj.cash_balance_usd = max(Decimal('0.00'), portfolio_obj.cash_balance_usd - Decimal(str(cost_usd)))
            portfolio_obj.save()
            if hasattr(user, 'profile'):
                user.profile.cash_balance_usd = portfolio_obj.cash_balance_usd
                user.profile.save()

            order_record = Order.objects.create(
                user=user,
                portfolio=portfolio_obj,
                asset=bond_asset,
                order_type='LIMIT' if order_type == 'AUCTION_COMPETITIVE' else 'MARKET',
                action='BUY',
                quantity=Decimal(str(quantity)),
                price=Decimal(str(asset['price'])),
                status='EXECUTED',
                notes=f"Channel: {channel}"
            )
            Transaction.objects.create(
                portfolio=portfolio_obj,
                asset=bond_asset,
                order=order_record,
                action='BUY',
                quantity=quantity,
                price_at_transaction=Decimal(str(asset['price'])),
                total_amount=Decimal(str(cost_kes)),
                reference=receipt.get("reference") or f"TX-{secrets.token_hex(5).upper()}",
                status='Completed'
            )
            create_user_notification(
                user,
                f"Fixed Income Order Filled: {symbol}",
                msg,
                category='ORDER',
                symbol=symbol,
                link='/portfolio/'
            )

            return JsonResponse({
                "success": True,
                "message": msg,
                "order_reference": order_record.reference,
                "transaction": receipt.get("transaction"),
                "receipt": receipt,
                "cash_balance_usd": float(portfolio_obj.cash_balance_usd)
            })

        unit_price = asset['price']
        currency = asset.get('currency', 'USD')
        fx_rate = EXCHANGE_RATES.get(currency, 1.0)

        # Support resting PENDING limit orders when an explicit non-crossing limit_price is supplied
        if order_type in ('LIMIT', 'STOP') and limit_price is not None:
            lim_val = float(limit_price)
            if lim_val <= 0:
                return JsonResponse({"error": "Limit price must be greater than zero"}, status=400)
            should_rest = (
                (order_type == 'LIMIT' and ((action == 'BUY' and lim_val < unit_price) or (action == 'SELL' and lim_val > unit_price)))
                or (order_type == 'STOP' and ((action == 'BUY' and lim_val > unit_price) or (action == 'SELL' and lim_val < unit_price)))
            )
            if should_rest:
                total_amount = round(lim_val * quantity, 2)
                cost_usd = round(total_amount / fx_rate, 2)
                if action == 'BUY':
                    if portfolio_obj.cash_balance_usd < Decimal(str(cost_usd)):
                        return JsonResponse({'error': 'Insufficient funds'}, status=400)
                    portfolio_obj.cash_balance_usd = max(Decimal('0.00'), portfolio_obj.cash_balance_usd - Decimal(str(cost_usd)))
                    portfolio_obj.save()
                    if hasattr(user, 'profile'):
                        user.profile.cash_balance_usd = portfolio_obj.cash_balance_usd
                        user.profile.save()
                db_asset, _ = Asset.objects.get_or_create(
                    symbol=symbol,
                    defaults={
                        'name': asset['name'],
                        'current_price': Decimal(str(unit_price)),
                        'currency': currency,
                        'category': asset.get('category', 'equities'),
                        'market': get_or_create_market(asset.get('market', 'NASDAQ'))
                    }
                )
                order_record = Order.objects.create(
                    user=user,
                    portfolio=portfolio_obj,
                    asset=db_asset,
                    order_type=order_type,
                    action=action,
                    quantity=Decimal(str(quantity)),
                    price=Decimal(str(lim_val)),
                    status='PENDING',
                    notes=f"Resting {order_type} order at {currency} {lim_val:,.2f}"
                )
                create_user_notification(
                    user,
                    f"Pending {order_type} Order Placed: {symbol}",
                    f"{action} {quantity:g} {symbol} @ {currency} {lim_val:,.2f} queued on order book.",
                    category='ORDER',
                    symbol=symbol,
                    link='/portfolio/'
                )
                return JsonResponse({
                    "success": True,
                    "status": "PENDING",
                    "message": f"Placed {order_type} {action} order for {quantity:g} {symbol} at {currency} {lim_val:,.2f}",
                    "order_reference": order_record.reference,
                    "cash_balance_usd": float(portfolio_obj.cash_balance_usd)
                })

        total_amount = round(unit_price * quantity, 2)
        cost_usd = round(total_amount / fx_rate, 2)

        if action == 'BUY':
            if portfolio_obj.cash_balance_usd < Decimal(str(cost_usd)):
                return JsonResponse({'error': 'Insufficient funds'}, status=400)
            portfolio_obj.cash_balance_usd = max(Decimal('0.00'), portfolio_obj.cash_balance_usd - Decimal(str(cost_usd)))
        elif action == 'SELL':
            user_txs = Transaction.objects.filter(portfolio=portfolio_obj, asset__symbol=symbol)
            shares_bought = sum(Decimal(str(t.quantity)) for t in user_txs if t.action == 'BUY')
            shares_sold = sum(Decimal(str(t.quantity)) for t in user_txs if t.action == 'SELL')
            owned_shares = shares_bought - shares_sold
            if owned_shares < Decimal(str(quantity)):
                return JsonResponse({'error': 'Insufficient holdings to sell'}, status=400)
            portfolio_obj.cash_balance_usd = portfolio_obj.cash_balance_usd + Decimal(str(cost_usd))
        
        portfolio_obj.save()
        if hasattr(user, 'profile'):
            user.profile.cash_balance_usd = portfolio_obj.cash_balance_usd
            user.profile.save()

        db_asset, _ = Asset.objects.get_or_create(
            symbol=symbol,
            defaults={
                'name': asset['name'],
                'current_price': Decimal(str(unit_price)),
                'currency': currency,
                'category': asset.get('category', 'equities'),
                'market': get_or_create_market(asset.get('market', 'NASDAQ'))
            }
        )
        order_record = Order.objects.create(
            user=user,
            portfolio=portfolio_obj,
            asset=db_asset,
            order_type=order_type,
            action=action,
            quantity=Decimal(str(quantity)),
            price=Decimal(str(unit_price)),
            status='EXECUTED'
        )
        new_tx_obj = Transaction.objects.create(
            portfolio=portfolio_obj,
            asset=db_asset,
            order=order_record,
            action=action,
            quantity=quantity,
            price_at_transaction=Decimal(str(unit_price)),
            total_amount=Decimal(str(total_amount)),
            status='Completed'
        )

        msg = f"Successfully executed {action} order for {quantity:g} {symbol} at {asset['currency']} {unit_price:,.2f}"
        create_user_notification(
            user,
            f"Order Executed: {action} {symbol}",
            msg,
            category='ORDER',
            symbol=symbol,
            link='/portfolio/'
        )

        new_tx = {
            "id": new_tx_obj.reference,
            "asset_symbol": symbol,
            "asset_name": asset['name'],
            "logo": asset.get('logo', ''),
            "image": asset.get('image', ''),
            "type": action,
            "shares": f"{quantity:g} {'Shares' if asset['category'] == 'equities' else symbol}",
            "price": f"{asset['currency']} {unit_price:,.2f}",
            "total": f"{asset['currency']} {total_amount:,.2f}",
            "date": "Just now",
            "status": "Completed"
        }
        
        return JsonResponse({
            "success": True,
            "message": msg,
            "order_reference": order_record.reference,
            "transaction": new_tx,
            "cash_balance_usd": float(portfolio_obj.cash_balance_usd)
        })
    except Exception as e:
        logger.exception("Error in api_trade_execute: %s", e)
        return JsonResponse({"error": "An internal error occurred"}, status=500)

@csrf_exempt
def api_cash_transfer(request):
    """
    Handles Cash Deposits and Withdrawals into User Portfolios using CashTransferForm.
    """
    if request.method != 'POST':
        return JsonResponse({"error": "POST method required"}, status=405)
    
    if not request.user.is_authenticated:
        return JsonResponse({
            "success": False,
            "error": "Authentication required. Please sign in to manage account deposits and withdrawals.",
            "authenticated": False,
            "login_url": "/login/?next=/portfolio/"
        }, status=401)

    try:
        if request.content_type == 'application/json':
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
        else:
            data = request.POST.dict()

        user = request.user
        portfolio_obj, _ = Portfolio.objects.get_or_create(
            user=user,
            defaults={'name': 'Growth & Dividend Portfolio', 'cash_balance_usd': Decimal('5212.17')}
        )

        form = CashTransferForm(portfolio=portfolio_obj, data=data)
        if form.is_valid():
            transfer = form.execute()
            if hasattr(user, 'profile'):
                user.profile.cash_balance_usd = portfolio_obj.cash_balance_usd
                user.profile.save()
            msg = f"Successfully executed {transfer.get_transfer_type_display()} of ${transfer.amount} via {transfer.get_method_display()}"
            create_user_notification(
                user,
                f"Cash {transfer.get_transfer_type_display()} Completed",
                msg,
                category='SYSTEM',
                link='/portfolio/'
            )
            return JsonResponse({
                "success": True,
                "message": msg,
                "cash_balance_usd": float(portfolio_obj.cash_balance_usd),
                "transfer": {
                    "id": transfer.id,
                    "reference": transfer.reference,
                    "type": transfer.transfer_type,
                    "method": transfer.get_method_display(),
                    "amount": float(transfer.amount),
                    "status": transfer.status,
                    "new_cash_balance_usd": float(portfolio_obj.cash_balance_usd)
                }
            })
        else:
            errors = []
            for err in form.non_field_errors():
                errors.append(str(err))
            for f, errs in form.errors.items():
                if f != '__all__':
                    errors.extend([f"{f}: {e}" for e in errs])
            return JsonResponse({"error": '; '.join(errors), "errors": form.errors}, status=400)
    except Exception as e:
        logger.exception("Error in api_cash_transfer: %s", e)
        return JsonResponse({"error": "An internal error occurred"}, status=500)

@csrf_exempt
def api_bonds_buy(request):
    if request.method != 'POST':
        return JsonResponse({"error": "POST method required"}, status=405)
    
    if not request.user.is_authenticated:
        return JsonResponse({
            "success": False,
            "error": "Authentication required. Please sign in to purchase sovereign bonds or submit CBK auction bids.",
            "authenticated": False,
            "login_url": "/login/?next=/bonds/"
        }, status=401)

    try:
        data = json.loads(request.body)
        symbol = data.get('symbol', '').upper()
        face_value = data.get('face_value')
        units = data.get('units') or data.get('quantity')
        order_type = data.get('order_type', 'AUCTION_NON_COMPETITIVE')
        bid_yield = data.get('bid_yield')
        channel = data.get('channel', 'CBK_DHOWCSD')
        
        ok, msg, receipt = execute_bond_purchase(
            symbol=symbol,
            face_value=face_value,
            units=units,
            order_type=order_type,
            bid_yield=bid_yield,
            channel=channel
        )
        if not ok:
            return JsonResponse({"error": msg}, status=400)
            
        user = request.user
        portfolio_obj, _ = Portfolio.objects.get_or_create(user=user)
        cost_kes = float(receipt.get("total_settlement", 50000))
        cost_usd = round(cost_kes / 130.0, 2)
        if portfolio_obj.cash_balance_usd < Decimal(str(cost_usd)):
            return JsonResponse({'error': 'Insufficient funds'}, status=400)

        asset_info = ASSETS.get(symbol, {})
        bond_asset, _ = Asset.objects.get_or_create(
            symbol=symbol,
            defaults={
                'name': asset_info.get('name', symbol),
                'current_price': Decimal(str(asset_info.get('price', 100.0))),
                'currency': 'KES',
                'category': 'bonds',
                'market': get_or_create_market('CBK', 'Central Bank of Kenya')
            }
        )
        portfolio_obj.cash_balance_usd = max(Decimal('0.00'), portfolio_obj.cash_balance_usd - Decimal(str(cost_usd)))
        portfolio_obj.save()
        if hasattr(user, 'profile'):
            user.profile.cash_balance_usd = portfolio_obj.cash_balance_usd
            user.profile.save()

        order_record = Order.objects.create(
            user=user,
            portfolio=portfolio_obj,
            asset=bond_asset,
            order_type='LIMIT' if order_type == 'AUCTION_COMPETITIVE' else 'MARKET',
            action='BUY',
            quantity=Decimal(str(units or 1)),
            price=Decimal(str(asset_info.get('price', 100.0))),
            status='EXECUTED',
            notes=f"Channel: {channel}"
        )
        Transaction.objects.create(
            portfolio=portfolio_obj,
            asset=bond_asset,
            order=order_record,
            action='BUY',
            quantity=float(units or 1),
            price_at_transaction=Decimal(str(asset_info.get('price', 100.0))),
            total_amount=Decimal(str(cost_kes)),
            reference=receipt.get("reference") or f"TX-{secrets.token_hex(5).upper()}",
            status='Completed'
        )
        create_user_notification(
            user,
            f"CBK Bond Allotment: {symbol}",
            msg,
            category='ORDER',
            symbol=symbol,
            link='/bonds/'
        )

        return JsonResponse({
            "success": True,
            "message": msg,
            "order_reference": order_record.reference,
            "receipt": receipt,
            "transaction": receipt.get("transaction"),
            "cash_balance_usd": float(portfolio_obj.cash_balance_usd)
        })
    except Exception as e:
        logger.exception("Error in api_bonds_buy: %s", e)
        return JsonResponse({"error": "An internal error occurred"}, status=500)

@csrf_exempt
def api_watchlist_toggle(request):
    if request.method != 'POST':
        return JsonResponse({"error": "POST method required"}, status=405)
    
    if not request.user.is_authenticated:
        return JsonResponse({
            "success": False,
            "error": "Authentication required. Please sign in to manage your watchlist.",
            "authenticated": False,
            "login_url": "/login/?next=/watchlist/"
        }, status=401)
    try:
        data = json.loads(request.body)
        symbol = data.get('symbol', '').upper()
        watchlist_name = data.get('watchlist', 'default')
        
        user = request.user
        is_in = False
        if user.is_authenticated:
            wl_obj, _ = Watchlist.objects.get_or_create(user=user, name="Primary Watchlist")
            db_asset = Asset.objects.filter(symbol=symbol).first()
            if not db_asset and symbol in ASSETS:
                a_info = ASSETS[symbol]
                mkt = get_or_create_market(a_info.get('market', 'NSE'))
                db_asset = Asset.objects.create(
                    symbol=symbol,
                    name=a_info['name'],
                    current_price=Decimal(str(a_info['price'])),
                    market=mkt
                )
            if db_asset:
                if db_asset in wl_obj.assets.all():
                    wl_obj.assets.remove(db_asset)
                    is_in = False
                else:
                    wl_obj.assets.add(db_asset)
                    is_in = True

        current_list = WATCHLISTS.setdefault(watchlist_name, [])
        if symbol in current_list:
            current_list.remove(symbol)
        else:
            current_list.append(symbol)
            
        return JsonResponse({
            "success": True,
            "symbol": symbol,
            "in_watchlist": is_in,
            "watchlist": watchlist_name
        })
    except Exception as e:
        logger.exception("Error in api_watchlist_toggle: %s", e)
        return JsonResponse({"error": "An internal error occurred"}, status=500)


def earnings_calendar(request):
    """
    Corporate Earnings and Regulatory Filings Hub.
    Provides upcoming schedules and reported statutory disclosures (SEC, CMA, FCA, FSA).
    """
    from .services.earnings_service import get_upcoming_earnings, get_reported_filings
    from .data import MARKET_INDICES

    upcoming = get_upcoming_earnings()
    reported = get_reported_filings()

    context = {
        "indices": MARKET_INDICES,
        "upcoming_list": upcoming,
        "reported_list": reported,
        "page_title": "Earnings Reports & SEC Filings",
        "active_tab": "earnings"
    }
    return render(request, 'markets/earnings.html', context)


def earnings_filing_detail(request, filing_id):
    """
    Detailed in-app reader for statutory regulatory earnings report (SEC EDGAR, CMA, etc.).
    """
    from .services.earnings_service import get_filing_by_id
    from .data import MARKET_INDICES

    filing = get_filing_by_id(filing_id)
    if not filing:
        messages.error(request, "The requested regulatory filing could not be found.")
        return redirect('earnings')

    context = {
        "indices": MARKET_INDICES,
        "filing": filing,
        "page_title": f"{filing.get('company_name')} {filing.get('filing_type')} - Regulatory Filing",
        "active_tab": "earnings"
    }
    return render(request, 'markets/earnings_detail.html', context)


def earnings_download_file(request, filing_id, file_type):
    """
    Direct in-app download for regulatory statutory filings (PDF, Excel, CSV).
    Generates verified institutional disclosure documents directly on the server
    without sending or redirecting users to external regulators.
    """
    from .services.earnings_service import get_filing_by_id
    from .services.filing_export_service import (
        generate_filing_pdf,
        generate_filing_excel,
        generate_filing_csv
    )

    filing = get_filing_by_id(filing_id)
    if not filing:
        messages.error(request, "The requested regulatory filing could not be found.")
        return redirect('earnings')

    symbol = str(filing.get('symbol', 'ASSET')).upper()
    filing_type = str(filing.get('filing_type', 'REPORT')).replace(' ', '_').replace('/', '_')
    period = str(filing.get('fiscal_period', 'PERIOD')).replace(' ', '_').replace('/', '_')
    base_name = f"PesaMarkets_{symbol}_{filing_type}_{period}"

    ft = file_type.lower()
    if ft == 'pdf':
        content = generate_filing_pdf(filing)
        content_type = 'application/pdf'
        filename = f"{base_name}.pdf"
    elif ft in ['excel', 'xlsx']:
        content = generate_filing_excel(filing)
        content_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        filename = f"{base_name}.xlsx"
    elif ft == 'csv':
        content = generate_filing_csv(filing)
        content_type = 'text/csv; charset=utf-8'
        filename = f"{base_name}.csv"
    else:
        messages.error(request, f"Unsupported download format: {file_type}")
        return redirect('earnings_filing_detail', filing_id=filing_id)

    response = HttpResponse(content, content_type=content_type)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def api_earnings(request):
    """
    REST API endpoint returning upcoming earnings and statutory filings.
    """
    from .services.earnings_service import get_upcoming_earnings, get_reported_filings

    regulator = request.GET.get('regulator', 'all')
    upcoming = get_upcoming_earnings()
    reported = get_reported_filings(regulator=regulator)

    return JsonResponse({
        "success": True,
        "status": "success",
        "upcoming_count": len(upcoming),
        "reported_count": len(reported),
        "upcoming": upcoming,
        "reported": reported
    })


def events_calendar(request):
    """
    Macroeconomic and corporate earnings events calendar.
    Allows viewing all upcoming economic releases, listed companies earnings reports,
    and setting email reminders delivered to the user's registered email address.
    """
    import json
    from .services.events_service import get_macro_events, get_user_reminded_ids
    from .services.earnings_service import get_upcoming_earnings, get_reported_filings, get_all_earnings_events
    from .data import MARKET_INDICES

    country = request.GET.get('country', 'all')
    impact = request.GET.get('impact', 'all')
    category = request.GET.get('category', 'all')
    session = request.GET.get('session', 'all')

    economic_events = get_macro_events(country=country, impact=impact)
    upcoming_earnings = get_upcoming_earnings()
    reported_filings = get_reported_filings()
    corporate_earnings = get_all_earnings_events(market=country, session=session)

    # Combined unified list
    combined_events = list(economic_events) + list(corporate_earnings)

    user_email = request.user.email if (request.user.is_authenticated and request.user.email) else ''
    reminded_ids = list(get_user_reminded_ids(user_email))

    stats = {
        "total_events": len(combined_events),
        "earnings_count": len(corporate_earnings),
        "macro_count": len(economic_events),
        "bmo_count": len([e for e in corporate_earnings if e.get('session_code') == 'BMO']),
        "amc_count": len([e for e in corporate_earnings if e.get('session_code') == 'AMC']),
    }

    context = {
        "indices": MARKET_INDICES,
        "economic_events": economic_events,
        "upcoming_earnings": upcoming_earnings,
        "corporate_earnings": corporate_earnings,
        "reported_filings": reported_filings,
        "combined_events": combined_events,
        "economic_events_json": json.dumps(economic_events),
        "corporate_earnings_json": json.dumps(corporate_earnings),
        "combined_events_json": json.dumps(combined_events),
        "selected_country": country,
        "selected_impact": impact,
        "selected_category": category,
        "selected_session": session,
        "user_email": user_email,
        "reminded_ids": reminded_ids,
        "stats": stats,
        "page_title": "Economic & Corporate Events Calendar | PesaMarkets",
        "active_tab": "events"
    }
    return render(request, 'markets/events.html', context)


def api_events(request):
    """
    REST API endpoint returning upcoming economic events and earnings schedule.
    """
    from .services.events_service import get_macro_events
    from .services.earnings_service import get_upcoming_earnings, get_all_earnings_events

    country = request.GET.get('country', 'all')
    impact = request.GET.get('impact', 'all')
    session = request.GET.get('session', 'all')

    events = get_macro_events(country=country, impact=impact)
    earnings = get_upcoming_earnings()
    corporate_earnings = get_all_earnings_events(market=country, session=session)
    combined = list(events) + list(corporate_earnings)

    return JsonResponse({
        "success": True,
        "count": len(events),
        "events": events,
        "earnings": earnings,
        "corporate_earnings": corporate_earnings,
        "all_events": combined,
        "earnings_count": len(corporate_earnings),
        "macro_count": len(events),
        "total_count": len(combined)
    })


@csrf_exempt
@require_POST
def api_set_event_reminder(request):
    """
    API endpoint to set or toggle an event reminder.
    Dispatches reminder notification to user's registered email address.
    """
    import json
    from .services.events_service import toggle_event_reminder, get_event_by_id

    try:
        if request.content_type == 'application/json':
            data = json.loads(request.body.decode('utf-8'))
        else:
            data = request.POST.dict()
    except Exception:
        data = request.POST.dict()

    event_id = data.get('event_id') or data.get('id')
    if not event_id:
        return JsonResponse({"success": False, "error": "Event ID is required."}, status=400)

    # Determine email address: prefer registered email if authenticated
    if request.user.is_authenticated and request.user.email:
        email = request.user.email
    else:
        email = data.get('email', '').strip()

    if not email:
        return JsonResponse({
            "success": False,
            "requires_email": True,
            "error": "Please provide an email address or sign in to use your registered account email."
        }, status=400)

    event_data = get_event_by_id(event_id) or data
    result = toggle_event_reminder(
        user=request.user if request.user.is_authenticated else None,
        email=email,
        event_id=event_id,
        event_data=event_data
    )
    return JsonResponse(result)


def api_my_event_reminders(request):
    """
    Return active reminders for authenticated user or provided email.
    """
    from .services.events_service import get_user_reminded_ids
    from .models import EventReminder

    email = ''
    if request.user.is_authenticated and request.user.email:
        email = request.user.email
    elif request.GET.get('email'):
        email = request.GET.get('email').strip().lower()

    if not email:
        return JsonResponse({"success": True, "reminded_ids": [], "reminders": []})

    reminders = list(EventReminder.objects.filter(email=email, is_active=True).values(
        'event_id', 'event_title', 'event_date', 'event_time', 'country', 'impact', 'email_sent', 'created_at'
    ))
    return JsonResponse({
        "success": True,
        "email": email,
        "count": len(reminders),
        "reminded_ids": list(get_user_reminded_ids(email)),
        "reminders": reminders
    })


def custom_404(request, exception=None):
    try:
        return render(request, '404.html', status=404)
    except TemplateDoesNotExist:
        return HttpResponseNotFound('<h1>404 Not Found</h1>')


def custom_500(request):
    try:
        return render(request, '500.html', status=500)
    except TemplateDoesNotExist:
        return HttpResponseServerError('<h1>500 Server Error</h1>')


# ========================================================
# ADMIN DASHBOARD & USER MANAGEMENT (ADMIN ONLY)
# ========================================================

def is_admin_user(user):
    """Check if the user is an authenticated administrator."""
    if not user or not user.is_authenticated:
        return False
    return bool(user.is_superuser or user.is_staff)


def admin_dashboard_view(request):
    """
    Real-time Admin Dashboard for viewing and managing all user accounts and support tickets.
    Accessible exclusively to administrators.
    """
    if not is_admin_user(request.user):
        messages.error(request, "Access restricted. Administrator privileges required to access the Admin Dashboard.")
        return redirect('home')

    users_qs = User.objects.all().select_related('profile').order_by('-date_joined')
    
    total_users = users_qs.count()
    active_users = users_qs.filter(is_active=True).count()
    inactive_users = users_qs.filter(is_active=False).count()
    flagged_users = UserProfile.objects.filter(is_flagged=True).count()
    verified_users = UserProfile.objects.filter(email_verified=True).count()
    pro_users = UserProfile.objects.filter(tier__icontains='Pro').count()
    open_tickets_count = SupportTicket.objects.exclude(status='RESOLVED').count()

    initial_users_data = []
    for u in users_qs[:100]:
        prof = getattr(u, 'profile', None)
        initial_users_data.append({
            "id": u.id,
            "username": u.username,
            "full_name": f"{u.first_name} {u.last_name}".strip() or u.username,
            "email": u.email,
            "phone": prof.phone_number if prof else '',
            "is_active": u.is_active,
            "is_flagged": prof.is_flagged if prof else False,
            "flag_reason": prof.flag_reason if prof else '',
            "email_verified": prof.email_verified if prof else False,
            "phone_verified": prof.phone_verified if prof else False,
            "kyc_verified": prof.kyc_verified if prof else False,
            "kyc_document_type": prof.kyc_document_type if prof else '',
            "tier": prof.tier if prof else 'Free Tier',
            "is_admin": bool(u.is_superuser or u.is_staff),
            "date_joined": u.date_joined.strftime("%b %d, %Y %H:%M") if u.date_joined else 'N/A',
            "last_login": u.last_login.strftime("%b %d, %Y %H:%M") if u.last_login else 'Never',
            "avatar_url": prof.avatar_url if prof else 'https://images.unsplash.com/photo-1534528741775-53994a69daeb?auto=format&fit=crop&w=120&q=80',
        })

    context = {
        "page_title": "Admin Dashboard | PesaMarkets",
        "active_tab": "admin_dashboard",
        "total_users": total_users,
        "active_users": active_users,
        "inactive_users": inactive_users,
        "flagged_users": flagged_users,
        "verified_users": verified_users,
        "pro_users": pro_users,
        "open_tickets_count": open_tickets_count,
        "users": users_qs[:100],
        "initial_users_json": json.dumps(initial_users_data),
        "indices": MARKET_INDICES,
        "rates": EXCHANGE_RATES,
    }
    return render(request, 'markets/admin_dashboard.html', context)


def api_admin_users(request):
    """
    Real-time REST API returning user accounts, activity states, and live metrics.
    Exclusively accessible to administrators.
    """
    if not is_admin_user(request.user):
        return JsonResponse({"success": False, "error": "Access denied. Administrator privileges required."}, status=403)

    q = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'all').lower()

    users_qs = User.objects.all().select_related('profile').order_by('-date_joined')

    if q:
        users_qs = users_qs.filter(
            Q(username__icontains=q) |
            Q(email__icontains=q) |
            Q(first_name__icontains=q) |
            Q(last_name__icontains=q) |
            Q(profile__phone_number__icontains=q)
        )

    if status_filter == 'active':
        users_qs = users_qs.filter(is_active=True)
    elif status_filter in ['inactive', 'suspended']:
        users_qs = users_qs.filter(is_active=False)
    elif status_filter == 'flagged':
        users_qs = users_qs.filter(profile__is_flagged=True)
    elif status_filter == 'verified':
        users_qs = users_qs.filter(profile__email_verified=True)

    users_data = []
    for u in users_qs:
        prof = getattr(u, 'profile', None)
        users_data.append({
            "id": u.id,
            "username": u.username,
            "full_name": f"{u.first_name} {u.last_name}".strip() or u.username,
            "email": u.email,
            "phone": prof.phone_number if prof else '',
            "is_active": u.is_active,
            "is_flagged": prof.is_flagged if prof else False,
            "flag_reason": prof.flag_reason if prof else '',
            "email_verified": prof.email_verified if prof else False,
            "phone_verified": prof.phone_verified if prof else False,
            "kyc_verified": prof.kyc_verified if prof else False,
            "kyc_document_type": prof.kyc_document_type if prof else '',
            "tier": prof.tier if prof else 'Free Tier',
            "is_admin": bool(u.is_superuser or u.is_staff),
            "cash_balance": float(prof.cash_balance_usd) if prof else 0.0,
            "date_joined": u.date_joined.strftime("%b %d, %Y %H:%M") if u.date_joined else 'N/A',
            "last_login": u.last_login.strftime("%b %d, %Y %H:%M") if u.last_login else 'Never',
            "avatar_url": prof.avatar_url if prof else 'https://images.unsplash.com/photo-1534528741775-53994a69daeb?auto=format&fit=crop&w=120&q=80',
        })

    all_users = User.objects.all()
    stats = {
        "total": all_users.count(),
        "active": all_users.filter(is_active=True).count(),
        "inactive": all_users.filter(is_active=False).count(),
        "flagged": UserProfile.objects.filter(is_flagged=True).count(),
        "verified": UserProfile.objects.filter(email_verified=True).count(),
        "pro": UserProfile.objects.filter(tier__icontains='Pro').count(),
        "open_tickets": SupportTicket.objects.exclude(status='RESOLVED').count(),
    }

    return JsonResponse({
        "success": True,
        "stats": stats,
        "users": users_data,
        "count": len(users_data)
    })


@csrf_exempt
@require_POST
def api_admin_user_action(request, user_id):
    """
    Real-time REST API to suspend, activate, flag, unflag, verify_kyc, delete, or toggle tier for a user.
    Exclusively accessible to administrators.
    """
    if not is_admin_user(request.user):
        return JsonResponse({"success": False, "error": "Access denied. Administrator privileges required."}, status=403)

    try:
        if request.content_type == 'application/json':
            data = json.loads(request.body.decode('utf-8'))
        else:
            data = request.POST.dict()
    except Exception:
        data = request.POST.dict()

    action = data.get('action', '').strip().lower()
    target_user = get_object_or_404(User, id=user_id)
    profile, _ = UserProfile.objects.get_or_create(user=target_user)

    if action == 'suspend':
        if target_user.id == request.user.id:
            return JsonResponse({"success": False, "error": "You cannot suspend your own administrative account."}, status=400)
        target_user.is_active = False
        target_user.save(update_fields=['is_active'])
        return JsonResponse({
            "success": True,
            "message": f"Account @{target_user.username} has been suspended.",
            "user_id": target_user.id,
            "is_active": False
        })

    elif action == 'activate':
        target_user.is_active = True
        target_user.save(update_fields=['is_active'])
        return JsonResponse({
            "success": True,
            "message": f"Account @{target_user.username} has been reactivated.",
            "user_id": target_user.id,
            "is_active": True
        })

    elif action == 'flag':
        reason = data.get('reason', '').strip() or 'Flagged for administrative risk review'
        profile.is_flagged = True
        profile.flag_reason = reason
        profile.save(update_fields=['is_flagged', 'flag_reason'])
        return JsonResponse({
            "success": True,
            "message": f"Account @{target_user.username} flagged for review ({reason}).",
            "user_id": target_user.id,
            "is_flagged": True,
            "flag_reason": reason
        })

    elif action == 'unflag':
        profile.is_flagged = False
        profile.flag_reason = ''
        profile.save(update_fields=['is_flagged', 'flag_reason'])
        return JsonResponse({
            "success": True,
            "message": f"Flag removed from account @{target_user.username}.",
            "user_id": target_user.id,
            "is_flagged": False,
            "flag_reason": ''
        })

    elif action == 'verify_kyc':
        profile.kyc_verified = True
        profile.save(update_fields=['kyc_verified', 'updated_at'])
        create_user_notification(
            target_user,
            "KYC Identity Verified",
            "Your investor KYC profile has been approved for full market access.",
            category='SECURITY',
            link='/profile/'
        )
        return JsonResponse({
            "success": True,
            "message": f"KYC verified for @{target_user.username}.",
            "user_id": target_user.id,
            "kyc_verified": True
        })

    elif action == 'delete':
        if target_user.id == request.user.id:
            return JsonResponse({"success": False, "error": "You cannot delete your own account."}, status=400)
        if target_user.is_superuser and not request.user.is_superuser:
            return JsonResponse({"success": False, "error": "Cannot delete superuser administrator account."}, status=400)

        del_username = target_user.username
        target_user.delete()
        return JsonResponse({
            "success": True,
            "message": f"Account @{del_username} was permanently deleted.",
            "user_id": user_id,
            "deleted": True
        })

    elif action == 'toggle_tier':
        if 'Pro' in profile.tier:
            profile.tier = 'Free Tier'
        else:
            profile.tier = 'Terminal Pro Tier'
        profile.save(update_fields=['tier'])
        return JsonResponse({
            "success": True,
            "message": f"Tier for @{target_user.username} updated to {profile.tier}.",
            "user_id": target_user.id,
            "tier": profile.tier
        })

    return JsonResponse({"success": False, "error": f"Unknown action: {action}"}, status=400)


@require_GET
def api_admin_tickets(request):
    """Returns support tickets for administrative triage."""
    if not is_admin_user(request.user):
        return JsonResponse({"success": False, "error": "Access denied. Administrator privileges required."}, status=403)
    status_filter = request.GET.get('status', 'all').upper()
    qs = SupportTicket.objects.all()
    if status_filter in ('OPEN', 'IN_PROGRESS', 'RESOLVED'):
        qs = qs.filter(status=status_filter)
    tickets = [
        {
            "id": t.id,
            "reference": t.reference,
            "name": t.name,
            "email": t.email,
            "category": t.category,
            "priority": t.priority,
            "subject": t.subject,
            "message": t.message,
            "status": t.status,
            "admin_notes": t.admin_notes,
            "created_at": t.created_at.strftime("%b %d, %Y %H:%M"),
        }
        for t in qs[:100]
    ]
    return JsonResponse({"success": True, "count": len(tickets), "tickets": tickets})


@csrf_exempt
@require_POST
def api_admin_ticket_action(request, ticket_id):
    """Updates support ticket status/notes by an administrator."""
    if not is_admin_user(request.user):
        return JsonResponse({"success": False, "error": "Access denied. Administrator privileges required."}, status=403)
    ticket = get_object_or_404(SupportTicket, id=ticket_id)
    try:
        data = json.loads(request.body.decode('utf-8')) if request.content_type == 'application/json' and request.body else request.POST.dict()
    except Exception:
        data = request.POST.dict()
    new_status = data.get('status', '').upper().strip()
    if new_status in ('OPEN', 'IN_PROGRESS', 'RESOLVED'):
        ticket.status = new_status
    if 'admin_notes' in data:
        ticket.admin_notes = str(data['admin_notes']).strip()
    ticket.save()
    if ticket.user:
        create_user_notification(
            ticket.user,
            f"Support Ticket {ticket.reference} Updated",
            f"Status changed to {ticket.get_status_display()}: {ticket.subject}",
            category='SYSTEM',
            link='/support/'
        )
    return JsonResponse({
        "success": True,
        "message": f"Ticket {ticket.reference} updated to {ticket.status}.",
        "ticket": {"id": ticket.id, "reference": ticket.reference, "status": ticket.status}
    })


# ========================================================
# COMPLETE PUBLIC & AUTHENTICATED REST APIS
# ========================================================

@require_GET
def api_health(request):
    """System health, database connectivity, and service telemetry endpoint."""
    from django.db import connection
    db_ok = True
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        db_ok = False

    return JsonResponse({
        "success": True,
        "status": "healthy" if db_ok else "degraded",
        "timestamp": timezone.now().isoformat(),
        "database": "connected" if db_ok else "error",
        "markets_count": Market.objects.count(),
        "assets_count": len(ASSETS),
        "bonds_count": len(BONDS_CATALOG),
        "integrations": {
            "smtp_configured": bool(getattr(settings, 'EMAIL_HOST_USER', '').strip() and getattr(settings, 'EMAIL_HOST_PASSWORD', '').strip()),
            "google_oauth_configured": bool(getattr(settings, 'GOOGLE_CLIENT_ID', '').strip()),
            "apple_oauth_configured": bool(getattr(settings, 'APPLE_CLIENT_ID', '').strip()),
        }
    })


@require_GET
def api_markets(request):
    """Returns supported exchanges, benchmark indices, and filterable asset listings."""
    category = request.GET.get('category', 'all').lower().strip()
    market = request.GET.get('market', '').upper().strip()
    country = request.GET.get('country', '').lower().strip()
    q = request.GET.get('q', '').lower().strip()
    limit = min(200, max(1, int(request.GET.get('limit', 100))))

    assets = list(ASSETS.values())
    if category == 'top50':
        assets = get_top_50_assets()
    elif category in ('equities', 'bonds', 'commodities'):
        assets = [a for a in assets if a.get('category') == category]
    elif category == 'tbills':
        assets = [a for a in assets if a.get('subcategory') == 'tbill']

    if market:
        assets = [a for a in assets if a.get('market', '').upper() == market]
    if country:
        assets = [a for a in assets if a.get('country', '').lower() == country]
    if q:
        assets = [
            a for a in assets
            if q in a.get('symbol', '').lower() or q in a.get('name', '').lower() or q in a.get('sector', '').lower()
        ]

    return JsonResponse({
        "success": True,
        "count": len(assets[:limit]),
        "total_available": len(assets),
        "supported_markets": SUPPORTED_MARKETS,
        "indices": MARKET_INDICES,
        "assets": assets[:limit],
    })


@require_GET
def api_fx_rates(request):
    """Returns live/cached USD-based foreign exchange rates."""
    force_refresh = request.GET.get('refresh', '0') == '1'
    rates, source = get_live_fx_rates(force_refresh=force_refresh)
    return JsonResponse({
        "success": True,
        "base": "USD",
        "source": source,
        "rates": rates,
        "timestamp": timezone.now().isoformat(),
    })


@require_GET
def api_bonds_catalog(request):
    """Returns sovereign bonds, T-Bills catalog, yield curves, and CBK auction calendar."""
    bonds_data = get_bonds_data()
    return JsonResponse({
        "success": True,
        "count": len(bonds_data["all_bonds"]),
        "tbills": bonds_data["tbills"],
        "govt_bonds": bonds_data["govt_bonds"],
        "yield_ladder": bonds_data["yield_ladder"],
        "auction_calendar": bonds_data["auction_calendar"],
        "recent_auctions": bonds_data["recent_auctions"],
        "yield_curves": SOVEREIGN_YIELD_CURVES,
    })


@require_GET
def api_dock(request):
    """Returns live Market Dock telemetry JSON."""
    from .services.dock_service import get_dock_data
    data = get_dock_data()
    return JsonResponse({"success": True, "dock": data})


@require_GET
def api_portfolio(request):
    """Returns authenticated user's complete equity + fixed-income portfolio summary."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
    portfolio_data = get_user_portfolio_data(request.user)
    bond_portfolio = get_user_bond_portfolio(request.user)
    return JsonResponse({
        "success": True,
        "portfolio": portfolio_data,
        "bond_portfolio": bond_portfolio,
    })


@require_GET
def api_portfolio_transactions(request):
    """Returns authenticated user's trade transactions and cash transfer ledger."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
    portfolio_data = get_user_portfolio_data(request.user)
    portfolio_obj = Portfolio.objects.filter(user=request.user).first()
    transfers = []
    if portfolio_obj:
        for ct in CashTransfer.objects.filter(portfolio=portfolio_obj).order_by('-created_at')[:50]:
            transfers.append({
                "reference": ct.reference,
                "transfer_type": ct.transfer_type,
                "amount": float(ct.amount),
                "currency": ct.currency,
                "method": ct.method,
                "account_or_phone": ct.account_or_phone,
                "status": ct.status,
                "created_at": ct.created_at.isoformat(),
            })
    return JsonResponse({
        "success": True,
        "transactions": portfolio_data.get("transactions", []),
        "cash_transfers": transfers,
    })


@csrf_exempt
def api_orders(request):
    """GET: List user's orders. POST: Submit a new MARKET/LIMIT/STOP order."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)

    if request.method == 'GET':
        status_filter = request.GET.get('status', '').upper().strip()
        qs = Order.objects.filter(user=request.user).select_related('asset').order_by('-created_at')
        if status_filter in ('PENDING', 'EXECUTED', 'CANCELLED', 'REJECTED'):
            qs = qs.filter(status=status_filter)
        orders_list = [
            {
                "id": o.id,
                "reference": o.reference,
                "symbol": o.asset.symbol,
                "asset_name": o.asset.name,
                "order_type": o.order_type,
                "action": o.action,
                "quantity": float(o.quantity),
                "price": float(o.price) if o.price is not None else None,
                "currency": o.asset.currency,
                "status": o.status,
                "notes": o.notes,
                "created_at": o.created_at.isoformat(),
                "executed_at": o.executed_at.isoformat() if o.executed_at else None,
            }
            for o in qs[:50]
        ]
        return JsonResponse({"success": True, "count": len(orders_list), "orders": orders_list})

    if request.method == 'POST':
        return api_trade_execute(request)

    return JsonResponse({"error": "Method not allowed"}, status=405)


@csrf_exempt
@require_POST
def api_order_cancel(request, reference):
    """Cancels a PENDING order belonging to the authenticated user and refunds reserved cash."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)

    order = get_object_or_404(Order, reference=reference, user=request.user)
    if order.status != 'PENDING':
        return JsonResponse({"success": False, "error": f"Cannot cancel order with status {order.status}."}, status=400)

    if order.action == 'BUY' and order.price:
        currency = order.asset.currency or 'USD'
        fx_rate = EXCHANGE_RATES.get(currency, 1.0)
        refund_usd = round((float(order.price) * float(order.quantity)) / fx_rate, 2)
        order.portfolio.deposit(refund_usd)

    order.status = 'CANCELLED'
    order.save(update_fields=['status'])
    create_user_notification(
        request.user,
        f"Order Cancelled: {order.asset.symbol}",
        f"Order {order.reference} ({order.action} {order.quantity:g} {order.asset.symbol}) has been cancelled.",
        category='ORDER',
        symbol=order.asset.symbol,
        link='/portfolio/'
    )
    return JsonResponse({
        "success": True,
        "message": f"Order {order.reference} cancelled successfully.",
        "reference": order.reference,
        "status": order.status,
        "cash_balance_usd": float(order.portfolio.cash_balance_usd),
    })


@require_GET
def api_watchlist(request):
    """Returns authenticated user's saved watchlist items with current quotes."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
    wl = Watchlist.objects.filter(user=request.user).first()
    symbols = list(wl.assets.values_list('symbol', flat=True)) if wl else []
    items = [ASSETS[s] for s in symbols if s in ASSETS]
    return JsonResponse({
        "success": True,
        "count": len(items),
        "symbols": symbols,
        "items": items,
    })


@csrf_exempt
def api_profile(request):
    """GET: Return authenticated user's profile & KYC status. POST/PATCH: Update profile or submit KYC."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)

    user = request.user
    profile_obj, _ = UserProfile.objects.get_or_create(user=user)

    if request.method == 'GET':
        return JsonResponse({
            "success": True,
            "profile": {
                "username": user.username,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "email": user.email,
                "phone_number": profile_obj.phone_number,
                "bio": profile_obj.bio,
                "preferred_currency": profile_obj.preferred_currency,
                "tier": profile_obj.tier,
                "is_paid": profile_obj.is_paid,
                "kyc_verified": profile_obj.kyc_verified,
                "kyc_document_type": profile_obj.kyc_document_type,
                "kyc_submitted_at": profile_obj.kyc_submitted_at.isoformat() if profile_obj.kyc_submitted_at else None,
                "email_verified": profile_obj.email_verified,
                "phone_verified": profile_obj.phone_verified,
                "otp_enabled": profile_obj.otp_enabled,
                "cash_balance_usd": float(profile_obj.cash_balance_usd),
            }
        })

    if request.method in ('POST', 'PATCH', 'PUT'):
        try:
            data = json.loads(request.body.decode('utf-8')) if request.body else {}
        except Exception:
            data = request.POST.dict()

        if 'first_name' in data:
            user.first_name = str(data['first_name']).strip()[:30]
        if 'last_name' in data:
            user.last_name = str(data['last_name']).strip()[:30]
        user.save()

        if 'phone_number' in data:
            profile_obj.phone_number = str(data['phone_number']).strip()[:30]
        if 'bio' in data:
            profile_obj.bio = str(data['bio']).strip()
        if 'preferred_currency' in data and str(data['preferred_currency']).upper() in ('USD', 'KES', 'EUR', 'GBP', 'JPY'):
            profile_obj.preferred_currency = str(data['preferred_currency']).upper()
        if data.get('kyc_document_type') and data.get('kyc_document_number'):
            profile_obj.kyc_document_type = str(data['kyc_document_type']).strip()[:50]
            profile_obj.kyc_document_number = str(data['kyc_document_number']).strip()[:80]
            profile_obj.kyc_submitted_at = timezone.now()
        profile_obj.save()
        return JsonResponse({"success": True, "message": "Profile updated successfully."})

    return JsonResponse({"error": "Method not allowed"}, status=405)


@csrf_exempt
def api_preferences(request):
    """GET/POST: Persists currency and notification preferences on UserProfile."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)

    profile_obj, _ = UserProfile.objects.get_or_create(user=request.user)

    if request.method == 'GET':
        return JsonResponse({
            "success": True,
            "preferences": {
                "preferred_currency": profile_obj.preferred_currency,
                "otp_enabled": profile_obj.otp_enabled,
                "notify_price_alerts": profile_obj.notify_price_alerts,
                "notify_order_receipts": profile_obj.notify_order_receipts,
                "notify_market_news": profile_obj.notify_market_news,
            }
        })

    if request.method == 'POST':
        try:
            data = json.loads(request.body.decode('utf-8')) if request.content_type == 'application/json' and request.body else request.POST.dict()
        except Exception:
            data = request.POST.dict()

        if 'preferred_currency' in data:
            curr = str(data['preferred_currency']).upper().strip()
            if curr in ('USD', 'KES', 'EUR', 'GBP', 'JPY'):
                profile_obj.preferred_currency = curr
        for field in ('notify_price_alerts', 'notify_order_receipts', 'notify_market_news'):
            if field in data:
                val = data[field]
                setattr(profile_obj, field, val if isinstance(val, bool) else str(val).lower() in ('true', '1', 'on', 'yes'))
        profile_obj.save()
        return JsonResponse({
            "success": True,
            "message": "Preferences updated successfully.",
            "preferences": {
                "preferred_currency": profile_obj.preferred_currency,
                "otp_enabled": profile_obj.otp_enabled,
                "notify_price_alerts": profile_obj.notify_price_alerts,
                "notify_order_receipts": profile_obj.notify_order_receipts,
                "notify_market_news": profile_obj.notify_market_news,
            }
        })

    return JsonResponse({"error": "Method not allowed"}, status=405)


@require_GET
def api_notifications(request):
    """Returns real-time user notifications feed and unread count."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": True, "unread_count": 0, "notifications": []})

    notifs = Notification.objects.filter(user=request.user).order_by('-created_at')[:20]
    unread_count = Notification.objects.filter(user=request.user, is_read=False).count()
    items = [
        {
            "id": n.id,
            "title": n.title,
            "message": n.message,
            "category": n.category,
            "symbol": n.symbol,
            "link": n.link or '/portfolio/',
            "is_read": n.is_read,
            "created_at": n.created_at.strftime("%b %d, %H:%M"),
        }
        for n in notifs
    ]
    return JsonResponse({"success": True, "unread_count": unread_count, "notifications": items})


@csrf_exempt
@require_POST
def api_notifications_read(request):
    """Marks one or all notifications as read for the authenticated user."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except Exception:
        data = {}
    notif_id = data.get('notification_id')
    if notif_id:
        Notification.objects.filter(user=request.user, id=notif_id).update(is_read=True)
    else:
        Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    return JsonResponse({"success": True, "unread_count": 0})


@csrf_exempt
def api_support_tickets(request):
    """GET: List authenticated user's support tickets. POST: Submit a new support ticket."""
    if request.method == 'GET':
        if not request.user.is_authenticated:
            return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
        tickets = [
            {
                "reference": t.reference,
                "category": t.category,
                "priority": t.priority,
                "subject": t.subject,
                "message": t.message,
                "status": t.status,
                "created_at": t.created_at.strftime("%b %d, %Y %H:%M"),
            }
            for t in SupportTicket.objects.filter(user=request.user)[:30]
        ]
        return JsonResponse({"success": True, "count": len(tickets), "tickets": tickets})

    if request.method == 'POST':
        try:
            data = json.loads(request.body.decode('utf-8')) if request.content_type == 'application/json' and request.body else request.POST.dict()
        except Exception:
            data = request.POST.dict()

        name = str(data.get('name', '')).strip() or (request.user.get_full_name() or request.user.username if request.user.is_authenticated else '')
        email = str(data.get('email', '')).strip().lower() or (request.user.email if request.user.is_authenticated else '')
        subject = str(data.get('subject', '')).strip()
        message_txt = str(data.get('message', '')).strip()
        category = str(data.get('category', 'GENERAL')).upper().strip()
        priority = str(data.get('priority', 'NORMAL')).upper().strip()

        if not name or not email or '@' not in email or not subject or not message_txt:
            return JsonResponse({
                "success": False,
                "error": "Name, valid email address, subject, and message are required."
            }, status=400)

        if category not in ('TRADING', 'DEPOSIT', 'ACCOUNT', 'API', 'GENERAL'):
            category = 'GENERAL'
        if priority not in ('LOW', 'NORMAL', 'HIGH', 'URGENT'):
            priority = 'NORMAL'

        ticket = SupportTicket.objects.create(
            user=request.user if request.user.is_authenticated else None,
            name=name[:120],
            email=email,
            category=category,
            priority=priority,
            subject=subject[:200],
            message=message_txt,
        )
        if request.user.is_authenticated:
            create_user_notification(
                request.user,
                f"Support Ticket Opened: {ticket.reference}",
                f"We received your inquiry '{ticket.subject}'.",
                category='SYSTEM',
                link='/support/'
            )

        return JsonResponse({
            "success": True,
            "message": f"Support ticket {ticket.reference} created. Our desk will respond to {ticket.email}.",
            "ticket": {
                "reference": ticket.reference,
                "subject": ticket.subject,
                "status": ticket.status,
                "category": ticket.category,
                "priority": ticket.priority,
                "created_at": ticket.created_at.strftime("%b %d, %Y %H:%M"),
            }
        }, status=201)

    return JsonResponse({"error": "Method not allowed"}, status=405)


@csrf_exempt
@require_POST
def api_news_bookmark(request):
    """Toggles a news article bookmark for the authenticated user."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Please sign in to save articles to your reading list."}, status=401)
    try:
        data = json.loads(request.body.decode('utf-8')) if request.body else {}
    except Exception:
        data = {}
    story_id = data.get('story_id')
    if story_id is None:
        return JsonResponse({"success": False, "error": "story_id is required."}, status=400)

    story = get_agency_story_by_id(int(story_id)) or {}
    existing = NewsBookmark.objects.filter(user=request.user, story_id=int(story_id)).first()
    if existing:
        existing.delete()
        return JsonResponse({"success": True, "bookmarked": False, "message": "Removed from your reading list."})

    NewsBookmark.objects.create(
        user=request.user,
        story_id=int(story_id),
        title=str(story.get('title', data.get('title', '')))[:255],
        source=str(story.get('source', data.get('source', '')))[:120],
        url=str(story.get('url', ''))[:500],
    )
    return JsonResponse({"success": True, "bookmarked": True, "message": "Story saved to your reading list."})


@require_GET
def api_news_bookmarks(request):
    """Returns authenticated user's saved news reading list."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
    bookmarks = list(NewsBookmark.objects.filter(user=request.user).values(
        'story_id', 'title', 'source', 'url', 'created_at'
    ))
    return JsonResponse({"success": True, "count": len(bookmarks), "bookmarks": bookmarks})


# ========================================================
# LEGAL PAGES & DEVELOPER API DOCUMENTATION
# ========================================================

def terms_view(request):
    return render(request, 'markets/terms.html', {
        "indices": MARKET_INDICES,
        "page_title": "Terms & Conditions",
    })


def privacy_view(request):
    return render(request, 'markets/privacy.html', {
        "indices": MARKET_INDICES,
        "page_title": "Privacy & Cookie Policy",
    })


def api_docs_view(request):
    return render(request, 'markets/api_docs.html', {
        "indices": MARKET_INDICES,
        "page_title": "REST API Documentation & Explorer",
    })


@require_GET
def api_schema(request):
    """Returns OpenAPI 3.0 JSON schema describing all PesaMarkets REST API endpoints."""
    base_url = request.build_absolute_uri('/').rstrip('/')
    schema = {
        "openapi": "3.0.3",
        "info": {
            "title": "PesaMarkets Financial & Trading REST API",
            "version": "2.0.0",
            "description": "Institutional multi-market equities, sovereign bonds, T-bills, commodities, portfolio, order execution, syndicated news, and regulatory filings API."
        },
        "servers": [{"url": base_url}],
        "paths": {
            "/api/health/": {"get": {"summary": "System health & telemetry check", "tags": ["System"]}},
            "/api/schema/": {"get": {"summary": "OpenAPI 3.0 JSON specification", "tags": ["System"]}},
            "/api/markets/": {"get": {"summary": "List exchanges, indices, and filterable assets", "tags": ["Markets"]}},
            "/api/markets/top50/": {"get": {"summary": "Top 50 Best Companies index & contenders", "tags": ["Markets"]}},
            "/api/markets/rebalance/": {"post": {"summary": "Execute Top 50 dynamic rebalance", "tags": ["Markets"]}},
            "/api/search/": {"get": {"summary": "Search stocks, bonds, commodities & aliases", "tags": ["Markets"]}},
            "/api/quote/{symbol}/": {"get": {"summary": "Live or catalog asset quote", "tags": ["Markets"]}},
            "/api/terminal/{symbol}/": {"get": {"summary": "Level 2 order book, FA, technicals & yield curves", "tags": ["Markets"]}},
            "/api/fx-rates/": {"get": {"summary": "Live USD-based FX conversion rates", "tags": ["Markets"]}},
            "/api/bonds/": {"get": {"summary": "Sovereign bonds, T-Bills catalog & CBK auctions", "tags": ["Fixed Income"]}},
            "/api/bonds/buy/": {"post": {"summary": "Submit CBK auction bid or OTC bond order", "tags": ["Fixed Income"]}},
            "/api/trade/execute/": {"post": {"summary": "Execute MARKET, LIMIT, or STOP order", "tags": ["Trading"]}},
            "/api/orders/": {
                "get": {"summary": "List authenticated user's orders", "tags": ["Trading"]},
                "post": {"summary": "Submit a new trade order", "tags": ["Trading"]},
            },
            "/api/orders/{reference}/cancel/": {"post": {"summary": "Cancel a PENDING order", "tags": ["Trading"]}},
            "/api/portfolio/": {"get": {"summary": "Authenticated user equity & bond portfolio", "tags": ["Portfolio"]}},
            "/api/portfolio/transactions/": {"get": {"summary": "Trade transactions & cash transfer history", "tags": ["Portfolio"]}},
            "/api/portfolio/transfer/": {"post": {"summary": "Deposit or withdraw funds (M-PESA / Bank / Card)", "tags": ["Portfolio"]}},
            "/api/watchlist/": {"get": {"summary": "Retrieve saved watchlist symbols & quotes", "tags": ["Watchlist"]}},
            "/api/watchlist/toggle/": {"post": {"summary": "Add or remove asset from watchlist", "tags": ["Watchlist"]}},
            "/api/news/": {"get": {"summary": "Syndicated financial news feed", "tags": ["Intelligence"]}},
            "/api/news/bookmark/": {"post": {"summary": "Bookmark or unbookmark a news story", "tags": ["Intelligence"]}},
            "/api/news/bookmarks/": {"get": {"summary": "List saved news reading list", "tags": ["Intelligence"]}},
            "/api/earnings/": {"get": {"summary": "Corporate earnings & statutory filings", "tags": ["Intelligence"]}},
            "/api/events/": {"get": {"summary": "Macroeconomic & corporate earnings calendar", "tags": ["Intelligence"]}},
            "/api/events/remind/": {"post": {"summary": "Set or toggle email reminder for an event", "tags": ["Intelligence"]}},
            "/api/events/my-reminders/": {"get": {"summary": "List active event reminders", "tags": ["Intelligence"]}},
            "/api/dock/": {"get": {"summary": "Market dock rail telemetry", "tags": ["Markets"]}},
            "/api/profile/": {
                "get": {"summary": "Get trader profile & KYC status", "tags": ["Account"]},
                "post": {"summary": "Update profile details or submit KYC", "tags": ["Account"]},
            },
            "/api/preferences/": {
                "get": {"summary": "Get currency & notification preferences", "tags": ["Account"]},
                "post": {"summary": "Save currency & notification preferences", "tags": ["Account"]},
            },
            "/api/notifications/": {"get": {"summary": "List user notifications", "tags": ["Account"]}},
            "/api/notifications/read/": {"post": {"summary": "Mark notifications as read", "tags": ["Account"]}},
            "/api/subscription/upgrade/": {"post": {"summary": "Upgrade or downgrade Terminal Pro tier", "tags": ["Account"]}},
            "/api/support/tickets/": {
                "get": {"summary": "List user's support tickets", "tags": ["Support"]},
                "post": {"summary": "Create a new support ticket", "tags": ["Support"]},
            },
            "/api/admin/users/": {"get": {"summary": "Admin user metrics & directory", "tags": ["Admin"]}},
            "/api/admin/users/{user_id}/action/": {"post": {"summary": "Admin user lifecycle actions", "tags": ["Admin"]}},
            "/api/admin/tickets/": {"get": {"summary": "Admin support ticket queue", "tags": ["Admin"]}},
            "/api/admin/tickets/{ticket_id}/action/": {"post": {"summary": "Admin support ticket resolution", "tags": ["Admin"]}},
        }
    }
    return JsonResponse(schema)


