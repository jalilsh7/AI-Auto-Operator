"""The only module allowed to inspect or manipulate the ChatGPT page."""
import re
import time
import unicodedata

from .models import PageObservation, SendReceipt


class ChatGPTClient:
    RATE_LIMIT_PATTERNS = (
        "you've reached your limit", "you have reached your limit", "message limit",
        "try again later", "too many requests", "usage limit", "limit reached",
        "محدودیت استفاده", "به محدودیت", "بعداً دوباره", "بعدا دوباره",
    )
    NETWORK_PATTERNS = (
        "network error", "connection lost", "connection error", "something went wrong",
        "مشکل در اتصال", "خطای شبکه", "اتصال قطع", "مشکلی پیش آمد",
    )
    AUTH_PATTERNS = ("session expired", "your session has expired", "نشست شما منقضی")
    HUMAN_PATTERNS = (
        "verify you are human", "captcha", "security check",
        "تأیید کنید انسان هستید", "تایید کنید انسان هستید",
    )

    def __init__(self, logger=None, stop_event=None):
        self.log = logger or (lambda _message: None)
        self.stop_event = stop_event

    @staticmethod
    def _clean(text):
        value = unicodedata.normalize("NFKC", text or "")
        value = value.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
        return " ".join(value.split())

    def body_text(self, page):
        try:
            return page.locator("body").inner_text(timeout=4000).lower()
        except Exception:
            return ""

    def visible_notices(self, page):
        try:
            return page.evaluate("""() => {
                const selectors = [
                    '[role="alert"]', '[aria-live="assertive"]',
                    '[data-testid*="toast"]', '[data-testid*="error"]'
                ];
                const nodes = selectors.flatMap(s => [...document.querySelectorAll(s)]);
                return [...new Set(nodes)]
                    .filter(n => n.getClientRects().length || n.offsetHeight)
                    .map(n => (n.innerText || n.textContent || '').trim())
                    .filter(Boolean).join('\\n').toLowerCase();
            }""") or ""
        except Exception:
            return ""

    def has_human_challenge(self, page):
        try:
            nodes = page.locator(
                'iframe[src*="captcha" i], iframe[title*="challenge" i], '
                '[data-testid*="captcha" i], [class*="captcha" i]'
            )
            return any(nodes.nth(i).is_visible() for i in range(nodes.count()))
        except Exception:
            return False

    def classify_blocker(self, text, url, human_challenge=False):
        text = (text or "").lower()
        url = (url or "").lower()
        if human_challenge or any(p in text for p in self.HUMAN_PATTERNS):
            return "human_check", "تأیید امنیتی/CAPTCHA دیده شد؛ اقدام دستی لازم است."
        if any(part in url for part in ("/auth/", "/login", "auth.openai.com")) or any(p in text for p in self.AUTH_PATTERNS):
            return "login", "نشست ورود معتبر نیست؛ در مرورگر وارد حساب شو."
        if any(p in text for p in self.RATE_LIMIT_PATTERNS):
            return "rate_limit", "احتمالاً محدودیت مصرف یا سقف پیام حساب فعال شده است."
        if any(p in text for p in self.NETWORK_PATTERNS):
            return "network", "پیام خطای شبکه یا خطای موقت صفحه شناسایی شد."
        return None, None

    def detect_blocker(self, page):
        composer = self.find_composer(page, require_enabled=False)
        notice = self.visible_notices(page)
        if not notice and composer is None:
            notice = self.body_text(page)
        return self.classify_blocker(notice, page.url, self.has_human_challenge(page))

    def find_composer(self, page, require_enabled=True):
        # ChatGPT changes composer markup periodically and custom GPT/project
        # routes do not always expose the same data-testid attributes.
        selectors = (
            "#prompt-textarea",
            '[data-testid="prompt-textarea"]',
            '[contenteditable="true"][role="textbox"]',
            '[contenteditable="true"][data-testid*="composer" i]',
            'main [contenteditable="true"]',
            'form [contenteditable="true"]',
            'main textarea',
            'form textarea',
            'textarea[placeholder]',
        )
        for selector in selectors:
            try:
                loc = page.locator(selector)
                for index in range(loc.count() - 1, -1, -1):
                    item = loc.nth(index)
                    if not item.is_visible():
                        continue
                    if require_enabled and not item.is_enabled():
                        continue
                    # Avoid selecting unrelated editable fields (e.g. search).
                    try:
                        meta = " ".join([
                            item.get_attribute("aria-label") or "",
                            item.get_attribute("placeholder") or "",
                            item.get_attribute("data-testid") or "",
                        ]).lower()
                    except Exception:
                        meta = ""
                    if meta and any(word in meta for word in ("search", "جستجو")):
                        continue
                    return item
            except Exception:
                continue
        return None

    def composer_diagnostics(self, page):
        try:
            return page.evaluate("""() => {
                const visible = el => !!(el && (el.getClientRects().length || el.offsetHeight));
                const nodes = [...document.querySelectorAll(
                    'textarea, input, [contenteditable="true"], [role="textbox"]'
                )].filter(visible).map(el => ({
                    tag: el.tagName,
                    role: el.getAttribute('role') || '',
                    testid: el.getAttribute('data-testid') || '',
                    aria: el.getAttribute('aria-label') || '',
                    placeholder: el.getAttribute('placeholder') || '',
                    enabled: !el.disabled,
                    text: (el.innerText || el.value || '').slice(0, 80)
                })).slice(-15);
                return {title: document.title, url: location.href,
                    readyState: document.readyState, candidates: nodes};
            }""") or {}
        except Exception as exc:
            return {"diagnostic_error": str(exc)}

    def message_snapshot(self, page):
        """Read visible, explicitly role-tagged user and assistant messages in one DOM pass."""
        try:
            return page.evaluate("""() => {
                const collect = role => {
                    const nodes = [...document.querySelectorAll(
                        '[data-message-author-role="' + role + '"]'
                    )].filter(n => n.getClientRects().length || n.offsetHeight);
                    const values = nodes.map(n => (n.innerText || n.textContent || '')
                        .replace(/\\u00a0/g, ' ').trim()).filter(Boolean);
                    return {count: values.length, last: values.length ? values[values.length - 1] : ''};
                };
                return {assistant: collect('assistant'), user: collect('user')};
            }""") or {}
        except Exception as exc:
            self.log(f"خواندن پیام‌های مکالمه ناموفق بود: {exc}")
            return {}

    def assistant_messages(self, page):
        data = self.message_snapshot(page).get("assistant") or {}
        return int(data.get("count") or 0), data.get("last") or ""

    def user_message_snapshot(self, page):
        data = self.message_snapshot(page).get("user") or {}
        return int(data.get("count") or 0), data.get("last") or ""

    def is_generating(self, page):
        selectors = (
            '[data-testid="stop-button"]',
            'button[aria-label*="Stop generating" i]',
            'button[aria-label*="Stop streaming" i]',
            'button[aria-label*="توقف"]',
        )
        for selector in selectors:
            try:
                loc = page.locator(selector)
                for index in range(loc.count()):
                    node = loc.nth(index)
                    if node.is_visible() and node.is_enabled():
                        return True
            except Exception:
                continue
        return False

    def is_ready_for_input(self, page):
        composer = self.find_composer(page, require_enabled=False)
        return bool(
            composer is not None
            and composer.is_visible()
            and composer.is_enabled()
            and not self.is_generating(page)
        )

    def observe(self, page):
        # One bounded snapshot per polling cycle; avoid repeating body/DOM queries.
        url = page.url
        body = self.body_text(page)
        composer = self.find_composer(page, require_enabled=False)
        messages = self.message_snapshot(page)
        assistant = messages.get("assistant") or {}
        user = messages.get("user") or {}
        assistant_count, assistant_text = int(assistant.get("count") or 0), assistant.get("last") or ""
        user_count, user_text = int(user.get("count") or 0), user.get("last") or ""
        generating = self.is_generating(page)
        notice = self.visible_notices(page)
        if not notice and composer is None:
            notice = body
        blocker, _ = self.classify_blocker(notice, url, self.has_human_challenge(page))
        context_full = self.is_context_full(page, body)
        return PageObservation(
            url=url,
            composer_visible=bool(composer and composer.is_visible()),
            composer_enabled=bool(composer and composer.is_enabled()),
            generating=generating,
            assistant_count=assistant_count,
            assistant_text=assistant_text,
            latest_user_text=user_text,
            user_count=user_count,
            context_full=context_full,
            blocker=blocker or "",
        )

    def send(self, page, text, press_enter=False):
        """Submit a prompt and confirm it from the conversation, not from a button click."""
        if self.is_generating(page):
            raise RuntimeError("ارسال انجام نشد؛ ChatGPT هنوز در حال تولید پاسخ است.")
        composer = self.find_composer(page)
        if composer is None or not composer.is_enabled():
            raise RuntimeError("کادر پیام فعال پیدا نشد.")

        before_count, _ = self.user_message_snapshot(page)
        expected = self._clean(text)
        composer.click()
        composer.fill(text)

        send_selectors = (
            'button[data-testid="send-button"]',
            'button[data-testid*="send" i]',
            'form button[type="submit"]',
            'button[aria-label*="send" i]',
            'button[aria-label*="ارسال" i]',
            'button[title*="send" i]',
        )

        submission_attempted = False

        def confirmed_receipt():
            current_count, latest = self.user_message_snapshot(page)
            current = self.find_composer(page, require_enabled=False)
            try:
                value = current.input_value(timeout=500) if current else "pending"
            except Exception:
                try:
                    value = current.inner_text(timeout=500) if current else "pending"
                except Exception:
                    value = "pending"
            # The conversation's user-message record is the authoritative
            # receipt. Composer clearing can lag or behave differently across
            # ChatGPT composer variants, so do not require it to be empty.
            if current_count > before_count and self._clean(latest) == expected:
                return SendReceipt(text=text, user_count_before=before_count,
                                   user_count_after=current_count, confirmed=True)
            # Generation can start before the transcript exposes its user row.
            # Since the page was idle before this attempt, this is acceptance evidence.
            if submission_attempted and self.is_generating(page):
                return SendReceipt(text=text, user_count_before=before_count,
                                   user_count_after=current_count, confirmed=True)
            return None

        # Prefer ChatGPT's actual Send control for every prompt, including
        # the initial startup prompt. Enter is only a fallback when no usable
        # Send button exists; this avoids Enter inserting a newline or failing
        # to submit in composer variants where Enter behavior differs.
        clicked = False
        for selector in send_selectors:
            try:
                loc = page.locator(selector)
                for index in range(loc.count() - 1, -1, -1):
                    button = loc.nth(index)
                    if button.is_visible() and button.is_enabled():
                        # Mark the attempt before invoking Playwright: a timeout
                        # can happen after the browser has already dispatched the click.
                        clicked = True
                        submission_attempted = True
                        try:
                            button.click(timeout=5000)
                        except Exception as exc:
                            self.log(f"کلیک ارسال نتیجه قطعی نداد؛ فقط وضعیت ثبت پیام بررسی می‌شود: {exc}")
                        break
            except Exception:
                continue
            if clicked:
                break

        # Prefer the visible Send control. If it leaves the exact draft untouched,
        # a guarded single Enter fallback is allowed below; ambiguous states are
        # never retried, to prevent duplicate prompts.
        fallback_used = False
        # If the click did not submit, allow one guarded Enter fallback. We only
        # do this when the exact draft is still in the composer, the user-message
        # count is unchanged, and generation has not started. This avoids a
        # duplicate submission when the click was accepted but the UI is slow.
        click_fallback_at = time.monotonic() + 8 if clicked else None
        deadline = time.monotonic() + 30
        while not (self.stop_event and self.stop_event.is_set()):
            receipt = confirmed_receipt()
            if receipt:
                return receipt

            blocker, message = self.detect_blocker(page)
            if blocker:
                raise RuntimeError(message or blocker)

            now = time.monotonic()
            if (clicked and not fallback_used and click_fallback_at is not None
                    and now >= click_fallback_at):
                current_count, _ = self.user_message_snapshot(page)
                current = self.find_composer(page, require_enabled=False)
                try:
                    current_text = current.input_value(timeout=500) if current else ""
                except Exception:
                    try:
                        current_text = current.inner_text(timeout=500) if current else ""
                    except Exception:
                        current_text = ""
                # Retry only with positive evidence that the first click left
                # the prompt untouched in the composer and did not start a reply.
                if (current_count == before_count
                        and self._clean(current_text) == expected
                        and not self.is_generating(page)):
                    submission_attempted = True
                    submission_attempted = True
                    current.press("Enter")
                    fallback_used = True
                    self.log(
                        "کلیک ارسال پیام را ثبت نکرد؛ متن هنوز در کادر بود و پاسخ شروع نشده بود؛ "
                        "بنابراین Enter فقط یک‌بار به‌عنوان تلاش جایگزین اجرا شد."
                    )
                    deadline = time.monotonic() + 30
                else:
                    # Do not retry if the UI changed in any way that could mean
                    # the original click was accepted.
                    fallback_used = True

            if now >= deadline:
                if clicked and not fallback_used:
                    raise RuntimeError(
                        "پس از کلیک، وضعیت ارسال مبهم ماند؛ برای جلوگیری از ارسال تکراری "
                        "تلاش دوم انجام نشد."
                    )
                raise RuntimeError("ارسال پیام تأیید نشد؛ وضعیت کادر و مکالمه را بررسی کن.")

            if not clicked and not fallback_used:
                current = self.find_composer(page, require_enabled=False)
                if current is None or not current.is_visible() or not current.is_enabled():
                    time.sleep(0.25)
                    continue
                try:
                    current_text = current.input_value(timeout=500)
                except Exception:
                    current_text = current.inner_text(timeout=500)
                current_count, _ = self.user_message_snapshot(page)
                if current_count == before_count and self._clean(current_text) == expected:
                    current.press("Enter")
                    fallback_used = True
                    self.log(
                        "متن با Enter ارسال شد." if press_enter
                        else "دکمه ارسال پیدا نشد؛ Enter فقط یک‌بار اجرا شد."
                    )
                    deadline = time.monotonic() + 30

            time.sleep(0.5)

        raise RuntimeError("ارسال پیام پیش از تأیید متوقف شد.")

    def live_answer_text(self, page):
        # Display-only fallback is allowed here; it is never used for completion.
        try:
            return page.evaluate("""() => {
                const visible = el => !!(el && (el.getClientRects().length || el.offsetHeight));
                const nodes = [...document.querySelectorAll('[data-message-author-role="assistant"]')].filter(visible);
                if (nodes.length) return (nodes[nodes.length - 1].innerText || '').trim();
                const main = document.querySelector('main');
                return main && visible(main) ? (main.innerText || '').trim().slice(-12000) : '';
            }""") or ""
        except Exception:
            return ""

    def is_context_full(self, page, body_text=None):
        # The global sidebar may always contain a New chat button. The trigger
        # and its action must both be inside the active conversation region.
        try:
            main = page.locator("main")
            if not main.count():
                return False
            main_text = main.inner_text(timeout=3000).lower()
            if "context window full" not in main_text:
                return False
            button = main.get_by_role("button", name=re.compile(r"^New chat$", re.I))
            return any(button.nth(i).is_visible() and button.nth(i).is_enabled()
                       for i in range(button.count()))
        except Exception:
            return False

    def click_new_chat(self, page):
        if not self.is_context_full(page):
            return False
        main = page.locator("main")
        button = main.get_by_role("button", name=re.compile(r"^New chat$", re.I))
        for index in range(button.count()):
            item = button.nth(index)
            if item.is_visible() and item.is_enabled():
                item.click(timeout=10000)
                return True
        return False
