"""notify(msg): Telegram if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID are set, else print. Never raises."""
import json
import os
import urllib.request


def notify(msg: str) -> None:
    try:
        token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        if token and chat:
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                         data=json.dumps({"chat_id": chat, "text": msg}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).close()
        else:
            print(f"[alert] {msg}")
    except Exception as e:  # alerts must never break the bot
        try:
            print(f"[alert failed: {e}] {msg}")
        except Exception:
            pass
