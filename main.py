"""Yapay Zeka Ekonomi & Kripto Haber Ajanı ana orkestratörü."""

from __future__ import annotations

import asyncio
import logging
import sys

from agent import NewsAgent
from config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    MAX_NEWS_ITEMS_PER_ANALYSIS,
    MAX_SEEN_HASHES,
    STATE_FILE,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    get_feeds_for_mode,
    MODES,
)
from fetcher import NewsFetcher
from state_manager import BotState, StateManager, normalize_title
from telegram_controller import TelegramCommand, TelegramController

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("main")


def _validate_environment() -> list[str]:
    """Zorunlu ortam değişkenlerinin eksik olup olmadığını kontrol eder."""
    missing: list[str] = []
    if not GEMINI_API_KEY:
        missing.append("GEMINI_API_KEY")
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not TELEGRAM_CHAT_ID:
        missing.append("TELEGRAM_CHAT_ID")
    return missing


async def _handle_telegram_commands(
    telegram: TelegramController,
    state_manager: StateManager,
    state: BotState,
) -> None:
    """Yetkili Telegram komutlarını sırayla işler ve yanıtlar."""
    commands, newest_update_id = await telegram.get_pending_commands(state.last_update_id)
    if newest_update_id is not None:
        state.last_update_id = newest_update_id

    for cmd in commands:
        await _execute_command(cmd, telegram, state_manager, state)


async def _execute_command(
    cmd: TelegramCommand,
    telegram: TelegramController,
    state_manager: StateManager,
    state: BotState,
) -> None:
    """Tek bir Telegram komutunu uygular."""
    if cmd.command == "/mod":
        requested_mode = cmd.args[0].lower() if cmd.args else ""
        if state_manager.set_mode(state, requested_mode):
            logger.info("Telegram komutuyla mod değiştirildi: %s", state.active_mode)
            await telegram.send_message(telegram.format_mode_changed_message(state.active_mode))
        else:
            await telegram.send_message(telegram.format_invalid_mode_message(requested_mode))
        return

    if cmd.command == "/durum":
        await telegram.send_message(telegram.format_status_message(state, max_hashes=MAX_SEEN_HASHES))
        return

    if cmd.command in {"/yardim", "/start", "/help"}:
        await telegram.send_message(telegram.format_help_message())
        return

    logger.debug("Tanımlı olmayan komut yok sayıldı: %s", cmd.command)


async def run_pipeline() -> int:
    """Komut kontrolü -> Veri çekme -> Tekilleştirme -> AI Analizi -> Telegram -> Kayıt."""
    missing_env = _validate_environment()
    if missing_env:
        logger.error("Eksik zorunlu ortam değişkenleri: %s", ", ".join(missing_env))
        return 1

    state_manager = StateManager(state_file=STATE_FILE, max_hashes=MAX_SEEN_HASHES)
    state = state_manager.load()

    telegram = TelegramController(
        bot_token=TELEGRAM_BOT_TOKEN,
        allowed_chat_id=TELEGRAM_CHAT_ID,
    )

    # 1. Telegram Komut Kontrolü
    prev_update_id = state.last_update_id
    prev_mode = state.active_mode
    await _handle_telegram_commands(telegram, state_manager, state)
    if state.last_update_id != prev_update_id or state.active_mode != prev_mode:
        state_manager.save(state)

    active_mode = state.active_mode
    mode_config = MODES[active_mode]
    logger.info("Boru hattı çalışıyor. Aktif mod: %s (%s)", active_mode, mode_config.label)

    # 2. RSS Veri Çekme
    feeds = get_feeds_for_mode(active_mode)
    fetcher = NewsFetcher()
    fetched_items = await fetcher.fetch_all(feeds)

    # 3. Tekilleştirme (Hafızadaki hash'ler + parti içi başlık tekilleştirme)
    unseen_items = []
    batch_titles: set[str] = set()
    for item in fetched_items:
        if state_manager.is_seen(state, item.item_hash):
            continue
        norm_title = normalize_title(item.title)
        if norm_title and norm_title in batch_titles:
            continue
        if norm_title:
            batch_titles.add(norm_title)
        unseen_items.append(item)

    if not unseen_items:
        logger.info("Yeni (görülmemiş) haber bulunamadı; sessizce çıkılıyor.")
        state_manager.save(state)
        return 0

    candidates = unseen_items[:MAX_NEWS_ITEMS_PER_ANALYSIS]
    logger.info("Analiz edilecek yeni haber adayı sayısı: %d", len(candidates))

    # 4. Yapay Zeka Analizi
    agent = NewsAgent(api_key=GEMINI_API_KEY, model=GEMINI_MODEL)
    analysis = await agent.analyze(candidates, mode_config)
    if analysis is None:
        logger.error("Yapay zeka analizi tamamlanamadı; haber hash'leri sonraki deneme için korunuyor.")
        state_manager.save(state)
        return 1

    # 5. Telegram Bülten Gönderimi (Eşik üstü haber yoksa sessiz kal)
    if not analysis.items:
        logger.info(
            "Eşik puanını (%d/10) geçen kayda değer haber bulunamadı; Telegram mesajı gönderilmeden kapanıyor.",
            mode_config.min_impact_score,
        )
        state_manager.mark_seen(state, (item.item_hash for item in candidates))
        state_manager.save(state)
        return 0

    bulletin_html = telegram.format_bulletin(analysis, analysis.items, active_mode)
    sent = await telegram.send_message(bulletin_html, parse_mode="HTML", disable_web_page_preview=True)
    if not sent:
        logger.error("Bülten Telegram'a gönderilemedi; haber hash'leri bir sonraki çalışma için işaretlenmedi.")
        state_manager.save(state)
        return 1

    # 6. Durum Kaydı
    added = state_manager.mark_seen(state, (item.item_hash for item in candidates))
    logger.info("%d haber bültenle gönderildi, %d yeni hash hafızaya eklendi.", len(analysis.items), added)
    state_manager.save(state)
    return 0


def main() -> int:
    """Senkron CLI giriş noktası."""
    try:
        return asyncio.run(run_pipeline())
    except KeyboardInterrupt:
        logger.info("Kullanıcı tarafından durduruldu.")
        return 130
    except Exception:
        logger.exception("Boru hattı beklenmeyen bir hatayla sonlandı.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
