"""Uygulama yapılandırması, RSS kaynakları, çalışma modları ve eşik değerleri."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

load_dotenv()


def _get_int_env(name: str, default: int, minimum: int = 1) -> int:
    """Ortam değişkenini güvenli biçimde tam sayıya çevirir."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
        return max(minimum, value)
    except ValueError:
        return default


def get_istanbul_tz() -> tzinfo:
    """Türkiye saat dilimini döndürür (tzdata yoksa UTC+3'e düşer)."""
    try:
        return ZoneInfo("Europe/Istanbul")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=3), name="TRT")


@dataclass(frozen=True)
class FeedSource:
    """Tek bir RSS haber kaynağını temsil eder."""

    name: str
    url: str
    category: str
    language: str


@dataclass(frozen=True)
class ModeConfig:
    """Çalışma moduna özel analiz, filtre ve kaynak kuralları."""

    key: str
    label: str
    description: str
    categories: tuple[str, ...]
    min_impact_score: int
    max_items: int


# API ve ortam ayarları
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"

TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# Durum ve zamanlama ayarları
STATE_FILE: Path = Path(os.getenv("STATE_FILE", "state.json"))
DEFAULT_MODE: str = "makro"
NEWS_LOOKBACK_HOURS: int = _get_int_env("NEWS_LOOKBACK_HOURS", default=6, minimum=1)
MAX_SEEN_HASHES: int = _get_int_env("MAX_SEEN_HASHES", default=500, minimum=50)

# Ağ ve analiz sınırları
FETCH_TIMEOUT_SECONDS: int = _get_int_env("FETCH_TIMEOUT_SECONDS", default=15, minimum=3)
MAX_CONCURRENT_FETCHES: int = _get_int_env("MAX_CONCURRENT_FETCHES", default=10, minimum=1)
MAX_NEWS_ITEMS_PER_ANALYSIS: int = _get_int_env("MAX_NEWS_ITEMS_PER_ANALYSIS", default=60, minimum=5)

# Telegram mesaj sınırları
TELEGRAM_MAX_MESSAGE_LENGTH: int = 4096
TELEGRAM_SAFE_CHUNK_LENGTH: int = 3800
TELEGRAM_REQUEST_TIMEOUT_SECONDS: int = _get_int_env("TELEGRAM_REQUEST_TIMEOUT_SECONDS", default=20, minimum=5)

# Eşik değerleri
DEFAULT_IMPACT_THRESHOLD: int = _get_int_env("DEFAULT_IMPACT_THRESHOLD", default=5, minimum=1)
URGENT_IMPACT_THRESHOLD: int = _get_int_env("URGENT_IMPACT_THRESHOLD", default=8, minimum=1)

# Çalışma modları
MODES: dict[str, ModeConfig] = {
    "makro": ModeConfig(
        key="makro",
        label="Makroekonomi (Geniş Kapsam)",
        description=(
            "Küresel makroekonomi (Fed, ECB, ABD verileri, emtia, tahvil) ve "
            "Türkiye ekonomisini (TCMB, BIST, döviz, enflasyon) dengeli özetler."
        ),
        categories=("global_macro", "turkey_macro"),
        min_impact_score=DEFAULT_IMPACT_THRESHOLD,
        max_items=10,
    ),
    "btc": ModeConfig(
        key="btc",
        label="Bitcoin & Kripto Mercekli Makro",
        description=(
            "Kripto ve küresel makro kaynaklarını tarar; her makro gelişmeyi "
            "Bitcoin ve kripto likiditesi üzerindeki fiyat/yön etkisine göre yorumlar."
        ),
        categories=("crypto", "global_macro"),
        min_impact_score=DEFAULT_IMPACT_THRESHOLD,
        max_items=10,
    ),
    "yerel": ModeConfig(
        key="yerel",
        label="Türkiye Ekonomisi Odaklı",
        description=(
            "Yalnızca yurt içi ekonomi, TCMB kararları, BIST, kur, enflasyon ve "
            "vergi/regülasyon gelişmelerini süzer."
        ),
        categories=("turkey_macro",),
        min_impact_score=DEFAULT_IMPACT_THRESHOLD,
        max_items=10,
    ),
    "acil": ModeConfig(
        key="acil",
        label="Yüksek Etki / Acil Mod",
        description=(
            "Tüm kaynakları tarar; yalnızca 10 üzerinden 8 ve üzeri etki puanı "
            "alan kritik piyasa kırılımlarında bildirim gönderir."
        ),
        categories=("global_macro", "turkey_macro", "crypto"),
        min_impact_score=URGENT_IMPACT_THRESHOLD,
        max_items=6,
    ),
}

# Çalışan güncel RSS kaynakları
RSS_FEEDS: tuple[FeedSource, ...] = (
    # Küresel Makroekonomi
    FeedSource(
        name="CNBC Top News",
        url="https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
        category="global_macro",
        language="en",
    ),
    FeedSource(
        name="CNBC Finance",
        url="https://www.cnbc.com/id/10000664/device/rss/rss.html",
        category="global_macro",
        language="en",
    ),
    FeedSource(
        name="MarketWatch Top Stories",
        url="https://feeds.marketwatch.com/marketwatch/topstories",
        category="global_macro",
        language="en",
    ),
    FeedSource(
        name="Investing.com Global Economy",
        url="https://www.investing.com/rss/news_14.rss",
        category="global_macro",
        language="en",
    ),
    FeedSource(
        name="Investing.com Stock Market",
        url="https://www.investing.com/rss/news_25.rss",
        category="global_macro",
        language="en",
    ),
    FeedSource(
        name="Federal Reserve Press",
        url="https://www.federalreserve.gov/feeds/press_all.xml",
        category="global_macro",
        language="en",
    ),
    FeedSource(
        name="ECB Press Releases",
        url="https://www.ecb.europa.eu/rss/press.html",
        category="global_macro",
        language="en",
    ),
    # Kripto & Bitcoin
    FeedSource(
        name="CoinDesk",
        url="https://www.coindesk.com/arc/outboundfeeds/rss/",
        category="crypto",
        language="en",
    ),
    FeedSource(
        name="Cointelegraph",
        url="https://cointelegraph.com/rss",
        category="crypto",
        language="en",
    ),
    FeedSource(
        name="Decrypt",
        url="https://decrypt.co/feed",
        category="crypto",
        language="en",
    ),
    FeedSource(
        name="The Block",
        url="https://www.theblock.co/rss.xml",
        category="crypto",
        language="en",
    ),
    # Türkiye Ekonomisi
    FeedSource(
        name="Ekonomim",
        url="https://www.ekonomim.com/export/rss",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="Anadolu Ajansı Ekonomi",
        url="https://www.aa.com.tr/tr/rss/default?cat=ekonomi",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="Investing.com TR Ekonomi",
        url="https://tr.investing.com/rss/news_14.rss",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="Investing.com TR Döviz",
        url="https://tr.investing.com/rss/forex_News.rss",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="TRT Haber Ekonomi",
        url="https://www.trthaber.com/ekonomi_articles.rss",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="Habertürk Ekonomi",
        url="https://www.haberturk.com/rss/ekonomi.xml",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="NTV Ekonomi",
        url="https://www.ntv.com.tr/ekonomi.rss",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="Dünya Gazetesi",
        url="https://www.dunya.com/rss",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="Bloomberg HT (Google News)",
        url="https://news.google.com/rss/search?q=site:bloomberght.com&hl=tr&gl=TR&ceid=TR:tr",
        category="turkey_macro",
        language="tr",
    ),
    FeedSource(
        name="TCMB & Para Politikası (Google News)",
        url="https://news.google.com/rss/search?q=TCMB+OR+%22Merkez+Bankas%C4%B1%22+OR+PPK+faiz&hl=tr&gl=TR&ceid=TR:tr",
        category="turkey_macro",
        language="tr",
    ),
)


def get_feeds_for_mode(mode_key: str) -> list[FeedSource]:
    """Belirtilen moda uygun RSS kaynaklarının listesini döndürür."""
    mode = MODES.get(mode_key, MODES[DEFAULT_MODE])
    allowed = set(mode.categories)
    return [feed for feed in RSS_FEEDS if feed.category in allowed]
