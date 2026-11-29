import tkinter as tk
from tkinter import ttk, messagebox
import threading
import queue
import logging
import os
from pathlib import Path
from datetime import datetime
from .worker import OperatorWorker

class App:
    def __init__(self, root):
        self.root = root
        self.root.title("AI Auto Operator | اپراتور خودکار هوش مصنوعی")
        self.root.geometry("760x650")
        self.root.minsize(650, 560)
        self.worker = None
        self.log_queue = queue.Queue()
        self.log_dir = Path(__file__).resolve().parents[1] / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.log_dir / "operator.log"
        self.file_logger = logging.getLogger("ai_auto_operator")
        self.file_logger.setLevel(logging.INFO)
        self.file_logger.handlers.clear()
        handler = logging.FileHandler(self.log_file, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        self.file_logger.addHandler(handler)
        self.file_logger.propagate = False
        self._build()
        self.write_log("برنامه اجرا شد. فایل گزارش فعال است.")

    def _build(self):
        pad = {"padx": 12, "pady": 6}
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text="اپراتور خودکار ChatGPT", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(main, text="نسخه آزمایشی ۲ • استفاده از حساب رایگان، بدون API Key",
                  foreground="#39734d").pack(anchor="w", pady=(0, 10))

        ttk.Label(main, text="دستور مأموریت / دستورالعمل اصلی:").pack(anchor="w")
        self.mission = tk.Text(main, height=7, wrap="word")
        self.mission.pack(fill="x", pady=(3, 8))
        self.mission.insert("1.0",
            "این پروژه را مرحله‌به‌مرحله تا تکمیل واقعی ادامه بده. "
            "برای کارهای عادی منتظر تأیید من نمان. پس از پایان هر مرحله، "
            "مرحله بعدی را انجام بده. اگر مانع واقعی، نیاز به دسترسی یا تصمیم مهم وجود داشت، توقف کن و دقیق گزارش بده. "
            "وضعیت کار و کارهای باقی‌مانده را ثبت کن. چیزی را که انجام نداده‌ای تمام‌شده اعلام نکن.")

        ttk.Label(main, text="لینک گفت‌وگوی ChatGPT:").pack(anchor="w", pady=(2, 0))
        url_row = ttk.Frame(main)
        url_row.pack(fill="x", pady=(3, 8))
        self.chat_url = ttk.Entry(url_row)
        self.chat_url.pack(side="left", fill="x", expand=True)
        self.chat_url.insert(0, "https://chatgpt.com/")
        ttk.Button(url_row, text="چسباندن لینک", command=self.paste_chat_url).pack(side="left", padx=(8, 0))

        row = ttk.Frame(main)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="عبارت تشخیص پایان (اختیاری):").pack(side="left")
        self.done_phrase = ttk.Entry(row)
        self.done_phrase.pack(side="left", fill="x", expand=True, padx=8)
        self.done_phrase.insert(0, "پروژه تکمیل شد")

        row2 = ttk.Frame(main)
        row2.pack(fill="x", pady=4)
        ttk.Label(row2, text="حداکثر ادامه خودکار:").pack(side="left")
        self.max_turns = ttk.Spinbox(row2, from_=1, to=100, width=6)
        self.max_turns.set("20")
        self.max_turns.pack(side="left", padx=8)
        ttk.Label(row2, text="فاصله بین ارسال‌ها (ثانیه):").pack(side="left", padx=(18, 0))
        self.interval = ttk.Spinbox(row2, from_=30, to=3600, increment=30, width=7)
        self.interval.set("90")
        self.interval.pack(side="left", padx=8)

        self.resume_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(main, text="بازیابی وضعیت اجرای قبلی همین مأموریت", variable=self.resume_var).pack(anchor="w", pady=3)

        ttk.Label(main, text="روش استفاده: لینک مکالمه را وارد کن؛ Chrome همان صفحه را باز می‌کند. پس از ورود و آماده‌شدن کادر پیام، دکمه تأیید فعال می‌شود.",
                  wraplength=700).pack(anchor="w", pady=8)

        buttons = ttk.Frame(main)
        buttons.pack(fill="x", pady=6)
        self.start_btn = ttk.Button(buttons, text="۱. شروع / اتصال به ChatGPT", command=self.start)
        self.start_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = ttk.Button(buttons, text="توقف", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left")
        self.confirm_btn = ttk.Button(buttons, text="تأیید صفحه و ادامه", command=self.confirm_page, state="disabled")
        self.confirm_btn.pack(side="left", padx=8)
        ttk.Button(buttons, text="باز کردن فایل گزارش", command=self.open_log).pack(side="right")
        ttk.Button(buttons, text="کپی گزارش", command=self.copy_log).pack(side="right", padx=8)

        ttk.Label(main, text="پاسخ زنده ChatGPT:").pack(anchor="w", pady=(8, 2))
        self.live_answer = tk.Text(main, height=10, wrap="word", state="disabled",
                                   bg="#101820", fg="#e8eef2")
        self.live_answer.pack(fill="both", expand=True)

        ttk.Label(main, text="گزارش اجرا:").pack(anchor="w", pady=(8, 2))
        self.log = tk.Text(main, height=7, wrap="word", state="disabled", bg="#17232d", fg="#cbd5dc")
        self.log.pack(fill="both", expand=True)

        self.root.after(300, self._poll_logs)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def paste_chat_url(self):
        try:
            value = self.root.clipboard_get().strip()
            if not value:
                raise ValueError("clipboard is empty")
            self.chat_url.delete(0, "end")
            self.chat_url.insert(0, value)
            self.write_log("لینک از کلیپ‌بورد وارد شد.")
        except Exception:
            messagebox.showwarning("کلیپ‌بورد خالی است", "ابتدا لینک را کپی کن و دوباره روی «چسباندن لینک» بزن.")

    def write_log(self, msg):
        # Live answer payloads are UI updates, not operational log entries.
        if not str(msg).startswith(("__LIVE_TEXT__", "__LIVE_CLEAR__")):
            try:
                self.file_logger.info(str(msg).replace("\\n", " | "))
            except Exception:
                pass
        self.log_queue.put(msg)

    def open_log(self):
        try:
            os.startfile(str(self.log_file))
        except Exception as exc:
            messagebox.showerror("خطا", f"باز کردن فایل گزارش ممکن نشد: {exc}")

    def copy_log(self):
        try:
            content = self.log_file.read_text(encoding="utf-8")
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
            self.write_log("گزارش کامل در کلیپ‌بورد کپی شد.")
            messagebox.showinfo("کپی گزارش", "گزارش در کلیپ‌بورد کپی شد؛ می‌توانی اینجا بچسبانی.")
        except Exception as exc:
            messagebox.showerror("خطا", f"کپی گزارش ممکن نشد: {exc}")

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        mission = self.mission.get("1.0", "end").strip()
        chat_url = self.chat_url.get().strip()
        if not (chat_url.startswith("https://chatgpt.com/") or chat_url.startswith("https://chat.openai.com/")):
            messagebox.showwarning("لینک نامعتبر", "لینک باید با https://chatgpt.com/ یا https://chat.openai.com/ شروع شود.")
            return
        if not mission:
            messagebox.showwarning("دستور لازم است", "متن مأموریت را وارد کن.")
            return
        try:
            max_turns = int(self.max_turns.get())
            interval = int(self.interval.get())
        except ValueError:
            messagebox.showerror("مقدار نامعتبر", "تعداد و فاصله زمانی باید عدد باشند.")
            return
        self.write_log("=" * 50)
        self.write_log(f"شروع اجرای جدید | Python={__import__('sys').version.split()[0]} | OS={__import__('platform').platform()}")
        self.write_log(f"تنظیمات: max_turns={max_turns}, interval_seconds={interval}, resume={self.resume_var.get()}")
        self.write_log(f"نشانی مکالمه: {chat_url}")
        self.worker = OperatorWorker(
            mission=mission,
            done_phrase=self.done_phrase.get().strip(),
            max_turns=max_turns,
            interval_seconds=interval,
            logger=self.write_log,
            resume=self.resume_var.get(),
            conversation_url=chat_url,
        )
        self.worker.start()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

    def confirm_page(self):
        if self.worker and self.worker.is_alive():
            self.worker.confirm_page()
            self.confirm_btn.configure(state="disabled")
            self.write_log("تأیید صفحه ثبت شد.")

    def stop(self):
        if self.worker:
            self.worker.stop()
            self.write_log("درخواست توقف ثبت شد؛ پس از پایان عملیات جاری متوقف می‌شود.")

    def _poll_logs(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                if msg == "__PAGE_READY__":
                    self.confirm_btn.configure(state="normal")
                    msg = "صفحه گفت‌وگو آماده است؛ حالا «تأیید صفحه و ادامه» را بزن."
                if msg == "__LIVE_CLEAR__":
                    self.live_answer.configure(state="normal")
                    self.live_answer.delete("1.0", "end")
                    self.live_answer.insert("1.0", "منتظر شروع پاسخ ChatGPT...")
                    self.live_answer.configure(state="disabled")
                    continue
                if str(msg).startswith("__LIVE_TEXT__"):
                    live_text = str(msg)[len("__LIVE_TEXT__"):]
                    self.live_answer.configure(state="normal")
                    self.live_answer.delete("1.0", "end")
                    self.live_answer.insert("1.0", live_text)
                    self.live_answer.see("end")
                    self.live_answer.configure(state="disabled")
                    continue
                self.log.configure(state="normal")
                self.log.insert("end", msg + "\n")
                self.log.see("end")
                self.log.configure(state="disabled")
        except queue.Empty:
            pass
        if self.worker and not self.worker.is_alive():
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            self.confirm_btn.configure(state="disabled")
        self.root.after(500, self._poll_logs)

    def close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("خروج", "اپراتور در حال اجراست. متوقف و خارج می‌شوی؟"):
                return
            self.worker.stop()
        self.root.destroy()

def run_app():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
