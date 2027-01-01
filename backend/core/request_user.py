"""The signed-in user of the current request, for code that looks up broker sessions.

Set by the auth dependencies. Tasks started during a request inherit it, background
workers never have it.
"""

from contextvars import ContextVar
from typing import Optional

current_user_id: ContextVar[Optional[str]] = ContextVar("current_user_id", default=None)
