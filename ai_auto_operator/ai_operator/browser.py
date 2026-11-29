"""Chrome discovery and Playwright CDP lifecycle."""
import os
import socket
import subprocess
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


class BrowserManager:
    def __init__(self, profile_dir: Path, port: int = 9222, logger=None):
        self.profile_dir = Path(profile_dir).resolve()
        self.port = int(port)
        self.logger = logger or (lambda _message: None)
        self.process = None
        self.browser = None
        self.context = None
        self.page = None

    def _chrome_path(self):
        candidates = [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        raise RuntimeError("Google Chrome نصب‌شده پیدا نشد.")

    def _port_available(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            return sock.connect_ex(("127.0.0.1", self.port)) != 0

    def _wait_cdp(self, timeout=30):
        endpoint = f"http://127.0.0.1:{self.port}/json/version"
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            try:
                with urlopen(endpoint, timeout=1.5) as response:
                    if response.status == 200:
                        return
            except (OSError, URLError) as exc:
                last_error = exc
            if self.process and self.process.poll() is not None:
                raise RuntimeError("Chrome پیش از آماده‌شدن اتصال CDP بسته شد.")
            time.sleep(0.25)
        raise RuntimeError(f"اتصال Chrome آماده نشد: {last_error or 'timeout'}")

    def connect(self, playwright, url):
        if not self._port_available():
            raise RuntimeError(
                f"پورت CDP شماره {self.port} اشغال است. Chrome دیگری با پروفایل اپراتور باز است؛ "
                "ابتدا همان پنجره را ببند."
            )
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            self._chrome_path(),
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--start-maximized",
            url,
        ]
        self.process = subprocess.Popen(args, close_fds=True)
        self._wait_cdp()
        self.browser = playwright.chromium.connect_over_cdp(
            f"http://127.0.0.1:{self.port}", timeout=15000
        )
        if not self.browser.contexts:
            raise RuntimeError("Chrome متصل شد اما Browser Context در دسترس نیست.")
        self.context = self.browser.contexts[0]
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        return self.page

    def close(self):
        # This manager owns the dedicated Chrome process it created.
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        if self.process and self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass
        self.page = self.context = self.browser = self.process = None
