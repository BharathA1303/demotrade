"""Keep OAuth callback query strings out of access logs."""

import logging
import re

# Every broker redirect lands on one of these paths with a code or token in the query.
_CALLBACK_QUERY = re.compile(r"(/(?:api/)?broker/(?:[\w-]+/)?callback)\?[^\s\"']*")


def redact_callback_query(text: str) -> str:
    return _CALLBACK_QUERY.sub(r"\1?[redacted]", text)


class CallbackQueryFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_callback_query(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_callback_query(a) if isinstance(a, str) else a for a in record.args
            )
        elif isinstance(record.args, dict):
            record.args = {
                k: redact_callback_query(v) if isinstance(v, str) else v
                for k, v in record.args.items()
            }
        return True


def install_callback_redaction() -> None:
    for name in ("uvicorn.access", "uvicorn.error", "gunicorn.access", "gunicorn.error"):
        target = logging.getLogger(name)
        if not any(isinstance(f, CallbackQueryFilter) for f in target.filters):
            target.addFilter(CallbackQueryFilter())
