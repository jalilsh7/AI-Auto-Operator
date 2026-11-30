"""Attach to an already-running Chrome instance through its CDP endpoint."""
import socket
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


class BrowserManager:
    def __init__(self, profile_dir: Path, port: int = 9222, logger=None):
        # profile_dir is retained for compatibility with existing callers.
        self.profile_dir = Path(profile_dir).resolve()
        self.port = int(port)
        self.logger = logger or (lambda _message: None)
        self.browser = None
        self.context = None
        self.page = None
        self.owns_process = False

    def _cdp_available(self):
        endpoint = f"http://127.0.0.1:{self.port}/json/version"
        try:
            with urlopen(endpoint, timeout=1.5) as response:
                return response.status == 200
        except (OSError, URLError):
            return False

    def connect(self, playwright, url):
        # Never spawn another Chrome process. Attach only when the user's
        # already-open Chrome explicitly exposes a DevTools/CDP endpoint.
        if not self._cdp_available():
            raise RuntimeError(
                "به Chrome بازِ فعلی وصل نشدم؛ این مرورگر اتصال CDP روی پورت "
                f"{self.port} را فعال نکرده است. برای کنترل تب‌ها، Chrome باید از ابتدا "
                "با remote-debugging-port=9222 اجرا شده باشد. برنامه عمداً Chrome جدید "
                "باز نمی‌کند."
            )

        self.browser = playwright.chromium.connect_over_cdp(
            f"http://127.0.0.1:{self.port}", timeout=15000
        )
        if not self.browser.contexts:
            raise RuntimeError("به Chrome وصل شدم اما Browser Context در دسترس نیست.")

        self.context = self.browser.contexts[0]
        # Always open the requested conversation in a fresh tab, leaving all
        # existing tabs untouched.
        self.page = self.context.new_page()
        self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        return self.page

    def close(self):
        # This is a user-owned browser. Do not close its tabs, context, or
        # browser process when the operator stops.
        self.page = self.context = self.browser = None
