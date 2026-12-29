"""Keep invite tokens out of the access log: whoever reads it could otherwise
take over an account that has not been activated yet."""

from __future__ import annotations

import logging
import re

_INVITE = re.compile(r"(/invite/)[^/?\s\"]+")


def mask_path(path: str) -> str:
    return _INVITE.sub(r"\1***", path)


class MaskInviteTokens(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(mask_path(a) if isinstance(a, str) else a for a in record.args)
        return True


def install() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, MaskInviteTokens) for f in logger.filters):
        logger.addFilter(MaskInviteTokens())
