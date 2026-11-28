"""
Live Market Data & Foreign Exchange Service for PesaMarkets.

Provides real-time FX conversion rates and live market quote enrichment
with in-memory TTL caching and resilient fallback to verified catalog quotes.
"""

import json
import logging
import os
import time
import urllib.parse
import urllib.request

from django.db.models import Sum

from markets.data import ASSETS, BONDS_CATALOG, EXCHANGE_RATES, get_asset_logo, get_company_image
from markets.models import Transaction, Portfolio

logger = logging.getLogger(__name__)

_FX_CACHE = {"timestamp": 0.0, "rates": None, "source": "static"}
_FX_TTL_SECONDS = 900  # 15 minutes

_QUOTE_CACHE = {}
_QUOTE_TTL_SECONDS = 60


def get_live_fx_rates(force_refresh=False):
    """
    Returns live exchange rates relative to 1 USD (USD, KES, EUR, GBP, JPY).
    Uses open.er-api.com with 15-minute caching and falls back to EXCHANGE_RATES.
    """
    now = time.time()
    if not force_refresh and _FX_CACHE["rates"] and (now - _FX_CACHE["timestamp"] < _FX_TTL_SECONDS):
        return dict(_FX_CACHE["rates"]), _FX_CACHE["source"]

    rates = dict(EXCHANGE_RATES)
    source = "catalog_baseline"

    try:
        req = urllib.request.Request(
            "https://open.er-api.com/v6/latest/USD",
            headers={"User-Agent": "PesaMarkets/1.0"}
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("result") == "success" and isinstance(payload.get("rates"), dict):
                api_rates = payload["rates"]
                for cur in ("USD", "KES", "EUR", "GBP", "JPY"):
                    if cur in api_rates and float(api_rates[cur]) > 0:
                        rates[cur] = round(float(api_rates[cur]), 4)
                source = "open_er_api_live"
    except Exception as exc:
        logger.debug("FX live fetch fallback to baseline: %s", exc)

    _FX_CACHE["timestamp"] = now
    _FX_CACHE["rates"] = dict(rates)
    _FX_CACHE["source"] = source
    return rates, source


def _fetch_finnhub_quote(symbol, api_key):
    url = f"https://finnhub.io/api/v1/quote?symbol={urllib.parse.quote(symbol)}&token={urllib.parse.quote(api_key)}"
    req = urllib.request.Request(url, headers={"User-Agent": "PesaMarkets/1.0"})
    with urllib.request.urlopen(req, timeout=3) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if data.get("c") and float(data["c"]) > 0:
            return {
                "price": round(float(data["c"]), 2),
                "change": round(float(data.get("d") or 0.0), 2),
                "change_percent": round(float(data.get("dp") or 0.0), 2),
                "day_high": round(float(data.get("h") or data["c"]), 2),
                "day_low": round(float(data.get("l") or data["c"]), 2),
                "feed": "finnhub_live",
            }
    return None


def get_live_quote(symbol, force_live=False):
    """
    Returns quote data for a symbol, optionally enriching US/global equities
    via configured Finnhub API key while preserving catalog metadata and fallback.
    """
    sym_upper = str(symbol).upper().strip()
    base = ASSETS.get(sym_upper)
    if not base:
        return None

    result = dict(base)
    result["feed_source"] = "catalog_realtime"

    if not force_live:
        return result

    now = time.time()
    cached = _QUOTE_CACHE.get(sym_upper)
    if cached and (now - cached["ts"] < _QUOTE_TTL_SECONDS):
        result.update(cached["data"])
        return result

    finnhub_key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if finnhub_key and base.get("market") in ("NASDAQ", "NYSE"):
        try:
            live_data = _fetch_finnhub_quote(sym_upper, finnhub_key)
            if live_data:
                live_data["feed_source"] = live_data.pop("feed")
                _QUOTE_CACHE[sym_upper] = {"ts": now, "data": live_data}
                result.update(live_data)
        except Exception as exc:
            logger.debug("Finnhub live quote fallback for %s: %s", sym_upper, exc)

    return result


def get_user_bond_portfolio(user):
    """
    Computes the authenticated user's authentic fixed income / sovereign bond holdings
    strictly from their database Transaction records (no shared/demo holdings).
    """
    empty_portfolio = {
        "total_invested": 0.0,
        "total_face_value": 0.0,
        "unrealized_pnl": 0.0,
        "avg_yield": 0.0,
        "next_coupon_payment": "KES 0",
        "next_coupon_date": "N/A",
        "holdings": [],
    }

    if not user or not user.is_authenticated:
        return empty_portfolio

    portfolio_obj = Portfolio.objects.filter(user=user).first()
    if not portfolio_obj:
        return empty_portfolio

    bond_txs = (
        Transaction.objects.filter(portfolio=portfolio_obj, asset__category='bonds')
        .select_related('asset')
        .order_by('date')
    )
    if not bond_txs.exists():
        return empty_portfolio

    grouped = {}
    for tx in bond_txs:
        sym = tx.asset.symbol
        catalog_info = BONDS_CATALOG.get(sym, ASSETS.get(sym, {}))
        unit_face = float(catalog_info.get("face_value", 50000))
        qty = float(tx.quantity or 0)
        amt = float(tx.total_amount or (float(tx.price_at_transaction or 0) * qty))

        if sym not in grouped:
            grouped[sym] = {
                "symbol": sym,
                "name": tx.asset.name,
                "logo": get_asset_logo(sym),
                "image": get_company_image(sym),
                "units": 0.0,
                "cost": 0.0,
                "unit_face_value": unit_face,
                "yield": float(catalog_info.get("yield_to_maturity", 0.0)),
                "coupon": float(catalog_info.get("coupon_rate", 0.0)),
                "maturity": catalog_info.get("maturity_date", "N/A"),
                "tax_exempt": bool(catalog_info.get("tax_exempt", False)),
                "category": catalog_info.get("subcategory", "bond"),
            }

        if tx.action == "BUY":
            grouped[sym]["units"] += qty
            grouped[sym]["cost"] += amt
        elif tx.action == "SELL":
            grouped[sym]["units"] = max(0.0, grouped[sym]["units"] - qty)
            grouped[sym]["cost"] = max(0.0, grouped[sym]["cost"] - amt)

    holdings = []
    total_invested = 0.0
    total_face = 0.0
    weighted_yield_sum = 0.0
    next_coupon_amt = 0.0
    next_coupon_date = "N/A"

    for sym, h in grouped.items():
        if h["units"] > 0:
            face_val = round(h["units"] * h["unit_face_value"], 2)
            cost_val = round(h["cost"], 2)
            holdings.append({
                "symbol": sym,
                "name": h["name"],
                "logo": h["logo"],
                "image": h["image"],
                "face_value": face_val,
                "units": int(h["units"]) if h["units"].is_integer() else round(h["units"], 2),
                "cost": cost_val,
                "current_value": cost_val,
                "yield": h["yield"],
                "coupon": h["coupon"],
                "maturity": h["maturity"],
                "tax_exempt": h["tax_exempt"],
                "category": h["category"],
            })
            total_invested += cost_val
            total_face += face_val
            weighted_yield_sum += h["yield"] * face_val
            if h["coupon"] > 0:
                next_coupon_amt += round((face_val * (h["coupon"] / 100.0)) / 2.0, 2)
                if next_coupon_date == "N/A":
                    next_coupon_date = h["maturity"]

    avg_yield = round(weighted_yield_sum / total_face, 2) if total_face > 0 else 0.0

    return {
        "total_invested": round(total_invested, 2),
        "total_face_value": round(total_face, 2),
        "unrealized_pnl": 0.0,
        "avg_yield": avg_yield,
        "next_coupon_payment": f"KES {next_coupon_amt:,.0f}",
        "next_coupon_date": next_coupon_date,
        "holdings": holdings,
    }
