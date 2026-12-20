"""Telegram delivery through a bot you create with @BotFather.

The video is sent as a file ("document"): Telegram stores and delivers it byte for byte, so it arrives at
full quality. A bot may send files up to 50 MB through api.telegram.org (2000 MB through a self-hosted
Local Bot API server, set TELEGRAM_API_URL). The post text (titles, description, caption, hashtags,
source) follows as a separate message, ready to copy.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import requests

log = logging.getLogger(__name__)

API = "https://api.telegram.org"
TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024


class TelegramError(RuntimeError):
    pass


def _hint(desc: str, status: int) -> str:
    d = desc.lower()
    if status == 401 or "unauthorized" in d:
        return " Check TELEGRAM_BOT_TOKEN (copy it again from @BotFather)."
    if "chat not found" in d:
        return " Check TELEGRAM_CHAT_ID, and open your bot in Telegram and press Start once."
    if "blocked" in d:
        return " You blocked the bot: open it in Telegram and press Restart."
    if status == 413 or "too large" in d:
        return " The file is over the bot upload limit (telegram.max_upload_mb in config.yaml)."
    return ""


class Telegram:
    def __init__(self, cfg: dict, token: str, chat_id: str | None, base: str | None = None):
        self.c = cfg.get("telegram") or {}
        self.token, self.chat_id = token, chat_id
        self.base = (base or API).rstrip("/")

    @classmethod
    def from_env(cls, cfg: dict, need_chat: bool = True) -> "Telegram | None":
        token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
        chat = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
        if not token or (need_chat and not chat):
            return None
        return cls(cfg, token, chat or None, os.environ.get("TELEGRAM_API_URL"))

    def _safe(self, text: str) -> str:
        return str(text).replace(self.token, "<bot-token>")  # request errors quote the URL, which holds the token

    def call(self, method: str, data: dict | None = None, file: tuple[str, Path] | None = None,
             timeout: int = 60):
        """One Bot API call with retries for network errors, 5xx and 429 (flood control)."""
        url = f"{self.base}/bot{self.token}/{method}"
        for attempt in range(1, 5):
            try:
                if file:
                    field, path = file
                    with open(path, "rb") as f:
                        r = requests.post(url, data=data, files={field: (path.name, f)}, timeout=timeout)
                else:
                    r = requests.post(url, data=data, timeout=timeout)
            except requests.RequestException as e:
                if attempt == 4:
                    raise TelegramError(f"Telegram {method}: network error: {self._safe(e)}") from None
                log.warning("Telegram %s: network error (attempt %d), retrying", method, attempt)
                time.sleep(5 * attempt)
                continue
            try:
                body = r.json()
            except ValueError:
                body = {}
            if body.get("ok"):
                return body.get("result")
            desc = self._safe(body.get("description") or r.text[:200])
            if r.status_code == 429 and attempt < 4:
                wait = int((body.get("parameters") or {}).get("retry_after", 5)) + 1
                log.warning("Telegram asks to wait %d s before %s", wait, method)
                time.sleep(wait)
                continue
            if r.status_code >= 500 and attempt < 4:
                time.sleep(5 * attempt)
                continue
            raise TelegramError(f"Telegram {method} failed ({r.status_code}): {desc}.{_hint(desc, r.status_code)}")
        raise TelegramError(f"Telegram {method} failed after retries")

    # ── sending ────────────────────────────────────────────────────────────
    def send_text(self, text: str) -> None:
        text = text.strip()
        while text:
            chunk = text[:TEXT_LIMIT]
            if len(text) > TEXT_LIMIT and "\n" in chunk:
                chunk = chunk[: chunk.rfind("\n")]
            self.call("sendMessage", {"chat_id": self.chat_id, "text": chunk, "disable_web_page_preview": "true"})
            text = text[len(chunk):].strip()

    def send_video_file(self, path: Path, caption: str, video: dict | None = None) -> None:
        """As a document (default): the exact file. As a video: plays inside the chat."""
        caption = caption[:CAPTION_LIMIT]
        mb = path.stat().st_size / 1e6
        log.info("Telegram: sending %s (%.1f MB)", path.name, mb)
        if self.c.get("send_as", "document") == "video":
            data = {"chat_id": self.chat_id, "caption": caption, "supports_streaming": "true"}
            for k in ("width", "height", "duration"):
                if (video or {}).get(k):
                    data[k] = str(int(round(video[k])))
            self.call("sendVideo", data, ("video", path), timeout=900)
        else:
            data = {"chat_id": self.chat_id, "caption": caption, "disable_content_type_detection": "true"}
            self.call("sendDocument", data, ("document", path), timeout=900)

    def send_delivery(self, info: dict, video_file: Path) -> None:
        self.send_video_file(video_file, f"🙏 {info.get('title', '')}\n{info.get('date', '')}", info.get("video"))
        self.send_text(info.get("post_text") or "\n".join(
            x for x in (info.get("title"), info.get("youtube_title"), info.get("caption"),
                        " ".join("#" + str(h).lstrip("#") for h in info.get("hashtags", [])),
                        f"स्रोत: {info.get('source', '')}") if x))
        log.info("Telegram: video and post text sent")


def find_private_chats(updates: list[dict]) -> list[dict]:
    """Private chats that wrote to the bot, newest last: [{"id", "name", "username"}]."""
    chats: dict[int, dict] = {}
    for u in updates:
        msg = u.get("message") or u.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private" and "id" in chat:
            name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
            chats.pop(chat["id"], None)
            chats[chat["id"]] = {"id": chat["id"], "name": name, "username": chat.get("username")}
    return list(chats.values())


def setup(cfg: dict) -> int:
    """Checks the bot token, finds your chat id (after you press Start in the bot) and sends a test message."""
    from .config import set_env_value

    tg = Telegram.from_env(cfg, need_chat=False)
    if tg is None:
        log.error("TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather in Telegram, then put the token "
                  "in .env as TELEGRAM_BOT_TOKEN=... and run this again.")
        return 2
    me = tg.call("getMe")
    link = f"https://t.me/{me.get('username')}"
    log.info("Bot token works: %s (@%s)", me.get("first_name"), me.get("username"))
    if not tg.chat_id:
        chats = find_private_chats(tg.call("getUpdates", {"allowed_updates": '["message"]'}) or [])
        if not chats:
            log.error("No message to the bot yet. Open %s in Telegram, press Start (or send any message), "
                      "then run this command again.", link)
            return 2
        chat = chats[-1]
        if len(chats) > 1:
            log.warning("Several people wrote to the bot; using the latest: %s", chat["name"])
        tg.chat_id = str(chat["id"])
        set_env_value("TELEGRAM_CHAT_ID", tg.chat_id)
        log.info("Your chat: %s (id %s), saved to .env as TELEGRAM_CHAT_ID", chat["name"], tg.chat_id)
    tg.send_text(f"✅ {cfg['channel'].get('name', '')}: Telegram is connected. Daily videos will arrive here.")
    log.info("Test message sent. Check Telegram.")
    return 0
