from django.core.management.base import BaseCommand
from decimal import Decimal
from config.admin_credentials import ensure_admin_account
from markets.models import Market, Asset
from markets.data import ASSETS, BONDS_CATALOG


class Command(BaseCommand):
    help = 'Seeds financial markets, equity/commodity/bond assets, and ensures protected admin account'

    def handle(self, *args, **options):
        self.stdout.write("Seeding PesaMarkets production database...")

        # 1. Ensure protected master administrator account from secure config
        admin_user = ensure_admin_account()

        # 2. Create markets
        def get_or_create_seeded_market(sym, mkt_name):
            mkt = Market.objects.filter(symbol=sym).first()
            if not mkt:
                mkt = Market.objects.create(symbol=sym, name=mkt_name)
            Market.objects.filter(symbol=sym).exclude(id=mkt.id).delete()
            return mkt

        nse = get_or_create_seeded_market('NSE', 'Nairobi Securities Exchange')
        nasdaq = get_or_create_seeded_market('NASDAQ', 'NASDAQ Stock Market')
        nyse = get_or_create_seeded_market('NYSE', 'New York Stock Exchange')
        lse = get_or_create_seeded_market('LSE', 'London Stock Exchange')
        tse = get_or_create_seeded_market('TSE', 'Tokyo Stock Exchange')
        us_treasury = get_or_create_seeded_market('US_TREASURY', 'United States Department of the Treasury')
        uk_dmo = get_or_create_seeded_market('UK_DMO', 'United Kingdom Debt Management Office')
        mof_japan = get_or_create_seeded_market('MOF_JAPAN', 'Ministry of Finance Japan')
        cbk_mkt = get_or_create_seeded_market('CBK', 'Central Bank of Kenya (Fixed Income)')
        com_mkt = get_or_create_seeded_market('COMEX', 'Commodity Exchange (COMEX)')
        nymex = get_or_create_seeded_market('NYMEX', 'New York Mercantile Exchange (NYMEX)')
        ice = get_or_create_seeded_market('ICE', 'Intercontinental Exchange (ICE)')
        cbot = get_or_create_seeded_market('CBOT', 'Chicago Board of Trade (CBOT)')

        # Clean up any legacy crypto markets or assets
        Market.objects.filter(symbol='CRYPTO').delete()
        Asset.objects.filter(category='crypto').delete()

        market_map = {
            'NSE': nse,
            'NASDAQ': nasdaq,
            'NYSE': nyse,
            'LSE': lse,
            'TSE': tse,
            'US_TREASURY': us_treasury,
            'UK_DMO': uk_dmo,
            'MOF_JAPAN': mof_japan,
            'COMMODITIES': com_mkt,
            'COMEX': com_mkt,
            'NYMEX': nymex,
            'ICE': ice,
            'CBOT': cbot,
            'CBK': cbk_mkt,
        }

        # 3. Create / Update Assets from ASSETS catalog
        asset_objs = {}
        for sym, d in ASSETS.items():
            mkt = market_map.get(d.get('market'), nasdaq)
            asset, _ = Asset.objects.update_or_create(
                symbol=sym,
                defaults={
                    'name': d.get('name', sym),
                    'market': mkt,
                    'current_price': Decimal(str(d.get('price', 0.0))),
                    'currency': d.get('currency', 'USD'),
                    'category': d.get('category', 'equities'),
                    'sector': d.get('sector', ''),
                    'industry': d.get('industry', ''),
                    'description': d.get('description', ''),
                    'volume': str(d.get('volume', '')),
                    'market_cap': str(d.get('market_cap', '')),
                    'change_percent': float(d.get('change_percent', 0.0)),
                    'top_50_rank': d.get('top_50_rank'),
                    'is_top_50': d.get('is_top_50', False),
                    'underperformance_warning': d.get('underperformance_warning', False),
                    'warning_reason': d.get('warning_reason', ''),
                    'christian_ethics_score': d.get('christian_ethics_score', 95),
                    'christian_ethics_notes': d.get('christian_ethics_notes', 'Verified Ethical & Responsible Investment'),
                    'status': d.get('status', 'top_50'),
                }
            )
            asset_objs[sym] = asset

        # 4. Create / Update Bond & T-Bill Assets from BONDS_CATALOG
        for b_sym, b_data in BONDS_CATALOG.items():
            if b_sym not in asset_objs:
                mkt = market_map.get(b_data.get('market'), cbk_mkt)
                asset, _ = Asset.objects.update_or_create(
                    symbol=b_sym,
                    defaults={
                        'name': b_data.get('name', b_sym),
                        'market': mkt,
                        'current_price': Decimal(str(b_data.get('price', 100.0))),
                        'currency': b_data.get('currency', 'KES'),
                        'category': 'bonds',
                        'change_percent': float(b_data.get('change_percent', 0.0)),
                    }
                )
                asset_objs[b_sym] = asset

        # Prune any stale or non-compliant assets
        valid_symbols = set(ASSETS.keys()) | set(BONDS_CATALOG.keys())
        Asset.objects.exclude(symbol__in=valid_symbols).delete()

        self.stdout.write(self.style.SUCCESS(
            f"Successfully seeded {len(asset_objs)} assets across {Market.objects.count()} markets. "
            f"Admin account '{admin_user.username}' verified (credentials protected in config/admin_credentials.py + .env)."
        ))
