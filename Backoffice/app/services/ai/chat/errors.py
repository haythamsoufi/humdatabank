"""Chat-layer exceptions shared by the WebSocket route and the chat services (moved from
``app.routes.ai_ws``; BE-7)."""


class QuotaExceededError(Exception):
    """Custom exception for API quota/rate limit errors."""

    def __init__(self, message, retry_delay=None):
        super().__init__(message)
        self.retry_delay = retry_delay
