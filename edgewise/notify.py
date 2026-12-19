"""Best-effort push notifications.

Posts a plain-text body to a webhook URL with the title in a ``Title`` header,
the format most self-hosted push services accept. Notification failures are
swallowed: an alert outage must never stop trading logic or settlement.
"""

from __future__ import annotations

import httpx


class Notifier:
    """Sends short alerts to an optional webhook.

    Args:
        url: Webhook URL. When None, every call is a no-op.
        timeout: Request timeout in seconds.
    """

    def __init__(self, url: str | None, timeout: float = 10.0) -> None:
        self.url = url
        self.timeout = timeout

    def send(self, title: str, body: str, tags: str = "") -> bool:
        """Post one alert.

        Args:
            title: Short headline.
            body: Message text.
            tags: Optional comma-separated tags.

        Returns:
            True if the webhook accepted the message.
        """
        if not self.url:
            return False
        headers = {"Title": title}
        if tags:
            headers["Tags"] = tags
        try:
            r = httpx.post(self.url, content=body.encode(), headers=headers, timeout=self.timeout)
            return r.is_success
        except httpx.HTTPError:
            return False
