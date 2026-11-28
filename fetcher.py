"""Asenkron RSS veri toplayıcı, HTML temizleyici ve zaman filtresi modülü."""

from __future__ import annotations

import asyncio
import calendar
import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Optional, Sequence

import aiohttp
import feedparser

from config import FETCH_TIMEOUT_SECONDS, MAX_CONCURRENT_FETCHES, NEWS_LOOKBACK_HOURS, FeedSource
from state_manager import compute_article_hash, normalize_title

logger = logging.getLogger(__name__)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}


class _HTMLTextExtractor(HTMLParser):
    """HTML metninden script/style etiketleri hariç düz metin çıkarır."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag.lower() in {"p", "br", "div", "li"}:
            self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        return "".join(self._chunks)


def strip_html(raw_text: str, max_chars: int = 700) -> str:
    """HTML etiketlerini ve fazla boşlukları temizleyip metni kısaltır."""
    if not raw_text:
        return ""
    extractor = _HTMLTextExtractor()
    try:
        extractor.feed(raw_text)
        extractor.close()
        text = extractor.get_text()
    except Exception:
        text = re.sub(r"<[^>]+>", " ", raw_text)

    # Çift kaçışlı HTML entity durumlarına karşı iki kez unescape uygula.
    text = html.unescape(html.unescape(text))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 3].rsplit(" ", 1)[0] + "..."
    return text


def parse_entry_datetime(entry: Any) -> Optional[datetime]:
    """RSS/Atom girdisinden UTC datetime üretir."""
    for field_name in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed_struct = entry.get(field_name)
        if parsed_struct is not None:
            try:
                epoch = calendar.timegm(parsed_struct)
                return datetime.fromtimestamp(epoch, tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                pass

    for str_field in ("published", "updated", "pubDate", "created"):
        raw_date = entry.get(str_field)
        if not isinstance(raw_date, str) or not raw_date.strip():
            continue
        dt = _parse_date_string(raw_date.strip())
        if dt is not None:
            return dt

    return None


def _parse_date_string(value: str) -> Optional[datetime]:
    """RFC 2822 veya ISO 8601 tarih metnini UTC datetime'a dönüştürür."""
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass

    try:
        iso_candidate = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


@dataclass(frozen=True)
class NewsItem:
    """Temizlenmiş ve zaman filtresinden geçmiş tek bir haber öğesi."""

    title: str
    summary: str
    link: str
    source: str
    category: str
    published_at: datetime
    item_hash: str


class NewsFetcher:
    """Tüm RSS kaynaklarını paralel ve hata toleranslı şekilde tarar."""

    def __init__(
        self,
        lookback_hours: int = NEWS_LOOKBACK_HOURS,
        timeout_seconds: int = FETCH_TIMEOUT_SECONDS,
        max_concurrent: int = MAX_CONCURRENT_FETCHES,
    ) -> None:
        self.lookback_hours = lookback_hours
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self.max_concurrent = max_concurrent

    async def fetch_all(self, feeds: Sequence[FeedSource]) -> list[NewsItem]:
        """Verilen RSS listesini paralel çeker, son N saat içindeki haberleri döndürür."""
        if not feeds:
            return []

        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=self.lookback_hours)
        # Saat dilimi etiketi eksik yerel siteler için küçük bir ileri tolerans payı.
        future_limit = now + timedelta(hours=4)

        semaphore = asyncio.Semaphore(self.max_concurrent)
        async with aiohttp.ClientSession(timeout=self.timeout, headers=_DEFAULT_HEADERS) as session:
            tasks = [
                self._fetch_single_feed(session, semaphore, feed, cutoff, future_limit)
                for feed in feeds
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

        collected: list[NewsItem] = []
        seen_hashes: set[str] = set()
        seen_titles: set[str] = set()

        for feed, result in zip(feeds, results):
            if isinstance(result, BaseException):
                logger.warning("RSS kaynağı atlandı (%s): %s", feed.name, result)
                continue
            for item in result:
                norm_title = normalize_title(item.title)
                if item.item_hash in seen_hashes or (norm_title and norm_title in seen_titles):
                    continue
                seen_hashes.add(item.item_hash)
                if norm_title:
                    seen_titles.add(norm_title)
                collected.append(item)

        collected.sort(key=lambda x: x.published_at, reverse=True)
        logger.info("Toplam %d kaynaktan son %d saate ait %d haber toplandı.", len(feeds), self.lookback_hours, len(collected))
        return collected

    async def _fetch_single_feed(
        self,
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        feed: FeedSource,
        cutoff: datetime,
        future_limit: datetime,
    ) -> list[NewsItem]:
        async with semaphore:
            try:
                async with session.get(feed.url, allow_redirects=True) as resp:
                    if resp.status >= 400:
                        logger.warning("RSS kaynağı HTTP %d döndürdü, atlanıyor: %s", resp.status, feed.name)
                        return []
                    raw_bytes = await resp.read()
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.warning("RSS kaynağı zaman aşımı/bağlantı hatası (%s): %s", feed.name, exc)
                return []
            except Exception as exc:
                logger.warning("RSS kaynağı beklenmeyen hata (%s): %s", feed.name, exc)
                return []

        parsed = feedparser.parse(raw_bytes)
        if getattr(parsed, "bozo", False) and not getattr(parsed, "entries", None):
            logger.warning("RSS ayrıştırılamadı, atlanıyor (%s): %s", feed.name, getattr(parsed, "bozo_exception", ""))
            return []

        items: list[NewsItem] = []
        for entry in parsed.entries:
            title = strip_html(entry.get("title", ""), max_chars=240)
            if not title:
                continue

            published_at = parse_entry_datetime(entry)
            if published_at is None:
                continue
            if published_at < cutoff or published_at > future_limit:
                continue

            link = str(entry.get("link") or entry.get("id") or "").strip()
            raw_summary = entry.get("summary") or entry.get("description") or ""
            if not raw_summary and isinstance(entry.get("content"), list) and entry["content"]:
                raw_summary = entry["content"][0].get("value", "")

            summary = strip_html(raw_summary, max_chars=650)
            item_hash = compute_article_hash(title, link)

            items.append(
                NewsItem(
                    title=title,
                    summary=summary,
                    link=link,
                    source=feed.name,
                    category=feed.category,
                    published_at=published_at,
                    item_hash=item_hash,
                )
            )

        logger.debug("Kaynak tarandı: %s -> %d güncel haber", feed.name, len(items))
        return items
