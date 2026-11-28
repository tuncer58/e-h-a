"""Telegram Bot API iletişimi, komut ayrıştırma ve akıllı mesaj bölme modülü."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

import aiohttp

from config import (
    MAX_SEEN_HASHES,
    MODES,
    TELEGRAM_MAX_MESSAGE_LENGTH,
    TELEGRAM_REQUEST_TIMEOUT_SECONDS,
    TELEGRAM_SAFE_CHUNK_LENGTH,
    get_istanbul_tz,
)
from state_manager import BotState

if TYPE_CHECKING:
    from agent import AnalyzedNewsItem, NewsAnalysisResponse

logger = logging.getLogger(__name__)

_TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}/{method}"
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class TelegramCommand:
    """Yetkili Telegram kullanıcısından gelen ayrıştırılmış komutu temsil eder."""

    update_id: int
    chat_id: str
    command: str
    args: list[str]
    raw_text: str


def split_message(text: str, max_length: int = TELEGRAM_SAFE_CHUNK_LENGTH) -> list[str]:
    """Uzun Telegram mesajlarını 4096 sınırını aşmadan paragraf/satır sınırlarından böler."""
    content = (text or "").strip()
    if not content:
        return []

    limit = min(max(1, max_length), TELEGRAM_MAX_MESSAGE_LENGTH)
    if len(content) <= limit:
        return [content]

    chunks: list[str] = []
    current = ""

    for paragraph in content.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue

        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= limit:
            current = candidate
            continue

        if current:
            chunks.append(current)
            current = ""

        if len(paragraph) <= limit:
            current = paragraph
            continue

        # Tek bir paragraf limiti aşıyorsa satırlardan veya kelimelerden böl.
        for line_chunk in _split_long_block(paragraph, limit):
            if len(line_chunk) <= limit:
                chunks.append(line_chunk)

    if current:
        chunks.append(current)

    return chunks


def _split_long_block(block: str, limit: int) -> list[str]:
    """Tek bir uzun paragrafı önce satırlara, gerekirse kelimelere bölerek parçalar."""
    parts: list[str] = []
    current_line = ""

    for line in block.split("\n"):
        candidate = f"{current_line}\n{line}" if current_line else line
        if len(candidate) <= limit:
            current_line = candidate
            continue

        if current_line:
            parts.append(current_line)
            current_line = ""

        if len(line) <= limit:
            current_line = line
            continue

        current_word_buf = ""
        for word in line.split(" "):
            word_candidate = f"{current_word_buf} {word}" if current_word_buf else word
            if len(word_candidate) <= limit:
                current_word_buf = word_candidate
            else:
                if current_word_buf:
                    parts.append(current_word_buf)
                while len(word) > limit:
                    parts.append(word[:limit])
                    word = word[limit:]
                current_word_buf = word
        if current_word_buf:
            current_line = current_word_buf

    if current_line:
        parts.append(current_line)

    return parts


def _strip_html_tags(text: str) -> str:
    """HTML ayrıştırma hatası fallback'i için etiketleri kaldırır."""
    return html.unescape(_HTML_TAG_RE.sub("", text))


def _format_tr_timestamp(iso_str: Optional[str] = None) -> str:
    """UTC zamanını İstanbul saatine çevirip okunaklı string olarak döner."""
    tr_tz = get_istanbul_tz()
    if iso_str:
        try:
            dt = datetime.fromisoformat(iso_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(tr_tz).strftime("%d.%m.%Y %H:%M TSİ")
        except ValueError:
            return iso_str
    return datetime.now(tr_tz).strftime("%d.%m.%Y %H:%M TSİ")


class TelegramController:
    """Telegram Bot API ile güvenli komut okuma ve bülten gönderimi yapar."""

    def __init__(
        self,
        bot_token: str,
        allowed_chat_id: str,
        timeout_seconds: int = TELEGRAM_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.allowed_chat_id = str(allowed_chat_id).strip()
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def get_pending_commands(
        self,
        last_update_id: Optional[int] = None,
    ) -> tuple[list[TelegramCommand], Optional[int]]:
        """getUpdates üzerinden bekleyen komutları okur; yalnızca yetkili kullanıcıyı işler."""
        payload: dict[str, Any] = {
            "timeout": 0,
            "limit": 100,
            "allowed_updates": ["message", "channel_post"],
        }
        if last_update_id is not None:
            payload["offset"] = last_update_id + 1

        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            data = await self._api_request(session, "getUpdates", payload)

        if not data or not data.get("ok"):
            return [], last_update_id

        updates = data.get("result", [])
        if not isinstance(updates, list) or not updates:
            return [], last_update_id

        commands: list[TelegramCommand] = []
        newest_update_id = last_update_id

        for update in updates:
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                newest_update_id = update_id if newest_update_id is None else max(newest_update_id, update_id)

            msg = update.get("message") or update.get("channel_post")
            if not isinstance(msg, dict):
                continue

            chat = msg.get("chat", {})
            chat_id = str(chat.get("id", "")).strip()
            if not chat_id or chat_id != self.allowed_chat_id:
                logger.warning("Yetkisiz Telegram mesajı yok sayıldı (chat_id=%s).", chat_id or "bilinmiyor")
                continue

            text = (msg.get("text") or "").strip()
            if not text.startswith("/"):
                continue

            parts = text.split()
            raw_cmd = parts[0].split("@", maxsplit=1)[0].lower()
            args = [arg.strip() for arg in parts[1:] if arg.strip()]
            commands.append(
                TelegramCommand(
                    update_id=int(update_id) if isinstance(update_id, int) else 0,
                    chat_id=chat_id,
                    command=raw_cmd,
                    args=args,
                    raw_text=text,
                )
            )

        return commands, newest_update_id

    async def send_message(
        self,
        text: str,
        parse_mode: Optional[str] = "HTML",
        disable_web_page_preview: bool = True,
    ) -> bool:
        """Mesajı gerekirse bölerek Telegram hesabına gönderir."""
        chunks = split_message(text)
        if not chunks:
            return True

        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            for index, chunk in enumerate(chunks, start=1):
                sent = await self._send_chunk_with_fallback(
                    session=session,
                    chunk=chunk,
                    parse_mode=parse_mode,
                    disable_web_page_preview=disable_web_page_preview,
                )
                if not sent:
                    logger.error("Telegram mesaj parçası gönderilemedi (%d/%d).", index, len(chunks))
                    return False
                if index < len(chunks):
                    await asyncio.sleep(0.35)

        return True

    async def _send_chunk_with_fallback(
        self,
        session: aiohttp.ClientSession,
        chunk: str,
        parse_mode: Optional[str],
        disable_web_page_preview: bool,
    ) -> bool:
        payload: dict[str, Any] = {
            "chat_id": self.allowed_chat_id,
            "text": chunk,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode

        response = await self._api_request(session, "sendMessage", payload)
        if response and response.get("ok"):
            return True

        # HTML biçimlendirmesi reddedilirse düz metin olarak tekrar dene.
        if parse_mode and response and response.get("error_code") == 400:
            logger.warning("HTML parse hatası alındı; mesaj düz metin olarak yeniden gönderiliyor.")
            plain_payload = {
                "chat_id": self.allowed_chat_id,
                "text": _strip_html_tags(chunk)[:TELEGRAM_MAX_MESSAGE_LENGTH],
                "disable_web_page_preview": disable_web_page_preview,
            }
            retry_resp = await self._api_request(session, "sendMessage", plain_payload)
            return bool(retry_resp and retry_resp.get("ok"))

        return False

    async def _api_request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        payload: dict[str, Any],
    ) -> Optional[dict[str, Any]]:
        url = _TELEGRAM_API_BASE.format(token=self.bot_token, method=method)
        for attempt in range(2):
            try:
                async with session.post(url, json=payload) as resp:
                    data = await resp.json(content_type=None)
                    if resp.status == 429 and attempt == 0:
                        retry_after = int(data.get("parameters", {}).get("retry_after", 2))
                        await asyncio.sleep(min(retry_after, 10))
                        continue
                    if not isinstance(data, dict):
                        logger.error("Telegram API beklenmeyen yanıt döndürdü (%s): HTTP %d", method, resp.status)
                        return None
                    if not data.get("ok"):
                        logger.error(
                            "Telegram API hatası (%s): code=%s desc=%s",
                            method,
                            data.get("error_code"),
                            data.get("description"),
                        )
                    return data
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                # Token bilgisinin loglara sızmasını engellemek için yalnızca hata türünü/özetini yaz.
                logger.error("Telegram API bağlantı hatası (%s): %s", method, type(exc).__name__)
                if attempt == 0:
                    await asyncio.sleep(1)
        return None

    @staticmethod
    def format_mode_changed_message(mode_key: str) -> str:
        """Mod değişikliği onay mesajını oluşturur."""
        mode = MODES[mode_key]
        return (
            f"⚙️ <b>Çalışma Modu Güncellendi</b>\n\n"
            f"• <b>Aktif Mod:</b> <code>{html.escape(mode.key)}</code> — {html.escape(mode.label)}\n"
            f"• <b>Etki Eşiği:</b> {mode.min_impact_score}/10 ve üzeri\n"
            f"• <b>Kapsam:</b> {html.escape(mode.description)}"
        )

    @staticmethod
    def format_invalid_mode_message(requested: str) -> str:
        """Geçersiz mod komutuna rehber yanıtı üretir."""
        valid = ", ".join(f"<code>/mod {key}</code>" for key in MODES)
        requested_esc = html.escape(requested or "(boş)")
        return (
            f"⚠️ Geçersiz mod: <code>{requested_esc}</code>\n\n"
            f"Kullanılabilir mod komutları:\n{valid}"
        )

    @staticmethod
    def format_status_message(state: BotState, max_hashes: int = MAX_SEEN_HASHES) -> str:
        """Aktif mod, hafıza sayısı ve komut listesini içeren /durum mesajı üretir."""
        mode = MODES.get(state.active_mode, MODES["makro"])
        last_run = _format_tr_timestamp(state.last_run_at) if state.last_run_at else "Henüz çalışmadı"
        return (
            "📊 <b>Yapay Zeka Haber Ajanı — Durum</b>\n\n"
            f"• <b>Aktif Mod:</b> <code>{html.escape(mode.key)}</code> ({html.escape(mode.label)})\n"
            f"• <b>Bildirim Eşiği:</b> {mode.min_impact_score}/10\n"
            f"• <b>Hafızadaki İşlenmiş Haber:</b> {len(state.seen_hashes)} / {max_hashes}\n"
            f"• <b>Son Çalışma:</b> {html.escape(last_run)}\n\n"
            "<b>Komutlar:</b>\n"
            "• <code>/mod makro</code> — Küresel + TR makroekonomi\n"
            "• <code>/mod btc</code> — BTC & kripto likidite mercekli makro\n"
            "• <code>/mod yerel</code> — Sadece Türkiye ekonomisi\n"
            "• <code>/mod acil</code> — Yalnızca 8+/10 kritik kırılımlar\n"
            "• <code>/durum</code> — Sistem durumu\n"
            "• <code>/yardim</code> — Yardım menüsü"
        )

    @staticmethod
    def format_help_message() -> str:
        """Kullanılabilir tüm Telegram komutlarını anlatan yardım mesajını üretir."""
        lines = ["🤖 <b>Ekonomi & Kripto Haber Ajanı Komutları</b>\n"]
        for mode in MODES.values():
            lines.append(
                f"• <code>/mod {html.escape(mode.key)}</code> — <b>{html.escape(mode.label)}</b> "
                f"(Eşik: {mode.min_impact_score}/10)\n  {html.escape(mode.description)}"
            )
        lines.append(
            "\n• <code>/durum</code> — Aktif modu, hafızadaki toplam işlenmiş haber sayısını ve son çalışma zamanını gösterir.\n"
            "• <code>/yardim</code> — Bu yardım mesajını gösterir."
        )
        return "\n".join(lines)

    @staticmethod
    def format_bulletin(
        analysis: NewsAnalysisResponse,
        items: list[AnalyzedNewsItem],
        mode_key: str,
    ) -> str:
        """Filtrelenmiş yapay zeka analizini şık bir Telegram HTML bültenine dönüştürür."""
        mode = MODES.get(mode_key, MODES["makro"])
        timestamp = _format_tr_timestamp()

        direction_badges = {
            "POZİTİF": "🟢 [POZİTİF]",
            "NEGATİF": "🔴 [NEGATİF]",
            "NÖTR": "⚪ [NÖTR]",
        }

        header_lines = [
            "📰 <b>Piyasa & Ekonomi Bülteni</b>",
            f"🏷 <b>Mod:</b> <code>{html.escape(mode.key)}</code> ({html.escape(mode.label)}) | 🕒 {html.escape(timestamp)}",
        ]
        if analysis.market_overview and analysis.market_overview.strip():
            header_lines.append(f"💡 <i>{html.escape(analysis.market_overview.strip())}</i>")

        paragraphs: list[str] = ["\n".join(header_lines)]

        for idx, item in enumerate(items, start=1):
            sentiment_val = item.market_direction.value
            badge = direction_badges.get(sentiment_val, f"[{sentiment_val}]")
            headline_esc = html.escape(item.headline)

            if item.primary_url.startswith(("http://", "https://")):
                url_esc = html.escape(item.primary_url, quote=True)
                title_line = f"<b>{idx}. <a href=\"{url_esc}\">{headline_esc}</a></b>"
            else:
                title_line = f"<b>{idx}. {headline_esc}</b>"

            sources_text = ", ".join(html.escape(src) for src in item.sources if src.strip())
            source_line = f"\n🔗 <b>Kaynaklar:</b> {sources_text}" if sources_text else ""

            block = (
                f"{title_line}\n"
                f"⚡ <b>Etki Puanı:</b> {item.impact_score}/10 | <b>Piyasa Yönü:</b> {badge}\n"
                f"📌 <b>Özet & Etki Analizi:</b> {html.escape(item.analysis)}"
                f"{source_line}"
            )
            paragraphs.append(block)

        return "\n\n".join(paragraphs)
