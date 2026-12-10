import tkinter as tk
from tkinter import ttk, messagebox
import threading
import queue
import logging
import os
from pathlib import Path
from .worker import OperatorWorker


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("PersiaCoder GPT Chat Bot | ربات خودکار گفت‌وگوی ChatGPT")
        self.root.geometry("900x780")
        self.root.minsize(780, 650)
        self.worker = None
        self.log_queue = queue.Queue()
        self._live_lock = threading.Lock()
        self._pending_live_text = None
        self._closing = False
        self.log_dir = Path(__file__).resolve().parents[1] / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_file = self.log_dir / "operator.log"
        self.previous_log_file = self.log_dir / "operator.previous.log"
        self.file_logger = logging.getLogger("ai_auto_operator")
        self.file_logger.setLevel(logging.INFO)
        self.file_logger.propagate = False
        self._reset_file_logger()
        self._configure_typography()
        self._build()
        self.write_log("PersiaCoder GPT Chat Bot اجرا شد. فایل گزارش فعال است.")

    def _configure_typography(self):
        # Explicit fonts prevent Windows theme/DPI defaults from shrinking Persian text.
        self.font_regular = ("Segoe UI", 11)
        self.font_medium = ("Segoe UI", 11, "bold")
        self.font_heading = ("Segoe UI", 19, "bold")
        self.font_editor = ("Segoe UI", 12)
        self.font_output = ("Segoe UI", 11)
        self.root.option_add("*Font", self.font_regular)
        style = ttk.Style(self.root)
        style.configure(".", font=self.font_regular)
        style.configure("TLabel", font=self.font_regular)
        style.configure("TButton", font=self.font_medium, padding=(10, 7))
        style.configure("TCheckbutton", font=self.font_regular)
        style.configure("TEntry", font=self.font_regular, padding=6)
        style.configure("TSpinbox", font=self.font_regular, padding=5)

    def _reset_file_logger(self):
        for old_handler in self.file_logger.handlers[:]:
            self.file_logger.removeHandler(old_handler)
            old_handler.flush()
            old_handler.close()
        handler = logging.FileHandler(self.log_file, mode="a", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        self.file_logger.addHandler(handler)

    def _begin_run_log(self):
        # Keep exactly the current and immediately previous execution logs.
        for old_handler in self.file_logger.handlers[:]:
            self.file_logger.removeHandler(old_handler)
            old_handler.flush()
            old_handler.close()
        try:
            if self.previous_log_file.exists():
                self.previous_log_file.unlink()
            if self.log_file.exists():
                os.replace(self.log_file, self.previous_log_file)
        except OSError as exc:
            self.log_queue.put(f"هشدار: چرخش فایل گزارش انجام نشد: {exc}")
        handler = logging.FileHandler(self.log_file, mode="w", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        self.file_logger.addHandler(handler)

    def _build(self):
        main = ttk.Frame(self.root, padding=18)
        main.pack(fill="both", expand=True)

        header = ttk.Frame(main)
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(header, text="PersiaCoder GPT Chat Bot", font=self.font_heading).pack(anchor="w")
        ttk.Label(
            header,
            text="اپراتور هوشمند برای کار پیوسته با ChatGPT • بدون نیاز به API Key",
            foreground="#23845b",
            font=self.font_regular,
        ).pack(anchor="w", pady=(4, 0))

        ttk.Label(main, text="متن مأموریت", font=self.font_medium).pack(anchor="w")
        ttk.Label(
            main,
            text="متنی که در هر نوبت برای ChatGPT ارسال می‌شود:",
            foreground="#64748b",
        ).pack(anchor="w", pady=(2, 4))
        self.mission = tk.Text(
            main, height=5, wrap="word", font=self.font_editor,
            padx=10, pady=9, undo=True, relief="solid", borderwidth=1,
            background="#ffffff", foreground="#17212b",
            insertbackground="#17212b",
        )
        self.mission.pack(fill="x", pady=(0, 12))
        self.mission.insert("1.0", "ادامه بده")

        ttk.Label(main, text="لینک گفت‌وگوی ChatGPT", font=self.font_medium).pack(anchor="w")
        url_row = ttk.Frame(main)
        url_row.pack(fill="x", pady=(4, 10))
        self.chat_url = ttk.Entry(url_row)
        self.chat_url.pack(side="left", fill="x", expand=True)
        self.chat_url.insert(0, "https://chatgpt.com/")
        ttk.Button(url_row, text="چسباندن لینک", command=self.paste_chat_url).pack(side="left", padx=(8, 0))

        options = ttk.Frame(main)
        options.pack(fill="x", pady=(0, 8))
        self.resume_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            options, text="بازیابی وضعیت اجرای قبلی همین مأموریت",
            variable=self.resume_var,
        ).pack(side="right", anchor="e")
        interval_row = ttk.Frame(main)
        interval_row.pack(fill="x", pady=(2, 8))
        ttk.Label(interval_row, text="فاصله پایش زنده صفحه (ثانیه):").pack(side="right")
        self.check_interval_var = tk.StringVar(value="2")
        self.check_interval_entry = ttk.Spinbox(
            interval_row, from_=1, to=10, increment=1,
            textvariable=self.check_interval_var, width=7,
        )
        self.check_interval_entry.pack(side="right", padx=(8, 0))

        help_text = (
            "روش استفاده: لینک مکالمه را وارد کن و شروع را بزن. متن مأموریت "
            "(پیش‌فرض «ادامه بده») ارسال می‌شود. اپراتور پاسخ را زنده می‌خواند، "
            "هنگام تولید صبر می‌کند و پس از آماده‌شدن صفحه همان متن را دوباره می‌فرستد. "
            "در صورت محدودیت حساب یا تأیید امنیتی، باید مانع را دستی رفع کنی."
        )
        ttk.Label(main, text=help_text, wraplength=840, justify="right",
                  foreground="#64748b").pack(fill="x", pady=(0, 10))

        buttons = ttk.Frame(main)
        buttons.pack(fill="x", pady=(0, 10))
        self.start_btn = ttk.Button(buttons, text="شروع / اتصال به ChatGPT", command=self.start)
        self.start_btn.pack(side="right", padx=(0, 8))
        self.stop_btn = ttk.Button(buttons, text="توقف", command=self.stop, state="disabled")
        self.stop_btn.pack(side="right")
        ttk.Button(buttons, text="باز کردن فایل گزارش", command=self.open_log).pack(side="left")
        ttk.Button(buttons, text="کپی گزارش", command=self.copy_log).pack(side="left", padx=(8, 0))

        ttk.Label(main, text="پاسخ زنده ChatGPT", font=self.font_medium).pack(anchor="w", pady=(4, 4))
        self.live_answer = tk.Text(
            main, height=9, wrap="word", state="disabled", font=self.font_output,
            padx=10, pady=9, spacing1=2, spacing3=2,
            bg="#101820", fg="#e8eef2", insertbackground="#e8eef2",
            relief="flat",
        )
        self.live_answer.pack(fill="both", expand=True)

        ttk.Label(main, text="گزارش اجرا", font=self.font_medium).pack(anchor="w", pady=(10, 4))
        self.log = tk.Text(
            main, height=6, wrap="word", state="disabled", font=self.font_output,
            padx=10, pady=8, spacing1=2,
            bg="#17232d", fg="#d8e2e9", insertbackground="#d8e2e9",
            relief="flat",
        )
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
        message = str(msg)
        if message.startswith("__LIVE_TEXT__"):
            with self._live_lock:
                self._pending_live_text = message[len("__LIVE_TEXT__"):]
            return
        if not message.startswith("__LIVE_CLEAR__"):
            try:
                self.file_logger.info(message.replace("\\n", " | "))
            except Exception:
                pass
        self.log_queue.put(message)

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
        mission = self.mission.get("1.0", "end").strip() or "ادامه بده"
        chat_url = self.chat_url.get().strip()
        if not (chat_url.startswith("https://chatgpt.com/") or chat_url.startswith("https://chat.openai.com/")):
            messagebox.showwarning("لینک نامعتبر", "لینک باید با https://chatgpt.com/ یا https://chat.openai.com/ شروع شود.")
            return
        if not mission:
            messagebox.showwarning("دستور لازم است", "متن مأموریت را وارد کن.")
            return
        try:
            check_interval_seconds = int(self.check_interval_var.get())
            if not 1 <= check_interval_seconds <= 10:
                raise ValueError
        except ValueError:
            messagebox.showwarning("فاصله نامعتبر", "فاصله پایش باید عددی بین ۱ تا ۱۰ ثانیه باشد.")
            return
        self._begin_run_log()
        self.write_log("=" * 50)
        self.write_log(f"شروع اجرای جدید | Python={__import__('sys').version.split()[0]} | OS={__import__('platform').platform()}")
        self.write_log(f"نشانی مکالمه: {chat_url}")
        self.worker = OperatorWorker(
            mission=mission,
            logger=self.write_log,
            resume=self.resume_var.get(),
            conversation_url=chat_url,
            check_interval_seconds=check_interval_seconds,
        )
        self.worker.start()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

    def stop(self):
        if self.worker:
            self.worker.stop()
            self.write_log("درخواست توقف ثبت شد؛ پس از پایان عملیات جاری متوقف می‌شود.")

    def _poll_logs(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                if msg == "__PAGE_READY__":
                    msg = "صفحه مکالمه آماده است؛ PersiaCoder GPT Chat Bot به‌صورت خودکار ادامه می‌دهد."
                if msg == "__LIVE_CLEAR__":
                    self.live_answer.configure(state="normal")
                    self.live_answer.delete("1.0", "end")
                    self.live_answer.insert("1.0", "منتظر شروع پاسخ ChatGPT...")
                    self.live_answer.configure(state="disabled")
                    continue
                self.log.configure(state="normal")
                self.log.insert("end", msg + "\n")
                self.log.see("end")
                self.log.configure(state="disabled")
        except queue.Empty:
            pass

        with self._live_lock:
            live_text = self._pending_live_text
            self._pending_live_text = None
        if live_text is not None:
            self.live_answer.configure(state="normal")
            self.live_answer.delete("1.0", "end")
            self.live_answer.insert("1.0", live_text)
            self.live_answer.see("end")
            self.live_answer.configure(state="disabled")

        if self.worker and not self.worker.is_alive():
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
        if not self._closing:
            self.root.after(500, self._poll_logs)

    def close(self):
        if self._closing:
            return
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("خروج", "اپراتور در حال اجراست. متوقف و خارج می‌شوی؟"):
                return
            self._closing = True
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="disabled")
            self.write_log("در حال توقف کنترل‌شده و آزادسازی منابع...")
            self.worker.stop()
            self.root.after(150, self._finish_close)
            return
        self._finish_close()

    def _finish_close(self):
        if self.worker and self.worker.is_alive():
            self.root.after(150, self._finish_close)
            return
        try:
            for handler in self.file_logger.handlers[:]:
                handler.flush()
                handler.close()
                self.file_logger.removeHandler(handler)
        finally:
            self.root.destroy()


def run_app():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
