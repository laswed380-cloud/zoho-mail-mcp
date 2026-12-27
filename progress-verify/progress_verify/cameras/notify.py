"""Sends alerts to a phone: Telegram, email, or a web address.

Sending happens in the background and is tried again when the internet is down."""

from __future__ import annotations

import json
import queue
import secrets
import smtplib
import ssl
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path

TELEGRAM = "https://api.telegram.org"
RETRY_AFTER = (10, 60, 300)  # seconds
PER_HOUR = 30  # alerts from one camera; more than this is a fault or a wrong rule


def _post(url: str, data: bytes, kind: str) -> bytes:
    request = urllib.request.Request(url, data=data, headers={"Content-Type": kind})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read(1_000_000)


def _form(fields: dict[str, str], picture: Path | None) -> tuple[bytes, str]:
    edge = secrets.token_hex(16)
    parts = [f'--{edge}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode() for name, value in fields.items()]
    if picture:
        parts.append(f'--{edge}\r\nContent-Disposition: form-data; name="photo"; filename="alert.jpg"\r\n'
                     "Content-Type: image/jpeg\r\n\r\n".encode() + picture.read_bytes() + b"\r\n")
    return b"".join(parts) + f"--{edge}--\r\n".encode(), f"multipart/form-data; boundary={edge}"


def telegram(settings: dict, text: str, picture: Path | None) -> None:
    token, chat = settings["telegram_token"], settings["telegram_chat"]
    # Telegram takes 1024 characters with a picture and 4096 without.
    body, kind = _form({"chat_id": chat, "caption" if picture else "text": text[: 1000 if picture else 4000]}, picture)
    _post(f"{TELEGRAM}/bot{token}/{'sendPhoto' if picture else 'sendMessage'}", body, kind)


def telegram_chats(token: str) -> list[tuple[str, str]]:
    """(chat number, name) of everyone who has written to the bot lately."""
    answer = json.loads(_post(f"{TELEGRAM}/bot{token}/getUpdates", b"{}", "application/json"))
    chats = {}
    for update in answer.get("result", []):
        chat = (update.get("message") or update.get("channel_post") or {}).get("chat") or {}
        if "id" in chat:
            chats[str(chat["id"])] = str(chat.get("title") or chat.get("first_name") or chat.get("username") or "")
    return sorted(chats.items())


def email(settings: dict, text: str, picture: Path | None) -> None:
    message = EmailMessage()
    message["Subject"] = text.splitlines()[0][:150]
    message["From"] = settings["email_user"]
    message["To"] = settings["email_to"]
    message.set_content(text)
    if picture:
        message.add_attachment(picture.read_bytes(), maintype="image", subtype="jpeg", filename="alert.jpg")
    port = int(settings.get("email_port") or 465)
    context = ssl.create_default_context()
    if port == 465:
        server = smtplib.SMTP_SSL(settings["email_host"], port, timeout=30, context=context)
    else:
        server = smtplib.SMTP(settings["email_host"], port, timeout=30)
    with server:
        if port != 465:
            server.starttls(context=context)
        server.login(settings["email_user"], settings["email_password"])
        server.send_message(message)


def webhook(settings: dict, text: str, picture: Path | None) -> None:
    _post(settings["webhook"], json.dumps({"text": text}).encode(), "application/json")


CHANNELS = {
    "Telegram": (telegram, ("telegram_token", "telegram_chat")),
    "Email": (email, ("email_host", "email_user", "email_password", "email_to")),
    "Web address": (webhook, ("webhook",)),
}


def chosen(settings: dict) -> list[str]:
    return [name for name, (_, needs) in CHANNELS.items() if all(settings.get(key) for key in needs)]


def why(error: Exception, settings: dict) -> str:
    """A reason fit for the screen, with no passwords or keys in it."""
    if isinstance(error, urllib.error.HTTPError):
        return f"refused ({error.code} {error.reason})"
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "the email user name or password was not accepted"
    text = str(getattr(error, "reason", error)) or type(error).__name__
    for key in ("telegram_token", "email_password", "webhook"):
        if settings.get(key):
            text = text.replace(settings[key], "***")
    return text[:200]


def deliver(settings: dict, text: str, picture: Path | None = None) -> str:
    """Send by every way that is set up; returns what happened in words."""
    ways = chosen(settings)
    if not ways:
        return "no phone alerts set up"
    said = []
    for name in ways:
        try:
            CHANNELS[name][0](settings, text, picture)
            said.append(f"{name}: sent")
        except Exception as exc:
            said.append(f"{name}: {why(exc, settings)}")
    return "; ".join(said)


class Sender:
    """A queue, so that a slow or missing internet connection never holds up a camera."""

    def __init__(self, settings: Callable[[], dict], done: Callable[[int, str], None], clock: Callable[[], float]):
        self.settings, self.done, self.clock = settings, done, clock
        self.queue: queue.Queue = queue.Queue(maxsize=200)
        self.sent: dict[str, list[float]] = {}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def send(self, event: int, camera: str, text: str, picture: Path | None) -> str:
        if not chosen(self.settings()):
            return ""
        recent = [t for t in self.sent.get(camera, []) if self.clock() - t < 3600]
        self.sent[camera] = recent
        if len(recent) >= PER_HOUR:
            self.done(event, "not sent: too many alerts from this camera this hour")
            return "limit"
        recent.append(self.clock())
        if len(recent) == PER_HOUR:
            text += "\n\nMany alerts from this camera. No more will be sent for an hour: see the screen."
        try:
            self.queue.put_nowait((event, text, picture))
        except queue.Full:
            self.done(event, "not sent: too many waiting")
        return "queued"

    def _work(self) -> None:
        while not self.stop.is_set():
            try:
                event, text, picture = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            settings = self.settings()
            waiting = list(chosen(settings))
            said: dict[str, str] = {}
            for pause in (0, *RETRY_AFTER):
                if self.stop.wait(pause):
                    break
                for name in list(waiting):
                    try:
                        CHANNELS[name][0](settings, text, picture if picture and picture.is_file() else None)
                        said[name] = "sent"
                        waiting.remove(name)
                    except Exception as exc:
                        said[name] = why(exc, settings)
                if not waiting:
                    break
            if event:
                try:
                    self.done(event, "; ".join(f"{name}: {result}" for name, result in said.items()))
                except Exception as exc:  # the program may be closing
                    print(f"Could not note that an alert was sent: {exc}")
            self.queue.task_done()

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=5)
