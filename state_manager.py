"""Kalıcı bot durumunu (state.json) okuyan, güncelleyen ve temizleyen modül."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from config import DEFAULT_MODE, MAX_SEEN_HASHES, MODES, STATE_FILE

logger = logging.getLogger(__name__)

_TRACKING_PARAM_PREFIXES = ("utm_", "fbclid", "gclid", "mc_", "yclid", "ref")


def normalize_url(url: str) -> str:
    """İzleme parametrelerini temizleyerek kanonik bir URL üretir."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw.lower()
        clean_query = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if not any(k.lower().startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES)
        ]
        normalized = parsed._replace(
            scheme=parsed.scheme.lower(),
            netloc=parsed.netloc.lower(),
            path=parsed.path.rstrip("/") or "/",
            query=urlencode(clean_query, doseq=True),
            fragment="",
        )
        return urlunparse(normalized)
    except ValueError:
        return raw.lower()


def normalize_title(title: str) -> str:
    """Başlığı tekilleştirme karşılaştırması için sadeleştirir."""
    cleaned = re.sub(r"\s+", " ", (title or "").strip().lower())
    return re.sub(r"[^\w\sçğıöşü]", "", cleaned)


def compute_article_hash(title: str, link: str) -> str:
    """Haber kaydı için deterministik SHA-256 özeti üretir."""
    norm_link = normalize_url(link)
    key = norm_link if norm_link else normalize_title(title)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


@dataclass
class BotState:
    """Botun kalıcı durum modeli."""

    active_mode: str = DEFAULT_MODE
    seen_hashes: list[str] = field(default_factory=list)
    last_update_id: Optional[int] = None
    last_run_at: Optional[str] = None


class StateManager:
    """state.json dosyasını atomik olarak okur, doğrular ve en fazla N hash tutar."""

    def __init__(self, state_file: Path = STATE_FILE, max_hashes: int = MAX_SEEN_HASHES) -> None:
        self.state_file = Path(state_file)
        self.max_hashes = max(1, max_hashes)

    def load(self) -> BotState:
        """Diskten durum dosyasını okur; yoksa veya bozuksa varsayılan durum döner."""
        if not self.state_file.exists():
            logger.info("Durum dosyası bulunamadı (%s); varsayılan durum oluşturulacak.", self.state_file)
            return BotState()

        try:
            raw_text = self.state_file.read_text(encoding="utf-8")
            data = json.loads(raw_text)
            if not isinstance(data, dict):
                raise ValueError("state.json kök nesnesi sözlük (dict) olmalıdır.")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Durum dosyası okunamadı (%s), sıfırlanıyor: %s", self.state_file, exc)
            return BotState()

        active_mode = str(data.get("active_mode", DEFAULT_MODE)).strip().lower()
        if active_mode not in MODES:
            logger.warning("Geçersiz kayıtlı mod '%s'; '%s' moduna dönülüyor.", active_mode, DEFAULT_MODE)
            active_mode = DEFAULT_MODE

        raw_hashes = data.get("seen_hashes", [])
        deduped_hashes = self._dedupe_preserve_order(
            str(item).strip() for item in raw_hashes if isinstance(item, str) and item.strip()
        )
        trimmed_hashes = deduped_hashes[-self.max_hashes :]

        raw_update_id = data.get("last_update_id")
        last_update_id = raw_update_id if isinstance(raw_update_id, int) else None

        raw_last_run = data.get("last_run_at")
        last_run_at = str(raw_last_run) if isinstance(raw_last_run, str) and raw_last_run.strip() else None

        return BotState(
            active_mode=active_mode,
            seen_hashes=trimmed_hashes,
            last_update_id=last_update_id,
            last_run_at=last_run_at,
        )

    def save(self, state: BotState) -> None:
        """Durumu geçici dosya üzerinden atomik olarak state.json dosyasına yazar."""
        if state.active_mode not in MODES:
            state.active_mode = DEFAULT_MODE

        state.seen_hashes = self._dedupe_preserve_order(state.seen_hashes)[-self.max_hashes :]
        state.last_run_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        payload = {
            "active_mode": state.active_mode,
            "seen_hashes": state.seen_hashes,
            "last_update_id": state.last_update_id,
            "last_run_at": state.last_run_at,
        }

        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_file.with_name(f"{self.state_file.name}.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, self.state_file)
        logger.info(
            "Durum kaydedildi: mod=%s, hafızadaki_haber=%d, last_update_id=%s",
            state.active_mode,
            len(state.seen_hashes),
            state.last_update_id,
        )

    def is_seen(self, state: BotState, item_hash: str) -> bool:
        """Verilen haber özetinin daha önce işlenip işlenmediğini kontrol eder."""
        return item_hash in state.seen_hashes

    def mark_seen(self, state: BotState, hashes: Iterable[str]) -> int:
        """Yeni haber özetlerini kronolojik sırayı koruyarak ekler ve son N kaydı tutar."""
        existing = set(state.seen_hashes)
        added = 0
        for item_hash in hashes:
            clean_hash = (item_hash or "").strip()
            if clean_hash and clean_hash not in existing:
                state.seen_hashes.append(clean_hash)
                existing.add(clean_hash)
                added += 1

        if len(state.seen_hashes) > self.max_hashes:
            state.seen_hashes = state.seen_hashes[-self.max_hashes :]
        return added

    def set_mode(self, state: BotState, mode: str) -> bool:
        """Çalışma modunu doğrular ve günceller."""
        normalized = (mode or "").strip().lower()
        if normalized not in MODES:
            return False
        state.active_mode = normalized
        return True

    @staticmethod
    def _dedupe_preserve_order(items: Iterable[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                result.append(item)
        return result
