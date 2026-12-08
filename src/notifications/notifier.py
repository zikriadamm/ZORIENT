from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Tuple

import requests

from config.settings import AppSettings
from src.data.storage import SQLiteStorage
from src.screener.engine import ScreenerSignalRow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NotificationResult:
    dispatched: bool
    channel: str
    skipped_reason: Optional[str] = None


class AlertNotifier:
    """Sends Telegram alerts with persistent SQLite per-pair/timeframe anti-spam cooldown."""

    def __init__(self, settings: AppSettings, storage: SQLiteStorage) -> None:
        self.settings = settings
        self.storage = storage

    @property
    def telegram_configured(self) -> bool:
        return bool(self.settings.telegram_bot_token and self.settings.telegram_chat_id)

    def format_signal_message(self, row: ScreenerSignalRow, tz_label: str = "WITA") -> str:
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        sl_str = f"{row.suggested_sl}" if row.suggested_sl is not None else "-"
        tp_str = f"{row.suggested_tp}" if row.suggested_tp is not None else "-"
        return (
            f"📊 *FOREX SIGNAL ALERT* ({tz_label})\n"
            f"• *Pair:* `{row.symbol}` ({row.timeframe})\n"
            f"• *Verdict:* *{row.verdict}* (Score: `{row.score}`)\n"
            f"• *Harga:* `{row.last_price}` | *Spread:* `{row.spread_pips} pips`\n"
            f"• *Sesi:* `{row.session}` | *Regime:* `{row.regime}`\n"
            f"• *HTF Bias:* `{row.htf_bias}` | *Zone:* `{row.smc_zone}`\n"
            f"• *Ref SL/TP:* SL `{sl_str}` / TP `{tp_str}`\n"
            f"• *Alasan:* {row.reason}\n"
            f"_Read-only analysis • {now_str}_"
        )

    def send_telegram_text(self, text: str, timeout: int = 8) -> Tuple[bool, str]:
        if not self.telegram_configured:
            return False, "TELEGRAM_BOT_TOKEN atau TELEGRAM_CHAT_ID belum diisi."
        url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        try:
            resp = requests.post(
                url,
                json={
                    "chat_id": self.settings.telegram_chat_id,
                    "text": text,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                },
                timeout=timeout,
            )
            if resp.status_code == 200:
                return True, "Pesan Telegram terkirim."
            return False, f"Telegram API HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as exc:
            logger.warning("Telegram send failed: %s", exc)
            return False, f"Gagal mengirim ke Telegram: {exc}"

    def notify_signal_if_ready(
        self, row: ScreenerSignalRow, tz_label: str = "WITA", min_abs_score: int = 60
    ) -> NotificationResult:
        if row.verdict.startswith("CAUTION") or abs(row.score) < min_abs_score:
            return NotificationResult(False, "telegram", "Skor belum memenuhi ambang batas atau sedang CAUTION.")

        alert_key = f"{row.symbol}_{row.timeframe}_{row.verdict}"
        cooldown = max(30, int(self.settings.alert_cooldown_seconds))
        if not self.storage.can_send_alert(alert_key, cooldown):
            return NotificationResult(False, "telegram", f"Masih dalam masa cooldown ({cooldown}s).")

        msg = self.format_signal_message(row, tz_label=tz_label)
        if not self.telegram_configured:
            # Still record dashboard cooldown so audio/visual alerts don't fire every refresh tick
            self.storage.record_alert_sent(alert_key, msg)
            return NotificationResult(True, "dashboard", None)

        ok, detail = self.send_telegram_text(msg)
        if ok:
            self.storage.record_alert_sent(alert_key, msg)
            return NotificationResult(True, "telegram", None)
        return NotificationResult(False, "telegram", detail)
