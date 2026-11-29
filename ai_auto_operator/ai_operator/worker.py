import json
import hashlib
import threading
import time
import re
import subprocess
import shutil
import os
import traceback
from pathlib import Path
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

STATE_FILE = Path("operator_state.json")

RATE_LIMIT_PATTERNS = [
    "you've reached your limit", "you have reached your limit",
    "message limit", "try again later", "too many requests",
    "usage limit", "limit reached", "محدودیت استفاده",
    "به محدودیت", "بعداً دوباره", "بعدا دوباره",
]
NETWORK_PATTERNS = [
    "network error", "connection lost", "connection error",
    "something went wrong", "مشکل در اتصال", "خطای شبکه",
    "اتصال قطع", "مشکلی پیش آمد",
]
AUTH_PATTERNS = [
    "session expired", "your session has expired", "نشست شما منقضی",
]
HUMAN_CHECK_PATTERNS = [
    "verify you are human", "captcha", "security check",
    "تأیید کنید انسان هستید", "تایید کنید انسان هستید",
]

class OperatorWorker(threading.Thread):
    def __init__(self, mission, done_phrase, max_turns, interval_seconds, logger,
                 resume=True, max_retries=3, conversation_url="https://chatgpt.com/"):
        super().__init__(daemon=True)
        self.mission = mission
        self.done_phrase = done_phrase
        self.max_turns = max_turns
        self.interval_seconds = interval_seconds
        self.logger = logger
        self.resume = resume
        self.max_retries = max_retries
        self.conversation_url = conversation_url
        self._stop_event = threading.Event()
        self._page = None
        self._confirm_event = threading.Event()
        self.mission_hash = hashlib.sha256(mission.encode("utf-8")).hexdigest()

    def stop(self):
        self._stop_event.set()

    def confirm_page(self):
        self._confirm_event.set()

    def log(self, text):
        self.logger(text)

    def _load_state(self):
        if not self.resume or not STATE_FILE.exists():
            return None
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if state.get("mission_hash") == self.mission_hash:
                return state
        except Exception as exc:
            self.log(f"فایل وضعیت قابل خواندن نبود؛ اجرای تازه آغاز می‌شود: {exc}")
        return None

    def _save_state(self, **updates):
        state = {}
        if STATE_FILE.exists():
            try:
                state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            except Exception:
                state = {}
        state.update(updates)
        state.update({
            "mission_hash": self.mission_hash,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)

    def _body_text(self, page):
        try:
            return page.locator("body").inner_text(timeout=4000).lower()
        except Exception:
            return ""

    def _detect_blocker(self, page):
        text = self._body_text(page)
        url = page.url.lower()
        if any(p in text for p in HUMAN_CHECK_PATTERNS):
            return "human_check", "تأیید امنیتی/CAPTCHA دیده شد؛ اقدام دستی لازم است."
        if any(p in text for p in RATE_LIMIT_PATTERNS):
            return "rate_limit", "احتمالاً محدودیت مصرف یا سقف پیام حساب فعال شده؛ بعداً دستی بررسی کن."
        if any(part in url for part in ("/auth/", "/login", "auth.openai.com")) or any(p in text for p in AUTH_PATTERNS):
            return "login", "نشست ورود معتبر نیست؛ در مرورگر وارد حساب شو."
        if any(p in text for p in NETWORK_PATTERNS):
            return "network", "پیام خطای شبکه یا خطای موقت صفحه شناسایی شد."
        return None, None

    def _find_composer(self, page):
        selectors = [
            "#prompt-textarea",
            'div[contenteditable="true"][data-testid="composer"]',
            'div[contenteditable="true"]',
            "textarea",
        ]
        for selector in selectors:
            loc = page.locator(selector)
            try:
                for i in range(loc.count() - 1, -1, -1):
                    item = loc.nth(i)
                    if item.is_visible() and item.is_enabled():
                        return item
            except Exception:
                pass
        return None

    def _assistant_messages(self, page):
        """Read only assistant-authored content; never treat the user's prompt as an answer."""
        try:
            data = page.evaluate("""() => {
                const clean = value => (value || '').replace(/\\u00a0/g, ' ').trim();
                const direct = [...document.querySelectorAll(
                    '[data-message-author-role="assistant"], [data-message-author-role="assistant" i]'
                )];
                const messages = direct.map(node => clean(node.innerText || node.textContent)).filter(Boolean);
                if (messages.length) return {count: messages.length, text: messages[messages.length - 1]};
                const turns = [...document.querySelectorAll('[data-testid^="conversation-turn-"], [data-testid*="conversation-turn"]')];
                const nested = [];
                for (const turn of turns) {
                    const node = turn.querySelector('[data-message-author-role="assistant"], [data-message-author-role="assistant" i]');
                    if (node) {
                        const value = clean(node.innerText || node.textContent);
                        if (value) nested.push(value);
                    }
                }
                return nested.length
                    ? {count: nested.length, text: nested[nested.length - 1]}
                    : {count: 0, text: ''};
            }""")
            if data and data.get("text"):
                return int(data.get("count") or 1), data["text"]
        except Exception as exc:
            self.log(f"خواندن پیام دستیار از DOM ناموفق بود: {exc}")
        # ChatGPT occasionally removes role/testid attributes from its rendered
        # conversation. Markdown/prose containers are a safer fallback than the
        # entire main element, which also contains the user's prompt.
        for selector in ('[data-message-author-role="assistant"] .markdown',
                         '[data-message-author-role="assistant"]',
                         '[data-testid*="assistant"] .markdown',
                         'main .markdown', 'main [class*="markdown"]',
                         'main [class*="prose"]'):
            try:
                loc = page.locator(selector)
                visible_texts = []
                for i in range(loc.count()):
                    item = loc.nth(i)
                    if item.is_visible():
                        value = item.inner_text(timeout=1500).strip()
                        if value and (not visible_texts or value != visible_texts[-1]):
                            visible_texts.append(value)
                if visible_texts:
                    return len(visible_texts), visible_texts[-1]
            except Exception:
                continue
        return 0, ""

    def _live_answer_text(self, page):
        """Best-effort live snapshot of the latest rendered assistant markdown."""
        try:
            return page.evaluate("""() => {
                const visible = el => !!(el && (el.getClientRects().length || el.offsetHeight));
                const clean = el => (el.innerText || el.textContent || '').replace(/\\u00a0/g, ' ').trim();
                const selectors = [
                    '[data-message-author-role="assistant"] .markdown',
                    '[data-message-author-role="assistant"]',
                    'main .markdown',
                    'main [class*="markdown"]',
                    'main [class*="prose"]'
                ];
                for (const selector of selectors) {
                    const nodes = [...document.querySelectorAll(selector)].filter(visible);
                    for (let i = nodes.length - 1; i >= 0; i--) {
                        const text = clean(nodes[i]);
                        if (text) return text;
                    }
                }
                // Newer ChatGPT layouts may render the conversation without the
                // historical message-role/markdown attributes. Keep the live
                // preview useful by falling back to the visible conversation
                // region. This is display-only; completion detection still uses
                // _assistant_messages and must not treat this transcript as proof.
                const main = document.querySelector('main');
                if (main && visible(main)) {
                    let text = clean(main);
                    text = text.replace(/\\n?ChatGPT can make mistakes\\. Check important info\\.?[\\s\\S]*$/i, '').trim();
                    if (text) return text.slice(-12000);
                }
                return '';
            }""") or ""
        except Exception:
            return ""

    def _message_dom_diagnostics(self, page):
        try:
            return page.evaluate("""() => {
                const selectors = [
                    '[data-message-author-role="assistant"]',
                    '[data-testid^="conversation-turn-"]',
                    '[data-testid*="conversation-turn"]',
                    'main article',
                    'main',
                    '[data-message-id]',
                    'main .markdown',
                    'main [class*="markdown"]',
                    'main [class*="prose"]'
                ];
                const counts = {};
                for (const s of selectors) counts[s] = document.querySelectorAll(s).length;
                const main = document.querySelector('main');
                const sample = (main ? main.innerText : document.body.innerText || '')
                    .trim().slice(-1800);
                const markers = [...document.querySelectorAll('main [data-testid], main [data-message-author-role]')]
                    .slice(-20).map(e => ({
                        tag: e.tagName,
                        testid: e.getAttribute('data-testid'),
                        role: e.getAttribute('data-message-author-role'),
                        text: (e.innerText || '').trim().slice(0, 100)
                    }));
                return {counts, sample, markers};
            }""")
        except Exception as exc:
            return {"diagnostic_error": str(exc)}

    def _is_generating(self, page):
        selectors = [
            '[data-testid="stop-button"]',
            'button[aria-label*="Stop"]',
            'button[aria-label*="توقف"]',
        ]
        for selector in selectors:
            try:
                loc = page.locator(selector)
                for i in range(loc.count()):
                    if loc.nth(i).is_visible():
                        return True
            except Exception:
                pass
        # Avoid broad text matching across every button: unrelated or stale
        # controls can contain "Stop". Only the dedicated stop-generation
        # control above is treated as an active generation signal.
        return False

    def _user_message_snapshot(self, page):
        """Return visible user-authored message count and latest exact text."""
        try:
            data = page.evaluate("""() => {
                const nodes = [...document.querySelectorAll(
                    '[data-message-author-role="user"], [data-message-author-role="user" i]'
                )];
                const values = nodes.map(node => (node.innerText || node.textContent || '')
                    .replace(/\\u00a0/g, ' ').trim()).filter(Boolean);
                return {count: values.length, last: values.length ? values[values.length - 1] : ''};
            }""")
            return int((data or {}).get("count") or 0), (data or {}).get("last") or ""
        except Exception:
            return 0, ""

    def _send(self, page, text):
        composer = self._find_composer(page)
        if composer is None:
            raise RuntimeError("کادر نوشتن پیام پیدا نشد؛ مکالمه ChatGPT را باز کن.")

        before_count, _ = self._user_message_snapshot(page)
        composer.click()
        composer.fill(text)
        sent = False
        for selector in ['button[data-testid="send-button"]', 'button[aria-label*="Send"]',
                         'button[aria-label*="ارسال"]']:
            try:
                loc = page.locator(selector)
                for i in range(loc.count() - 1, -1, -1):
                    button = loc.nth(i)
                    if button.is_visible() and button.is_enabled():
                        button.click(timeout=5000)
                        sent = True
                        break
            except Exception:
                continue
            if sent:
                break
        if not sent:
            composer.press("Enter")

        # A stale Stop button is NOT proof that this message was sent.
        # Require a newly-added user bubble with the exact submitted text.
        expected = " ".join((text or "").split())
        deadline = time.time() + 25
        while time.time() < deadline and not self._stop_event.is_set():
            try:
                current = self._find_composer(page)
                if current is not None:
                    try:
                        value = current.input_value(timeout=700)
                    except Exception:
                        value = current.inner_text(timeout=700)
                else:
                    value = "pending"
                after_count, latest_user_text = self._user_message_snapshot(page)
                actual = " ".join((latest_user_text or "").split())
                if after_count > before_count and actual == expected and not (value or "").strip():
                    self.log("ارسال پیام تأیید شد؛ حباب کاربر با متن دقیق در مکالمه ثبت شده است.")
                    return True
            except Exception:
                pass
            time.sleep(0.5)

        raise RuntimeError(
            "ارسال پیام تأیید نشد؛ حباب کاربر با متن دقیق در مکالمه دیده نشد. "
            "دکمه توقف تولید به‌تنهایی تأیید ارسال نیست؛ برای جلوگیری از ارسال تکراری اجرا متوقف شد."
        )

    def _is_context_full(self, page):
        text = self._body_text(page)
        return "context window full" in text and ("automatic summary" in text or "new chat" in text)

    def _handle_context_full(self, page):
        old_url = page.url
        _, old_text = self._assistant_messages(page)
        if "context window full" not in self._body_text(page):
            return False, "پیام پر شدن Context تأیید نشد."
        try:
            btn = page.get_by_role("button", name=re.compile(r"^New chat$", re.I))
            target = None
            for i in range(btn.count()):
                candidate = btn.nth(i)
                if candidate.is_visible() and candidate.is_enabled():
                    target = candidate
                    break
            if target is None:
                return False, "دکمه New chat پیدا نشد."
            self.log("Context window full شناسایی شد؛ New chat کلیک می‌شود.")
            target.click(timeout=10000)
        except Exception as exc:
            return False, f"کلیک New chat ناموفق بود: {exc}"

        deadline = time.time() + 180
        changed = False
        while time.time() < deadline and not self._stop_event.is_set():
            try:
                page.wait_for_load_state("domcontentloaded", timeout=1500)
            except Exception:
                pass
            try:
                if page.url != old_url or ("context window full" not in self._body_text(page) and self._find_composer(page) is not None):
                    changed = True
                    break
            except Exception:
                pass
            time.sleep(2)
        if self._stop_event.is_set():
            return False, "توقف دستی هنگام انتقال."
        if not changed:
            return False, "صفحه جدید تأیید نشد؛ توقف ایمن."

        self.log("صفحه جدید باز شد؛ منتظر خلاصه خودکار می‌مانم.")
        deadline = time.time() + 180
        last_summary = ""
        stable_since = None
        while time.time() < deadline and not self._stop_event.is_set():
            kind, msg = self._detect_blocker(page)
            if kind:
                return False, msg
            _, summary = self._assistant_messages(page)
            summary = summary.strip()
            if summary and summary != old_text:
                if summary != last_summary:
                    last_summary = summary
                    stable_since = time.time()
                elif stable_since and time.time() - stable_since >= 8 and not self._is_generating(page):
                    if self._find_composer(page) is not None:
                        self._save_state(context_transfer="verified", conversation_url=page.url, last_answer=summary[-12000:])
                        self.log("خلاصه انتقال‌یافته تأیید شد؛ آماده ادامه.")
                        return True, "خلاصه انتقال‌یافته تأیید شد."
            time.sleep(2)
        return False, "خلاصه در گفت‌وگوی جدید تأیید نشد؛ توقف ایمن."

    def _wait_until_idle(self, page, previous_count, previous_text="", timeout=900, allow_existing=False):
        """
        Poll the latest assistant message every two seconds.
        A new assistant turn is identified by message-count growth OR changed
        assistant text. Completion is based only on assistant-authored text,
        not the live transcript fallback (which may include the user's prompt).
        """
        self.log("__LIVE_CLEAR__")
        self.log("هر ۲ ثانیه وضعیت پاسخ ChatGPT بررسی می‌شود...")
        deadline = time.time() + timeout
        wait_started_at = time.time()
        last_text = ""
        stable_since = None
        idle_since = None
        last_diagnostic = 0
        last_live_text = None
        last_live_emit = 0
        new_answer_seen = False

        while time.time() < deadline and not self._stop_event.is_set():
            if self._is_context_full(page):
                return {"status": "context_full", "message": "Context window full", "text": ""}
            kind, message = self._detect_blocker(page)
            if kind:
                return {"status": kind, "message": message, "text": ""}

            now = time.time()
            generating = self._is_generating(page)
            count, assistant_text = self._assistant_messages(page)
            assistant_text = (assistant_text or "").strip()
            live_text = self._live_answer_text(page)

            # Count growth catches a newly-added assistant bubble even when
            # its text happens to match the previous answer. Text comparison
            # catches streaming edits within an existing assistant node.
            count_advanced = count > int(previous_count or 0)
            text_changed = bool(assistant_text) and (
                not previous_text or assistant_text != previous_text.strip()
            )
            if assistant_text and (count_advanced or text_changed or allow_existing):
                new_answer_seen = True

            if live_text and live_text != last_live_text and now - last_live_emit >= 0.35:
                self.log("__LIVE_TEXT__" + live_text)
                last_live_text = live_text
                last_live_emit = now

            if assistant_text and new_answer_seen:
                if assistant_text != last_text:
                    last_text = assistant_text
                    stable_since = now
                if generating:
                    idle_since = None
                elif idle_since is None:
                    idle_since = now

                # The answer is complete when the assistant bubble is new,
                # its text has stopped changing, and ChatGPT's dedicated
                # generation control is no longer active.
                if (not generating and stable_since is not None and idle_since is not None
                        and now - stable_since >= 8 and now - idle_since >= 8):
                    return {
                        "status": "completed",
                        "message": "پیام جدید دستیار شناسایی شد؛ متن ۸ ثانیه ثابت و تولید غیرفعال است.",
                        "text": assistant_text,
                    }
            else:
                if generating:
                    idle_since = None
                elif idle_since is None:
                    idle_since = now

            if now - last_diagnostic >= 15:
                self.log(
                    f"وضعیت تشخیصی | generating={generating} | assistant_messages={count} | "
                    f"assistant_chars={len(assistant_text)} | live_chars={len(live_text)} | "
                    f"count_advanced={count_advanced} | text_changed={text_changed} | "
                    f"new_answer_seen={new_answer_seen} | "
                    f"stable_seconds={int(now - stable_since) if stable_since else 0}"
                )
                last_diagnostic = now

            if not new_answer_seen and now - wait_started_at >= 180:
                return {
                    "status": "no_response",
                    "message": "در ۱۸۰ ثانیه اخیر پیام جدیدی از دستیار شناسایی نشد؛ برای جلوگیری از ارسال تکراری، اجرا متوقف شد.",
                    "text": "",
                }

            if new_answer_seen and generating and stable_since is not None and now - stable_since >= 240:
                return {
                    "status": "generation_stuck",
                    "message": "متن پاسخ ۲۴۰ ثانیه ثابت مانده اما کنترل تولید هنوز فعال است؛ اجرا برای بررسی متوقف شد.",
                    "text": "",
                }

            time.sleep(2)

        if self._stop_event.is_set():
            return {"status": "stopped", "message": "توقف دستی", "text": ""}
        return {
            "status": "timeout",
            "message": "پایان پاسخ قابل تأیید نشد؛ اجرا متوقف شد.",
            "text": "",
        }

    def _retry_network(self, page):
        for attempt in range(1, self.max_retries + 1):
            if self._stop_event.is_set():
                return False
            self.log(f"خطای موقت؛ تلاش مجدد {attempt} از {self.max_retries}...")
            try:
                page.reload(wait_until="domcontentloaded", timeout=45000)
                time.sleep(min(5 * attempt, 15))
                kind, _ = self._detect_blocker(page)
                if kind is None:
                    return True
                if kind in ("rate_limit", "human_check", "login"):
                    return False
            except Exception as exc:
                self.log(f"تلاش مجدد ناموفق بود: {exc}")
            time.sleep(3)
        return False

    def run(self):
        try:
            prior = self._load_state()
            turn = int(prior.get("turn", 0)) if prior else 0
            with sync_playwright() as p:
                self.log("Chrome معمولی، بدون حالت اجرای خودکار مستقیم، باز می‌شود...")
                chrome_candidates = [
                    os.path.join(os.environ.get("PROGRAMFILES", r"C:\\Program Files"), "Google", "Chrome", "Application", "chrome.exe"),
                    os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\\Program Files (x86)"), "Google", "Chrome", "Application", "chrome.exe"),
                    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
                ]
                chrome_exe = next((x for x in chrome_candidates if os.path.isfile(x)), None)
                if not chrome_exe:
                    raise RuntimeError("Google Chrome نصب‌شده پیدا نشد.")
                profile_dir = str(Path("operator_chrome_profile").resolve())
                port = "9222"
                subprocess.Popen([chrome_exe, "--remote-debugging-port="+port, "--user-data-dir="+profile_dir, "--start-maximized", self.conversation_url], close_fds=True)
                time.sleep(3)
                browser = p.chromium.connect_over_cdp("http://127.0.0.1:"+port)
                context = browser.contexts[0]
                page = context.pages[0] if context.pages else context.new_page()
                self._page = page
                self.log("لینک واردشده در Chrome باز شد. اگر لازم است وارد حساب شو و تأیید امنیتی را دستی انجام بده.")
                self.log("منتظر آماده‌شدن صفحه گفت‌وگو و کادر پیام هستم...")
                ready_notified = False
                confirmed = False
                wait_deadline = time.time() + 1800
                while time.time() < wait_deadline and not self._stop_event.is_set():
                    try:
                        is_chat_url = "/c/" in page.url or "/g/" in page.url
                        if is_chat_url and self._find_composer(page) is not None and not ready_notified:
                            self.log("__PAGE_READY__")
                            ready_notified = True
                    except Exception:
                        pass
                    if self._confirm_event.is_set():
                        confirmed = True
                        break
                    time.sleep(1)
                if self._stop_event.is_set():
                    return
                if not confirmed:
                    self.log("تأیید دستی تا ۳۰ دقیقه انجام نشد؛ اجرا متوقف شد.")
                    self._save_state(status="paused", error="Manual page confirmation timed out")
                    return
                if self._find_composer(page) is None:
                    self.log("کادر پیام در صفحه انتخاب‌شده پیدا نشد؛ صفحه را بررسی و دوباره اجرا کن.")
                    self._save_state(status="paused", error="Composer not found after confirmation")
                    return
                self.log("صفحه موردنظر تأیید شد؛ مأموریت اجرا می‌شود.")
                kind, message = self._detect_blocker(page)
                if kind and kind != "login":
                    self.log(message)
                    self._save_state(status="paused", error=message)
                    while not self._stop_event.is_set():
                        time.sleep(1)
                    context.close()
                    return

                resume_result = None
                same_run = bool(prior and prior.get("conversation_url") == page.url
                                and prior.get("status") in ("running", "paused"))
                if same_run:
                    phase = prior.get("phase", "unknown")
                    self.log(f"وضعیت قبلی پیدا شد؛ مرحله ثبت‌شده: {turn} | فاز={phase}.")
                    count, current_text = self._assistant_messages(page)
                    if phase == "between_turns":
                        saved_answer = (prior.get("last_answer") or "").strip()
                        if saved_answer:
                            self.log("پاسخ واقعی مرحله قبل بازیابی شد؛ ادامه از فاصله بین مراحل.")
                            resume_result = {"status": "completed", "text": saved_answer,
                                             "message": "پاسخ مرحله قبل بازیابی شد."}
                        else:
                            resume_result = {"status": "unreadable", "text": "",
                                             "message": "پاسخ ذخیره‌شده خالی است؛ مرحله تکمیل‌شده محسوب نمی‌شود."}
                    else:
                        self.log("اجرای قبلی هنگام انتظار برای پاسخ متوقف شده؛ متن واقعی مکالمه بررسی می‌شود.")
                        generating_now = self._is_generating(page)
                        saved_previous = (prior.get("last_answer") or "").strip()
                        recoverable_answer = bool(current_text.strip() and current_text.strip() != saved_previous)
                        if generating_now:
                            self.log("ChatGPT هنوز در حال تولید پاسخ است؛ فقط منتظر پایان تولید می‌مانم.")
                            resume_result = self._wait_until_idle(
                                page, max(0, count - 1) if current_text else count, "",
                            )
                        elif recoverable_answer:
                            self.log("پاسخ جدید نسبت به وضعیت ذخیره‌شده پیدا شد؛ ثابت‌ماندن آن را بررسی می‌کنم.")
                            resume_result = self._wait_until_idle(
                                page, max(0, count - 1), saved_previous, allow_existing=True
                            )
                        else:
                            resume_result = {
                                "status": "unreadable", "text": "",
                                "message": "پس از اجرای مجدد، پاسخ جدید قابل تشخیص نیست؛ برای جلوگیری از ارسال تکراری یا اعلام پایان اشتباه، اجرا متوقف شد."
                            }
                        if resume_result.get("status") != "completed":
                            self.log(resume_result.get("message", "پاسخ هنوز قابل تأیید نیست."))
                else:
                    turn = 0
                    self._save_state(turn=0, conversation_url=page.url, status="ready",
                                     phase="ready", mission_preview=self.mission[:300], last_answer="")
                if turn == 0:
                    initial = self.mission
                    count, previous_text = self._assistant_messages(page)
                    self._send(page, initial)
                    self._save_state(turn=1, conversation_url=page.url, status="running",
                                     phase="waiting_for_answer", last_answer="")
                    result = self._wait_until_idle(page, count, previous_text)
                    turn = 1
                elif resume_result is not None:
                    result = resume_result
                else:
                    # An empty/missing saved answer is not a completed turn.
                    saved_answer = (prior.get("last_answer") or "").strip() if prior else ""
                    if saved_answer:
                        result = {"status": "completed", "text": saved_answer,
                                  "message": "پاسخ ذخیره‌شده بازیابی شد"}
                    else:
                        result = {"status": "unreadable", "text": "",
                                  "message": "پاسخ مرحله قبلی قابل خواندن نیست؛ مرحله تکمیل‌شده محسوب نمی‌شود."}

                while not self._stop_event.is_set():
                    if result["status"] == "context_full":
                        ok, detail = self._handle_context_full(page)
                        if not ok:
                            self.log(detail)
                            self._save_state(status="paused", context_transfer="failed", turn=turn, conversation_url=page.url)
                            break
                        _, summary_text = self._assistant_messages(page)
                        result = {"status": "completed", "text": summary_text, "message": detail}
                        continue
                    if result["status"] == "network":
                        if self._retry_network(page):
                            count, previous_text = self._assistant_messages(page)
                            result = self._wait_until_idle(page, max(0, count - 1), previous_text)
                            continue
                        self.log("بازیابی شبکه موفق نبود؛ توقف ایمن.")
                        break
                    if result["status"] != "completed":
                        self.log(result["message"])
                        break

                    answer = result["text"]
                    self._save_state(turn=turn, conversation_url=page.url, status="paused",
                                     phase="between_turns", last_answer=answer[-12000:])
                    self.log(f"مرحله {turn} تمام شد.")
                    if turn >= self.max_turns:
                        self.log("به سقف مراحل این اجرا رسیدیم؛ وضعیت ذخیره شد.")
                        break

                    for remaining in range(self.interval_seconds, 0, -1):
                        if self._stop_event.is_set():
                            break
                        if remaining % 30 == 0 or remaining <= 10:
                            self.log(f"تا درخواست ادامه: {remaining} ثانیه")
                        time.sleep(1)
                    if self._stop_event.is_set():
                        break

                    count, previous_text = self._assistant_messages(page)
                    self._send(page, "ادامه بده")
                    turn += 1
                    self._save_state(turn=turn, conversation_url=page.url, status="running",
                                     phase="waiting_for_answer", last_answer=answer[-12000:])
                    result = self._wait_until_idle(page, count, previous_text)

                if self._stop_event.is_set():
                    self._save_state(status="paused", turn=turn, conversation_url=page.url)
                    self.log("توقف دستی ثبت شد؛ وضعیت برای اجرای بعدی ذخیره شد.")
                self.log("مرورگر برای بررسی دستی باز می‌ماند. با بستن برنامه، پنجره مرورگر نیز بسته می‌شود.")
                while not self._stop_event.is_set():
                    time.sleep(1)
                context.close()
        except Exception as exc:
            self.log(f"خطای اجرایی: {exc}")
            self.log("جزئیات فنی خطا:\\n" + traceback.format_exc())
            self._save_state(status="error", error=str(exc))
