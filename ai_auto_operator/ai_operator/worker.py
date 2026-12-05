import hashlib
import threading
import time
import traceback
from pathlib import Path
from playwright.sync_api import sync_playwright

from .browser import BrowserManager
from .chatgpt import ChatGPTClient
from .state import StateStore
from .models import Phase, RunStateMachine, SendStatus, SendReceipt

STATE_FILE = Path(__file__).resolve().parents[1] / "operator_state.json"

class OperatorWorker(threading.Thread):
    def __init__(self, mission, logger, resume=True, conversation_url="https://chatgpt.com/", check_interval_seconds=2):
        super().__init__(daemon=True)
        self.mission = mission
        self.logger = logger
        self.resume = resume
        self.conversation_url = conversation_url
        self.check_interval_seconds = max(1, int(check_interval_seconds or 60))
        self._stop_event = threading.Event()
        self.mission_hash = hashlib.sha256(mission.encode("utf-8")).hexdigest()
        self.state_store = StateStore(STATE_FILE)
        self.chat = ChatGPTClient(logger=self.log, stop_event=self._stop_event)
        self.browser_manager = None
        self.state_machine = RunStateMachine()
        self._last_send_baseline = (0, "")

    def stop(self):
        self._stop_event.set()

    def log(self, text):
        self.logger(text)

    def _answer_hash(self, text):
        return hashlib.sha256((text or "").encode("utf-8")).hexdigest()

    def _answer_matches_saved(self, current, saved, saved_hash=""):
        current = (current or "").strip()
        saved = (saved or "").strip()
        if not current or not saved:
            return False
        if saved_hash:
            return self._answer_hash(current) == saved_hash
        if current == saved:
            return True
        # Backward compatibility with older state files that stored only
        # the last 12,000 characters of long answers.
        return len(saved) >= 12000 and current.endswith(saved)

    def _transition(self, target):
        current = self.state_machine.transition(target)
        self._save_state(runtime_state=current.value)
        self.log(f"وضعیت اپراتور: {current.value}")
        return current

    def _mark_stopped(self):
        if self.state_machine.current != Phase.STOPPED:
            self._transition(Phase.STOPPED)
        self._save_state(status="paused")

    def _load_state(self):
        return self.state_store.load(self.mission_hash)

    def _save_state(self, **updates):
        return self.state_store.save(self.mission_hash, **updates)

    def _body_text(self, page):
        return self.chat.body_text(page)

    def _detect_blocker(self, page):
        return self.chat.detect_blocker(page)

    def _find_composer(self, page):
        return self.chat.find_composer(page)

    def _assistant_messages(self, page):
        return self.chat.assistant_messages(page)

    def _live_answer_text(self, page):
        return self.chat.live_answer_text(page)

    def _is_generating(self, page):
        return self.chat.is_generating(page)

    def _is_ready_for_input(self, page):
        return self.chat.is_ready_for_input(page)

    def _user_message_snapshot(self, page):
        return self.chat.user_message_snapshot(page)


    def _composer_text(self, page):
        """Return the current draft text without assuming textarea vs contenteditable."""
        composer = self.chat.find_composer(page, require_enabled=False)
        if composer is None:
            return ""
        try:
            return composer.input_value(timeout=1000) or ""
        except Exception:
            try:
                return composer.inner_text(timeout=1000) or ""
            except Exception:
                return ""

    def _send(self, page, text, press_enter=False):
        # Capture the conversation baseline before clicking Send. A very fast
        # assistant reply must never be mistaken for old content.
        self._last_send_baseline = self._assistant_messages(page)
        before_count, _ = self._user_message_snapshot(page)
        expected = self.chat._clean(text)
        if self.state_machine.current != Phase.READY_TO_SEND:
            self._transition(Phase.READY_TO_SEND)
        self._transition(Phase.SENDING)

        attempt = 0
        while not self._stop_event.is_set():
            attempt += 1
            try:
                receipt = self.chat.send(page, text, press_enter=press_enter)
                self._transition(Phase.WAITING_FOR_RESPONSE)
                self.log(
                    f"ارسال پیام تأیید شد؛ تعداد پیام‌های کاربر {receipt.user_count_before} به "
                    f"{receipt.user_count_after} رسید."
                )
                return True
            except Exception as exc:
                # First reconcile the conversation before considering another
                # submit. A matching user message means the prior click worked,
                # even if the send routine timed out while reading the UI.
                current_count, latest = self._user_message_snapshot(page)
                if current_count > before_count and self.chat._clean(latest) == expected:
                    receipt = SendReceipt(
                        text=text, user_count_before=before_count,
                        user_count_after=current_count, confirmed=True,
                    )
                    self.log("پیام در مکالمه ثبت شده بود؛ تأیید مجدد انجام شد و از ارسال تکراری جلوگیری شد.")
                    self._transition(Phase.WAITING_FOR_RESPONSE)
                    return True

                # A response stream starting after submission proves acceptance,
                # even if the transcript selector missed the new user-message row.
                if self._is_generating(page):
                    self.log("پاسخ ChatGPT پس از تلاش ارسال شروع شده است؛ ارسال پذیرفته شد و از ارسال تکراری جلوگیری می‌کنم.")
                    self._transition(Phase.WAITING_FOR_RESPONSE)
                    return True

                blocker, message = self.chat.detect_blocker(page)
                if blocker:
                    self._transition(Phase.BLOCKED)
                    raise RuntimeError(message or blocker) from exc

                if self._is_context_full(page):
                    raise

                self.log(
                    f"ارسال هنوز تأیید نشده است (تلاش {attempt}). صفحه هر ۵ ثانیه بررسی می‌شود."
                )

                # Wait for the page to settle. If no matching user message is
                # visible, retry as soon as the composer is ready, even if the
                # previous submission outcome remains ambiguous.
                while not self._stop_event.is_set():
                    time.sleep(5)
                    current_count, latest = self._user_message_snapshot(page)
                    if current_count > before_count and self.chat._clean(latest) == expected:
                        receipt = SendReceipt(
                            text=text, user_count_before=before_count,
                            user_count_after=current_count, confirmed=True,
                        )
                        self.log("ثبت پیام در مکالمه شناسایی شد؛ ادامه می‌دهم.")
                        self._transition(Phase.WAITING_FOR_RESPONSE)
                        return True

                    observation = self.chat.observe(page)
                    if observation.blocker:
                        self._transition(Phase.BLOCKED)
                        raise RuntimeError(observation.blocker) from exc
                    if observation.context_full:
                        raise RuntimeError("Context window full") from exc
                    if observation.generating:
                        self.log("صفحه در حال پاسخ‌گویی است؛ منتظر می‌مانم و ارسال مجدد نمی‌کنم.")
                        continue

                    if observation.ready_for_input:
                        # User explicitly prefers continuous retries over strict
                        # duplicate prevention. Once the page is idle and ready,
                        # retry the same prompt even if the previous submission
                        # outcome is ambiguous.
                        self.log(
                            "صفحه آماده دریافت پیام است؛ نتیجه تلاش قبلی قطعی نیست. "
                            "طبق تنظیم اجرای پیوسته، همان پیام دوباره ارسال می‌شود."
                        )
                        break

                    self.log("صفحه هنوز آماده ارسال نیست؛ بررسی ادامه دارد.")

        raise RuntimeError("ارسال با درخواست توقف کاربر متوقف شد.")

    def _is_context_full(self, page):
        return self.chat.is_context_full(page)

    def _handle_context_full(self, page, turn):
        self._transition(Phase.CONTEXT_ROLLOVER)
        old_url = page.url
        if not self._is_context_full(page):
            return False, "عبارت Context window full پیدا نشد."
        self._save_state(
            turn=turn, status="running", conversation_url=old_url,
            phase=Phase.CONTEXT_ROLLOVER.value, context_transfer="starting",
            pending_prompt=self.mission,
        )
        if not self.chat.click_new_chat(page):
            return False, "دکمه New chat پیدا نشد."
        self.log("Context window full شناسایی شد؛ New chat کلیک شد.")
        while not self._stop_event.is_set():
            observation = self.chat.observe(page)
            if observation.blocker:
                _, message = self._detect_blocker(page)
                return False, message or observation.blocker
            # A different conversation URL is required; disappearance of the
            # banner alone is not evidence that rollover succeeded.
            if page.url != old_url and observation.ready_for_input:
                self._transition(Phase.READY_TO_SEND)
                next_turn = turn + 1
                pending_user_count, _ = self._user_message_snapshot(page)
                self._save_state(
                    turn=next_turn, status="running", conversation_url=page.url,
                    context_transfer="verified", phase=SendStatus.PREPARED.value,
                    send_status=SendStatus.PREPARED.value, pending_prompt=self.mission,
                    pending_user_count=pending_user_count,
                    last_answer="", last_answer_hash="",
                )
                self._save_state(phase=SendStatus.SENDING.value, send_status=SendStatus.SENDING.value)
                self._send(page, self.mission)
                self._save_state(
                    turn=next_turn, status="running", conversation_url=page.url,
                    context_transfer="verified", phase=Phase.WAITING_FOR_RESPONSE.value,
                    send_status=SendStatus.SENT.value, pending_prompt=self.mission,
                    last_answer="", last_answer_hash="",
                )
                self.log("صفحه جدید آماده شد و «ادامه بده» با موفقیت ارسال شد.")
                return True, "انتقال انجام شد و ادامه ارسال شد."
            time.sleep(2)
        return False, "توقف دستی هنگام انتقال."

    def _wait_for_scheduled_ready(self, page):
        """Check readiness on the configured schedule; never send while generation is active."""
        while not self._stop_event.is_set():
            self.log(
                f"بررسی بعدی آمادگی صفحه تا {self.check_interval_seconds} ثانیه دیگر انجام می‌شود."
            )
            if self._stop_event.wait(self.check_interval_seconds):
                return False
            try:
                observation = self.chat.observe(page)
            except Exception as exc:
                self.log(f"خطای موقت هنگام بررسی آمادگی صفحه: {exc}؛ چرخه متوقف نمی‌شود و دوباره بررسی می‌کنم.")
                self._stop_event.wait(5)
                continue
            if observation.context_full:
                return "context_full"
            if observation.blocker:
                return observation.blocker
            if observation.ready_for_input and not observation.generating:
                self.log("بررسی زمان‌بندی‌شده: صفحه آماده دریافت پیام است.")
                return True
            self.log(
                "بررسی زمان‌بندی‌شده انجام شد؛ صفحه هنوز آماده دریافت پیام نیست. "
                "در نوبت بعدی دوباره بررسی می‌کنم."
            )
        return False

    def _wait_until_idle(self, page, previous_count, previous_text="", timeout=None, allow_existing=False):
        """Poll a consolidated page observation until a new assistant answer is complete."""
        self._transition(Phase.WAITING_FOR_RESPONSE)
        self.log("__LIVE_CLEAR__")
        self.log("پایش پاسخ هر ۲ ثانیه؛ ارسال مرحله بعد طبق فاصله بررسی تنظیم‌شده انجام می‌شود.")
        last_text = ""
        stable_polls = 0
        last_live_text = None
        last_diagnostic = 0
        new_answer_seen = False

        while not self._stop_event.is_set():
            try:
                observation = self.chat.observe(page)
            except Exception as exc:
                self.log(f"خطای موقت هنگام خواندن پاسخ: {exc}؛ ۵ ثانیه دیگر دوباره بررسی می‌کنم.")
                self._stop_event.wait(5)
                continue
            if observation.context_full:
                self._transition(Phase.CONTEXT_ROLLOVER)
                return {"status": "context_full", "message": "Context window full", "text": ""}
            if observation.blocker:
                _, message = self._detect_blocker(page)
                if observation.blocker != "network":
                    self._transition(Phase.BLOCKED)
                return {"status": observation.blocker, "message": message or observation.blocker, "text": ""}

            assistant_text = (observation.assistant_text or "").strip()
            count = observation.assistant_count
            count_advanced = count > int(previous_count or 0)
            text_changed = bool(assistant_text) and (
                not previous_text or assistant_text != previous_text.strip()
            )
            if assistant_text and (count_advanced or text_changed or allow_existing):
                new_answer_seen = True

            live_text = self._live_answer_text(page)
            if live_text and live_text != last_live_text:
                self.log("__LIVE_TEXT__" + live_text)
                last_live_text = live_text

            if assistant_text and new_answer_seen:
                if assistant_text == last_text:
                    stable_polls += 1
                else:
                    last_text = assistant_text
                    stable_polls = 1

                if observation.ready_for_input and stable_polls >= 3:
                    self._transition(Phase.READY_TO_SEND)
                    return {
                        "status": "completed",
                        "message": "پاسخ دستیار کامل شد و صفحه آماده دریافت پیام بعدی است.",
                        "text": assistant_text,
                    }
            else:
                stable_polls = 0

            now = time.time()
            if now - last_diagnostic >= 15:
                self.log(
                    f"وضعیت | generating={observation.generating} | ready={observation.ready_for_input} | "
                    f"assistant_count={count} | assistant_chars={len(assistant_text)} | "
                    f"user_count={observation.user_count} | new_answer={new_answer_seen} | "
                    f"stable_polls={stable_polls}"
                )
                last_diagnostic = now
            self._stop_event.wait(self.check_interval_seconds)

        self._transition(Phase.STOPPED)
        return {"status": "stopped", "message": "توقف دستی", "text": ""}

    def run(self):
        try:
            prior = self._load_state()
            turn = int(prior.get("turn", 0)) if prior else 0
            with sync_playwright() as p:
                self._transition(Phase.WAITING_FOR_PAGE)
                self.log("در حال اتصال به Chrome بازِ فعلی از طریق CDP هستم؛ تب جدیدی برای مکالمه باز می‌شود...")
                self.browser_manager = BrowserManager(
                    profile_dir=Path(__file__).resolve().parents[1] / "operator_chrome_profile",
                    port=9222,
                    logger=self.log,
                )
                page = self.browser_manager.connect(p, self.conversation_url)
                context = self.browser_manager.context
                self._page = page
                self.log("مکالمه در تب جدید Chrome فعلی باز شد؛ تب‌ها و پنجره‌های قبلی دست‌نخورده می‌مانند.")
                self.log("منتظر صفحه مکالمه و آماده‌شدن کادر پیام هستم؛ نیازی به تأیید دستی نیست...")
                ready_notified = False
                last_page_diag = 0
                while not self._stop_event.is_set():
                    try:
                        is_chat_url = "/c/" in page.url or "/g/" in page.url
                        composer = self._find_composer(page)
                        if is_chat_url and composer is not None:
                            self.log("__PAGE_READY__")
                            self.log("کادر پیام شناسایی شد؛ آماده ورود به چرخه.")
                            ready_notified = True
                            break
                        now = time.time()
                        if now - last_page_diag >= 10:
                            diag = self.chat.composer_diagnostics(page)
                            self.log(
                                "تشخیص صفحه هنوز کامل نیست | "
                                f"url={page.url} | title={diag.get('title', '')} | "
                                f"readyState={diag.get('readyState', '')} | "
                                f"کاندیداهای ورودی={diag.get('candidates', [])}"
                            )
                            last_page_diag = now
                    except Exception as exc:
                        self.log(f"خطای موقت در تشخیص صفحه: {exc}")
                    time.sleep(1)
                if self._stop_event.is_set():
                    self._mark_stopped()
                    return
                # Give ChatGPT a fixed settling window after the conversation
                # and composer become available. The wait is interruptible by Stop.
                settle_seconds = 30
                self.log(f"صفحه مکالمه شناسایی شد؛ {settle_seconds} ثانیه برای بارگذاری کامل صبر می‌کنم...")
                deadline = time.monotonic() + settle_seconds
                while not self._stop_event.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(1, remaining))
                if self._stop_event.is_set():
                    self._mark_stopped()
                    return

                self._transition(Phase.INSPECTING)
                self.log("۳۰ ثانیه انتظار تمام شد؛ وضعیت صفحه بررسی می‌شود.")
                kind, message = self._detect_blocker(page)
                if kind:
                    self._transition(Phase.BLOCKED)
                    self.log(message)
                    self._save_state(status="paused", error=message)
                    while not self._stop_event.is_set():
                        time.sleep(1)
                    self._mark_stopped()
                    self.browser_manager.close()
                    return

                resume_result = None
                context_resume = bool(
                    prior
                    and prior.get("phase") == Phase.CONTEXT_ROLLOVER.value
                    and prior.get("status") in ("running", "paused")
                )
                # Resume is an explicit user setting. When disabled, stale
                # state must never hijack a fresh run.
                same_run = self.resume and (
                    context_resume or bool(
                        prior and prior.get("conversation_url") == page.url
                        and prior.get("status") in ("running", "paused")
                    )
                )
                if same_run:
                    phase = prior.get("phase", "unknown")
                    self.log(f"وضعیت قبلی پیدا شد؛ مرحله ثبت‌شده: {turn} | فاز={phase}.")
                    count, current_text = self._assistant_messages(page)
                    if phase == Phase.CONTEXT_ROLLOVER.value:
                        if self._is_context_full(page):
                            resume_result = {
                                "status": "context_full", "text": "",
                                "message": "انتقال Context در اجرای قبلی نیمه‌کاره مانده؛ ادامه انتقال را تکمیل می‌کنم."
                            }
                        elif page.url != prior.get("conversation_url") and self._is_ready_for_input(page):
                            self.log("صفحه جدید پس از انتقال قبلی پیدا شد؛ ادامه را بدون تکرار مأموریت ارسال می‌کنم.")
                            next_turn = turn + 1
                            pending_user_count, _ = self._user_message_snapshot(page)
                            self._save_state(
                                turn=next_turn, status="running", conversation_url=page.url,
                                phase=SendStatus.PREPARED.value, send_status=SendStatus.PREPARED.value,
                                context_transfer="verified", pending_prompt=self.mission,
                                pending_user_count=pending_user_count,
                                last_answer="", last_answer_hash="",
                            )
                            self._send(page, self.mission)
                            turn = next_turn
                            self._save_state(
                                turn=turn, status="running", conversation_url=page.url,
                                phase=Phase.WAITING_FOR_RESPONSE.value, send_status=SendStatus.SENT.value,
                                context_transfer="verified", pending_prompt=self.mission,
                                last_answer="", last_answer_hash="",
                            )
                            count, previous_text = self._last_send_baseline
                            resume_result = self._wait_until_idle(page, count, previous_text)
                        else:
                            resume_result = {
                                "status": "unreadable", "text": "",
                                "message": "وضعیت انتقال Context پس از راه‌اندازی مجدد قابل تأیید نیست؛ توقف امن."
                            }
                    elif phase == SendStatus.PREPARED.value:
                        pending = prior.get("pending_prompt") or "ادامه بده"
                        current_user_count, latest_user = self._user_message_snapshot(page)
                        pending_count = prior.get("pending_user_count")
                        message_is_new = (
                            current_user_count > int(pending_count)
                            if pending_count is not None
                            else " ".join(latest_user.split()) == " ".join(pending.split())
                        )
                        if message_is_new and " ".join(latest_user.split()) == " ".join(pending.split()):
                            saved_previous = (prior.get("last_answer") or "").strip()
                            saved_hash = prior.get("last_answer_hash") or ""
                            baseline = current_text if self._answer_matches_saved(current_text, saved_previous, saved_hash) else saved_previous
                            resume_result = self._wait_until_idle(page, count, baseline)
                        elif self._is_ready_for_input(page):
                            self.log("ارسال قبلی هنوز آغاز نشده؛ ارسال آماده‌شده را یک‌بار اجرا می‌کنم.")
                            self._send(page, pending)
                            self._save_state(
                                phase=Phase.WAITING_FOR_RESPONSE.value,
                                send_status=SendStatus.SENT.value,
                            )
                            count, previous_text = self._last_send_baseline
                            resume_result = self._wait_until_idle(page, count, previous_text)
                        else:
                            resume_result = {
                                "status": "unreadable", "text": "",
                                "message": "پیام آماده ارسال است اما صفحه هنوز آماده دریافت نیست."
                            }
                    elif phase in (
                        SendStatus.SENDING.value,
                        Phase.WAITING_FOR_RESPONSE.value,
                    ):
                        pending = prior.get("pending_prompt") or "ادامه بده"
                        current_user_count, latest_user = self._user_message_snapshot(page)
                        pending_count = prior.get("pending_user_count")
                        saved_previous = (prior.get("last_answer") or "").strip()
                        saved_hash = prior.get("last_answer_hash") or ""
                        baseline = current_text if self._answer_matches_saved(current_text, saved_previous, saved_hash) else saved_previous
                        message_is_new = (
                            current_user_count > int(pending_count)
                            if pending_count is not None
                            else " ".join(latest_user.split()) == " ".join(pending.split())
                        )
                        if message_is_new and " ".join(latest_user.split()) == " ".join(pending.split()):
                            self.log("پیام در مکالمه ثبت شده؛ از ارسال مجدد جلوگیری و منتظر پاسخ می‌مانم.")
                            self._save_state(phase=Phase.WAITING_FOR_RESPONSE.value, send_status=SendStatus.SENT.value)
                            resume_result = self._wait_until_idle(page, count, baseline)
                        else:
                            # Recover the safe case where the prompt was filled in
                            # the composer but the process stopped before submission.
                            draft = " ".join(self._composer_text(page).split())
                            expected_pending = " ".join(pending.split())
                            same_pending_draft = (
                                current_user_count == int(pending_count)
                                if pending_count is not None
                                else True
                            ) and draft == expected_pending
                            if same_pending_draft and self._is_ready_for_input(page):
                                self.log("پیام در مکالمه ثبت نشده اما متن آن در کادر پیام باقی مانده؛ همان پیام را بدون تکرار آماده‌سازی ارسال می‌کنم.")
                                self._send(page, pending)
                                self._save_state(
                                    phase=Phase.WAITING_FOR_RESPONSE.value,
                                    send_status=SendStatus.SENT.value,
                                )
                                count, previous_text = self._last_send_baseline
                                resume_result = self._wait_until_idle(page, count, previous_text)
                            else:
                                self.log(
                                    f"جزئیات بازیابی ارسال | user_count={current_user_count} | "
                                    f"pending_user_count={pending_count} | "
                                    f"draft_matches_pending={draft == expected_pending} | "
                                    f"composer_chars={len(draft)}"
                                )
                                resume_result = {
                                    "status": "unreadable", "text": "",
                                    "message": "وضعیت ارسال قبلی قطعی نیست و پیام در مکالمه یا کادر پیام تأیید نشد؛ برای جلوگیری از ارسال تکراری توقف شد."
                                }
                    elif phase == "between_turns":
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
                        saved_hash = prior.get("last_answer_hash") or ""
                        same_as_saved = self._answer_matches_saved(current_text, saved_previous, saved_hash)
                        recoverable_answer = bool(current_text.strip() and not same_as_saved)
                        baseline = current_text if same_as_saved else saved_previous
                        if generating_now:
                            self.log("ChatGPT هنوز در حال تولید پاسخ است؛ فقط منتظر پایان تولید می‌مانم.")
                            resume_result = self._wait_until_idle(page, count, baseline, allow_existing=same_as_saved)
                        elif recoverable_answer:
                            self.log("پاسخ جدید نسبت به وضعیت ذخیره‌شده پیدا شد؛ ثابت‌ماندن آن را بررسی می‌کنم.")
                            resume_result = self._wait_until_idle(page, count, baseline, allow_existing=True)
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
                                     phase="ready", mission_preview=self.mission[:300], last_answer="", last_answer_hash="")
                if turn == 0:
                    count, previous_text = self._assistant_messages(page)
                    if self._is_context_full(page):
                        result = {"status": "context_full", "text": "", "message": "Context window full"}
                    else:
                        # A fresh run may start in a conversation with old messages.
                        # Wait for any existing generation to finish, then submit
                        # the mission as a new user turn; never treat old assistant
                        # content as the answer to this mission.
                        while not self._stop_event.is_set():
                            observation = self.chat.observe(page)
                            if observation.blocker:
                                result = {
                                    "status": observation.blocker, "text": "",
                                    "message": self._detect_blocker(page)[1] or observation.blocker,
                                }
                                break
                            if observation.context_full:
                                result = {"status": "context_full", "text": "", "message": "Context window full"}
                                break
                            if observation.ready_for_input:
                                count = observation.assistant_count
                                previous_text = observation.assistant_text
                                initial = self.mission
                                pending_user_count, _ = self._user_message_snapshot(page)
                                self._save_state(
                                    turn=1, conversation_url=page.url, status="running",
                                    phase=SendStatus.PREPARED.value, send_status=SendStatus.PREPARED.value,
                                    pending_prompt=initial, pending_user_count=pending_user_count,
                                    last_answer="", last_answer_hash="",
                                )
                                self._save_state(phase=SendStatus.SENDING.value, send_status=SendStatus.SENDING.value)
                                self._send(page, initial)
                                self._save_state(
                                    turn=1, conversation_url=page.url, status="running",
                                    phase=Phase.WAITING_FOR_RESPONSE.value, send_status=SendStatus.SENT.value,
                                    pending_prompt=initial, last_answer="", last_answer_hash="",
                                )
                                result = self._wait_until_idle(page, count, previous_text)
                                turn = 1
                                break
                            time.sleep(1)
                        if self._stop_event.is_set():
                            result = {"status": "stopped", "text": "", "message": "توقف دستی"}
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
                        ok, detail = self._handle_context_full(page, turn)
                        if not ok:
                            if self.state_machine.current != Phase.BLOCKED:
                                self._transition(Phase.BLOCKED)
                            self.log(detail)
                            self._save_state(status="paused", context_transfer="failed", turn=turn, conversation_url=page.url)
                            break
                        turn += 1
                        count, previous_text = self._last_send_baseline
                        result = self._wait_until_idle(page, count, previous_text)
                        continue
                    if result["status"] == "network":
                        self.log("خطای موقت شبکه شناسایی شد؛ اجرای مأموریت متوقف نمی‌شود. هر ۵ ثانیه اتصال و وضعیت پاسخ را دوباره بررسی می‌کنم.")
                        if self._stop_event.wait(5):
                            break
                        result = self._wait_until_idle(
                            page,
                            self._last_send_baseline[0],
                            self._last_send_baseline[1],
                            allow_existing=True,
                        )
                        continue
                    if result["status"] != "completed":
                        if result["status"] == "stopped":
                            break
                        self.log(
                            f"پاسخ/آمادگی هنوز قابل تأیید نیست: {result.get('message', result['status'])}؛ "
                            "پایش زنده ادامه دارد و پس از آماده‌شدن صفحه دوباره تلاش می‌کنم."
                        )
                        if self.state_machine.current not in (Phase.BLOCKED, Phase.ERROR):
                            self._transition(Phase.BLOCKED)
                        while not self._stop_event.is_set():
                            try:
                                observation = self.chat.observe(page)
                                if observation.context_full:
                                    result = {"status": "context_full", "text": "", "message": "Context window full"}
                                    break
                                if observation.blocker:
                                    self.log(
                                        f"مانع صفحه ({observation.blocker}) وجود دارد؛ "
                                        "پس از رفع آن توسط کاربر/سرویس، پایش ادامه می‌یابد."
                                    )
                                    self._stop_event.wait(5)
                                    continue
                                if observation.ready_for_input and not observation.generating:
                                    if self.state_machine.current == Phase.BLOCKED:
                                        self._transition(Phase.INSPECTING)
                                    self._transition(Phase.READY_TO_SEND)
                                    count, previous_text = self._assistant_messages(page)
                                    next_turn = turn + 1
                                    pending_user_count, _ = self._user_message_snapshot(page)
                                    self._save_state(
                                        turn=next_turn, conversation_url=page.url, status="running",
                                        phase=SendStatus.PREPARED.value, send_status=SendStatus.PREPARED.value,
                                        pending_prompt=self.mission, pending_user_count=pending_user_count,
                                    )
                                    self._send(page, self.mission)
                                    turn = next_turn
                                    self._save_state(
                                        turn=turn, conversation_url=page.url, status="running",
                                        phase=Phase.WAITING_FOR_RESPONSE.value, send_status=SendStatus.SENT.value,
                                        pending_prompt=self.mission,
                                    )
                                    result = self._wait_until_idle(page, count, previous_text)
                                    break
                            except Exception as retry_exc:
                                self.log(f"خطای موقت در پایش/بازیابی: {retry_exc}؛ ۵ ثانیه دیگر تلاش می‌کنم.")
                            self._stop_event.wait(2)
                        continue

                    answer = result["text"]
                    self._save_state(turn=turn, conversation_url=page.url, status="paused",
                                     phase="between_turns", last_answer=answer[-12000:], last_answer_hash=self._answer_hash(answer))
                    self.log(f"مرحله {turn} تمام شد.")
                    if self._stop_event.is_set():
                        break

                    count, previous_text = self._assistant_messages(page)
                    next_turn = turn + 1
                    pending_user_count, _ = self._user_message_snapshot(page)
                    self._save_state(
                        turn=next_turn, conversation_url=page.url, status="running",
                        phase=SendStatus.PREPARED.value, send_status=SendStatus.PREPARED.value,
                        pending_prompt=self.mission, pending_user_count=pending_user_count,
                        last_answer=answer[-12000:], last_answer_hash=self._answer_hash(answer),
                    )
                    # _wait_until_idle polls the live page and only returns after
                    # the assistant text is stable and the composer is ready.
                    count, previous_text = self._assistant_messages(page)
                    self._save_state(phase=SendStatus.SENDING.value, send_status=SendStatus.SENDING.value)
                    self._send(page, self.mission)
                    turn = next_turn
                    self._save_state(
                        turn=turn, conversation_url=page.url, status="running",
                        phase=Phase.WAITING_FOR_RESPONSE.value, send_status=SendStatus.SENT.value,
                        pending_prompt=self.mission, last_answer=answer[-12000:], last_answer_hash=self._answer_hash(answer),
                    )
                    result = self._wait_until_idle(page, count, previous_text)

                if self._stop_event.is_set():
                    self._mark_stopped()
                    self._save_state(status="paused", turn=turn, conversation_url=page.url)
                    self.log("توقف دستی ثبت شد؛ وضعیت برای اجرای بعدی ذخیره شد.")
                self.log("اپراتور در حالت پایش باقی می‌ماند؛ برای توقف از دکمه توقف استفاده کن.")
                while not self._stop_event.is_set():
                    time.sleep(1)
                self.browser_manager.close()
        except Exception as exc:
            if self._stop_event.is_set():
                try:
                    self._transition(Phase.STOPPED)
                    self._save_state(status="paused", error="")
                except Exception as state_exc:
                    self.log(f"ذخیره وضعیت توقف ناموفق بود: {state_exc}")
                self.log("برنامه به درخواست کاربر متوقف شد.")
            else:
                try:
                    self._transition(Phase.ERROR)
                except Exception:
                    pass
                self.log(f"خطای اجرایی: {exc}")
                self.log("جزئیات فنی خطا:\\n" + traceback.format_exc())
                try:
                    self._save_state(status="error", phase=Phase.ERROR.value, error=str(exc))
                except Exception as state_exc:
                    self.log(f"ذخیره وضعیت خطا ناموفق بود: {state_exc}")
        finally:
            if self.browser_manager:
                self.browser_manager.close()
