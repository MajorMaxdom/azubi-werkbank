"""E-mail notifications over SMTP. Disabled unless ``smtp_host`` is configured.

Mails only name who did what and link to the page; answers and feedback never
leave the server this way.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

from fastapi import BackgroundTasks, Request

from app.config import Config

log = logging.getLogger(__name__)

SMTP_PASSWORD_ENV = "WERKBANK_SMTP_PASSWORD"
TIMEOUT_SECONDS = 15


class Mailer:
    def __init__(self, config: Config) -> None:
        self.config = config

    @property
    def enabled(self) -> bool:
        return bool(self.config.smtp_host and self.config.mail_from)

    def _password(self) -> str:
        if self.config.smtp_password_file is not None:
            return self.config.smtp_password_file.read_text(encoding="utf-8").strip()
        return os.environ.get(SMTP_PASSWORD_ENV, "")

    def send(self, to: str, subject: str, body: str) -> None:
        """Send one mail. Failures are logged, never raised to the request."""
        try:
            message = EmailMessage()
            message["From"] = self.config.mail_from
            message["To"] = to
            message["Subject"] = subject
            message.set_content(body)
            self.deliver(message)
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            log.error("mail.failed error=%s", type(exc).__name__)

    def deliver(self, message: EmailMessage) -> None:
        config = self.config
        context = ssl.create_default_context()
        if config.smtp_security == "tls":
            client = smtplib.SMTP_SSL(
                config.smtp_host, config.smtp_port, timeout=TIMEOUT_SECONDS, context=context
            )
        else:
            client = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=TIMEOUT_SECONDS)
        with client:
            if config.smtp_security == "starttls":
                client.starttls(context=context)
            if config.smtp_user:
                client.login(config.smtp_user, self._password())
            client.send_message(message)


def notify(
    request: Request,
    background: BackgroundTasks,
    usernames: list[str],
    kind: str,
    path: str,
    **details: str,
) -> int:
    """Queue the mail ``mail.<kind>`` for every given user who has an address.
    Returns the number of mails queued."""
    state = request.app.state
    if not state.mailer.enabled:
        return 0
    t = state.translator
    url = state.config.base_url.rstrip("/") + path
    queued = 0
    for username in dict.fromkeys(usernames):
        user = state.users.get(username)
        if user is None or not user.active or not user.email:
            continue
        subject = t(f"mail.{kind}.subject", **details)
        body = t(f"mail.{kind}.body", recipient=user.name, url=url, **details)
        background.add_task(state.mailer.send, user.email, subject, body)
        queued += 1
    return queued
