"""مساعد التفعيل: يعرض أسماء المشتركين من ملف الإكسل حسب اللون،
وعند الضغط على اسم يكتبه تلقائياً في حقل "بحث عن مشترك" في برنامج الاشتراكات."""
import json
import logging
import logging.handlers
import os
import sys
import time
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk

import shell_integration
import winput
from activation import STEPS, Sequence, Stopped
from excel_reader import (BLUE, GREEN, LABELS, NONE, RED, YELLOW, ExcelError,
                          load_subscribers, normalize_ar, shorten_name)

VERSION = "2.0"
APP_TITLE = "مساعد التفعيل"
ROW_BG = {GREEN: "#E5F6EE", RED: "#FCE8E8", BLUE: "#E6F1FF", YELLOW: "#FFF3D8", NONE: "#FFFFFF"}
WORD_CHOICES = {"الاسم كاملاً": 0, "أول كلمة": 1, "أول كلمتين": 2, "أول 3 كلمات": 3}

log = logging.getLogger("activator")


def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "ActivatorHelper")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = os.path.expanduser("~")
    return folder


def setup_logging():
    try:
        h = logging.handlers.RotatingFileHandler(os.path.join(data_dir(), "activator.log"),
                                                 maxBytes=300_000, backupCount=2, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
        log.setLevel(logging.INFO)
    except Exception:
        pass


def config_path():
    return os.path.join(data_dir(), "config.json")


def load_config():
    try:
        with open(config_path(), encoding="utf-8") as f:
            cfg = json.load(f)
            return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def save_config(cfg):
    try:
        tmp = config_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, config_path())
    except Exception:
        log.exception("save_config failed")


def request_path():
    return os.path.join(data_dir(), "open_request.txt")


def send_to_running_instance(path):
    tmp = request_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(path)
    os.replace(tmp, request_path())


def done_key(it):
    return "%s|%s" % (it["name"], it["sub"])


class App:
    def __init__(self, root, initial_file=None):
        self.root = root
        self.cfg = load_config()
        self.items = []
        self.done = set(self.cfg.get("done", []))
        self.hwnd = None          # نافذة برنامج الاشتراكات (في الذاكرة فقط)
        self.busy = False
        self.file_mtime = None

        root.title("%s %s" % (APP_TITLE, VERSION))
        self.scale = max(1, root.winfo_fpixels("1i") / 96)
        size = "%dx%d" % (self.px(370), self.px(398))
        try:
            root.geometry(self.cfg.get("compact_geometry", size))
        except tk.TclError:
            root.geometry(size)
        root.minsize(self.px(315), self.px(235))
        root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self.on_tk_error

        self.build_ui()
        if initial_file:
            self.load(initial_file)
        else:
            last = self.cfg.get("last_file")
            if last and os.path.exists(last):
                self.load(last, quiet=True)
        self.root.after(2000, self.watch_file)
        self.root.after(700, self.poll_requests)

    # ------------------------------------------------------------ واجهة
    def build_ui(self):
        root = self.root
        self.bg, self.ink, self.teal = "#F4F7FA", "#14283D", "#00756A"
        root.configure(bg=self.bg)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=self.bg, foreground=self.ink)
        style.configure("Treeview", rowheight=self.px(31), background="white",
                        fieldbackground="white", borderwidth=0, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", background="#E3EBF2", foreground=self.ink,
                        relief="flat", padding=4, font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#166961")], foreground=[("selected", "white")])
        style.configure("TButton", padding=(6, 4), borderwidth=0, background="#E2EBF1")
        style.map("TButton", background=[("active", "#D3E2ED")])
        style.configure("Accent.TButton", background=self.teal, foreground="white")
        style.map("Accent.TButton", background=[("active", "#005D54")])
        style.configure("TEntry", padding=5)
        style.configure("TCombobox", padding=4)
        self.filter_var = tk.StringVar(value=self.cfg.get("filter", GREEN))
        self.search_var = tk.StringVar()
        self.send_var = tk.StringVar(value=self.cfg.get("send", "name"))
        self.words_var = tk.StringVar(value=self.cfg.get("words", "الاسم كاملاً"))
        if self.words_var.get() not in WORD_CHOICES:
            self.words_var.set("الاسم كاملاً")
        self.method_var = tk.StringVar(value=self.cfg.get("method", "type"))
        self.enter_var = tk.BooleanVar(value=bool(self.cfg.get("enter", True)))
        self.top_var = tk.BooleanVar(value=bool(self.cfg.get("topmost", True)))
        self.auto_var = tk.BooleanVar(value=bool(self.cfg.get("auto", False)))
        self.aliases = [tk.StringVar(value=x) for x in self.cfg.get("aliases", [""]*5)]
        self.sequence = None
        self.calibrating = False
        self.settings_win = None
        self.details_win = None

        self.panel = ttk.Frame(root, padding=(8, 7, 8, 4))
        self.panel.pack(fill="both", expand=True)
        top = ttk.Frame(self.panel)
        top.pack(fill="x")
        ttk.Button(top, text="فتح إكسل", style="Accent.TButton", width=10,
                   command=self.open_file).pack(side="right")
        self.pos_label = ttk.Button(top, width=13, command=self.calibrate)
        self.pos_label.pack(side="right", padx=4)
        self.update_pos_label()
        ttk.Button(top, text="الإعدادات", width=9, command=self.settings).pack(side="left")

        row = ttk.Frame(self.panel)
        row.pack(fill="x", pady=(7, 3))
        self.colors = {k: name.split(" -")[0] for k, name in LABELS.items()}
        self.colors["all"] = "الكل"
        self.color = ttk.Combobox(row, state="readonly", values=list(self.colors.values()),
                                  width=9, justify="right")
        self.color.set(self.colors.get(self.filter_var.get(), "الكل"))
        self.color.pack(side="left", padx=(0, 5))
        self.color.bind("<<ComboboxSelected>>", self.change_color)
        ttk.Label(row, text="بحث").pack(side="right", padx=(5, 0))
        search = ttk.Entry(row, textvariable=self.search_var, width=10, justify="right")
        search.pack(side="right", fill="x", expand=True)
        root.bind("<Control-f>", lambda e: search.focus_set())

        mode = ttk.Frame(self.panel)
        mode.pack(fill="x", pady=(2, 6))
        ttk.Checkbutton(mode, text="متابعة إلى بطاقة التفعيل", variable=self.auto_var,
                        command=self.mode_changed).pack(side="right")
        self.count = ttk.Label(mode, foreground=self.teal, font=("Segoe UI", 9, "bold"))
        self.count.pack(side="left")
        self.status = ttk.Label(self.panel, text="افتح ملف إكسل للبدء", anchor="e",
                                foreground="#405970", font=("Segoe UI", 9))
        self.status.pack(side="bottom", fill="x", pady=(4, 0))
        body = ttk.Frame(self.panel)
        body.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(body, columns=("notes", "name"), show="headings", selectmode="browse")
        for c, t, w in (("notes", "الملاحظات", 147), ("name", "اسم المشترك", 181)):
            self.tree.heading(c, text=t, anchor="e")
            self.tree.column(c, width=self.px(w), minwidth=self.px(90), anchor="e", stretch=True)
        for key, bg in ROW_BG.items():
            self.tree.tag_configure(key, background=bg)
        self.tree.tag_configure("done", background="#E7EDF2", foreground="#60778A")
        sb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="left", fill="y")
        self.tree.pack(side="right", fill="both", expand=True)
        self.tree.bind("<ButtonRelease-1>", self.on_click)
        self.tree.bind("<Return>", self.on_click)
        self.tree.bind("<Button-3>", self.toggle_done)
        self.search_var.trace_add("write", lambda *a: self.refresh())
        self.running = ttk.Frame(root, padding=5)
        ttk.Button(self.running, text="إيقاف", width=7, command=self.cancel).pack(side="left")
        self.progress = ttk.Label(self.running, anchor="e", foreground=self.teal)
        self.progress.pack(side="right", fill="x", expand=True)
        root.bind("<Escape>", lambda e: self.cancel())

    def px(self, value):
        return round(value * self.scale)

    def mode_changed(self):
        if self.auto_var.get():
            self.enter_var.set(True)
            self.set_status("اضغط الاسم للمتابعة • الملاحظة للتفاصيل")
        else:
            self.set_status("البحث فقط")

    def change_color(self, _event):
        self.filter_var.set(list(self.colors)[self.color.current()])
        self.refresh()

    def details(self, it):
        if self.details_win and self.details_win.winfo_exists():
            self.details_win.destroy()
        win = self.details_win = tk.Toplevel(self.root)
        win.title("تفاصيل المشترك")
        win.transient(self.root)
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=it["name"], font=("Segoe UI", 12, "bold"),
                  anchor="e", wraplength=self.px(300)).pack(fill="x")
        ttk.Label(frame, text="   •   ".join(filter(None, [it["sub"], it["phone"]])),
                  foreground=self.teal, anchor="e").pack(fill="x", pady=5)
        note = tk.Text(frame, wrap="word", font=("Segoe UI", 11), width=34, height=6,
                       borderwidth=0, padx=7, pady=7, fg=self.ink)
        note.tag_configure("right", justify="right")
        note.insert("1.0", it["notes"] or "لا توجد ملاحظات", "right")
        note.config(state="disabled")
        note.pack(fill="both", expand=True)
        ttk.Button(frame, text="إغلاق", command=win.destroy).pack(pady=(7, 0))
        win.bind("<Escape>", lambda e: win.destroy())

    def settings(self):
        if self.settings_win and self.settings_win.winfo_exists():
            self.settings_win.lift()
            return
        win = self.settings_win = tk.Toplevel(self.root)
        win.title("الإعدادات")
        win.transient(self.root)
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        for var, values in ((self.send_var, [("اسم المشترك", "name"), ("اسم الاشتراك", "sub")]),
                            (self.method_var, [("كتابة مباشرة", "type"), ("لصق Ctrl+V", "paste")])):
            line = ttk.Frame(box)
            line.pack(fill="x", pady=3)
            for text, value in values:
                ttk.Radiobutton(line, text=text, value=value, variable=var).pack(side="right", padx=5)
            if var is self.send_var:
                ttk.Combobox(box, textvariable=self.words_var, values=list(WORD_CHOICES),
                             state="readonly", justify="right").pack(fill="x", pady=3)
        ttk.Checkbutton(box, text="ضغط Enter بعد البحث", variable=self.enter_var,
                        command=self.enter_changed).pack(anchor="e")
        ttk.Checkbutton(box, text="فوق كل النوافذ", variable=self.top_var,
                        command=lambda: self.root.attributes("-topmost", self.top_var.get())).pack(anchor="e")
        ttk.Separator(box).pack(fill="x", pady=6)
        ttk.Label(box, text="تسميات بديلة للأزرار (اختياري)", foreground=self.teal,
                  font=("Segoe UI", 10, "bold")).pack(anchor="e")
        for i, step in enumerate(STEPS):
            line = ttk.Frame(box)
            line.pack(fill="x", pady=2)
            ttk.Label(line, text=step[0], anchor="e", width=19).pack(side="right")
            ttk.Entry(line, textvariable=self.aliases[i], width=17, justify="right").pack(side="left")
        ttk.Separator(box).pack(fill="x", pady=6)
        buttons = [("تحديث الملف", self.reload), ("مسح العلامات", self.clear_done), ("السجل", self.open_log)]
        if winput.IS_WIN:
            buttons.append(("فتح باستخدام", self.register_shell))
            if not winput.is_admin():
                buttons.append(("تشغيل كمسؤول", self.run_as_admin))
        buttons.append(("حفظ وإغلاق", lambda: (self.on_close(save_only=True), win.destroy())))
        grid = ttk.Frame(box)
        grid.pack(fill="x")
        grid.columnconfigure((0, 1), weight=1)
        for i, (title, action) in enumerate(buttons):
            ttk.Button(grid, text=title, command=action).grid(row=i//2, column=i%2, sticky="ew", padx=2, pady=2)

    def enter_changed(self):
        if not self.enter_var.get():
            self.auto_var.set(False)

    def set_status(self, text):
        self.status.config(text=text, wraplength=max(self.px(270), self.root.winfo_width() - 22))

    def update_pos_label(self):
        self.pos_label.config(text="تغيير الحقل" if self.cfg.get("target") else "تحديد الحقل")

    # ------------------------------------------------------------ الملف
    def open_file(self):
        path = filedialog.askopenfilename(title="اختر ملف الإكسل",
                                          filetypes=[("Excel", "*.xlsx *.xlsm"), ("All", "*.*")])
        if path:
            self.load(path)

    def reload(self):
        p = self.cfg.get("last_file")
        if p:
            self.load(p)
        else:
            self.open_file()

    def load(self, path, quiet=False):
        try:
            items = load_subscribers(path)
            self.file_mtime = os.path.getmtime(path)
        except ExcelError as e:
            if not quiet:
                messagebox.showerror(APP_TITLE, str(e))
            self.set_status("⚠ " + str(e).splitlines()[0])
            return False
        except Exception as e:
            log.exception("load failed")
            if not quiet:
                messagebox.showerror(APP_TITLE, "تعذر قراءة الملف:\n%s" % e)
            return False
        self.items = items
        self.cfg["last_file"] = path
        self.root.title("%s %s - %s" % (APP_TITLE, VERSION, os.path.basename(path)))
        log.info("loaded %s rows=%d", path, len(items))
        self.refresh()
        return True

    def register_shell(self):
        exe = shell_integration.current_exe_path()
        if any(s in exe.lower() for s in ("whatsapp", "\\temp\\", "/temp/")):
            messagebox.showwarning(APP_TITLE, "البرنامج يعمل من مجلد مؤقت:\n%s\n\nانقل المجلد إلى سطح المكتب "
                                              "أو أي مكان ثابت ثم أعد الضغط على الزر." % exe)
            return
        try:
            shell_integration.register_open_with(APP_TITLE, icon=exe)
        except Exception as e:
            log.exception("register failed")
            messagebox.showerror(APP_TITLE, "تعذر الربط:\n%s" % e)
            return
        messagebox.showinfo(APP_TITLE, "تم! الآن:\nزر الماوس الأيمن على أي ملف إكسل ← فتح في %s\n(أو: فتح باستخدام ← %s)\n\n"
                                       "(اختر «دائماً» إذا أردته الافتراضي لكل ملفات إكسل.)\n"
                                       "أو اسحب الملف وأفلته على أيقونة البرنامج.\n\n"
                                       "إذا نقلت البرنامج لمكان آخر أعد الضغط على هذا الزر." % (APP_TITLE, APP_TITLE))

    def poll_requests(self):
        """استلام ملف أُرسل من نسخة ثانية للبرنامج (فتح ملف إكسل بينما البرنامج يعمل)."""
        try:
            p = request_path()
            if not self.busy and os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    path = f.read().strip()
                os.remove(p)
                if path and os.path.isfile(path):
                    self.load(path)
                    self.root.deiconify()
                    self.root.lift()
                    self.set_status("📂 تم فتح: " + os.path.basename(path))
        except Exception:
            log.exception("poll_requests")
        self.root.after(700, self.poll_requests)

    def watch_file(self):
        """إعادة تحميل الملف تلقائياً عند حفظه من إكسل."""
        try:
            p = self.cfg.get("last_file")
            if not self.busy and p and os.path.exists(p) and self.file_mtime and os.path.getmtime(p) != self.file_mtime:
                if self.load(p, quiet=True):
                    self.set_status("🔄 تم تحديث الملف تلقائياً")
                else:
                    self.file_mtime = os.path.getmtime(p)  # لا نكرر المحاولة على ملف تالف
        except Exception:
            log.exception("watch_file")
        self.root.after(2000, self.watch_file)

    def refresh(self):
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        f = self.filter_var.get()
        q = normalize_ar(self.search_var.get())
        shown = 0
        for i, it in enumerate(self.items):
            if f != "all" and it["color"] != f:
                continue
            if q and q not in normalize_ar(it["name"]) and q not in normalize_ar(it["sub"]) and q not in it["phone"] and q not in normalize_ar(it["notes"]):
                continue
            shown += 1
            is_done = done_key(it) in self.done
            self.tree.insert("", "end", iid=str(i), tags=("done" if is_done else it["color"],),
                             values=(" ".join(it["notes"].split()) or "—", ("✓ " if is_done else "") + it["name"]))
        self.count.config(text="%d مشترك" % shown)
        self.set_status("اضغط الاسم للبحث • الملاحظة للتفاصيل" if shown else "لا توجد نتائج • جرّب اختيار الكل")

    # ------------------------------------------------------------ تحديد الحقل
    def calibrate(self):
        if not messagebox.askokcancel(
                APP_TITLE,
                "بعد الضغط على موافق: ضع مؤشر الماوس فوق حقل (بحث عن مشترك) في برنامج الاشتراكات "
                "واتركه هناك لمدة 4 ثواني.\n(لا تضغط، فقط ضع المؤشر)"):
            return
        self.calibrating = True
        self._countdown(4)

    def _countdown(self, n):
        if n > 0:
            self.pos_label.config(text="المؤشر… %d" % n, state="disabled")
            self.root.after(1000, lambda: self._countdown(n - 1))
            return
        self.calibrating = False
        self.pos_label.config(state="normal")
        self._capture_target()

    def _capture_target(self):
        x, y = winput.get_cursor()
        hwnd = winput.root_at(x, y)
        if not hwnd or winput.window_pid(hwnd) == winput.own_pid():
            self.update_pos_label()
            messagebox.showwarning(APP_TITLE, "المؤشر كان فوق نافذة المساعد نفسها.\n"
                                              "ضع المؤشر فوق حقل البحث في برنامج الاشتراكات وأعد المحاولة.")
            return
        l, t, r, b = winput.window_rect(hwnd)
        w, h = max(1, r - l), max(1, b - t)
        self.cfg["target"] = {
            "title": winput.window_title(hwnd), "cls": winput.window_class(hwnd),
            "size": [w, h], "rel": [x - l, y - t], "frac": [(x - l) / w, (y - t) / h],
        }
        self.hwnd = hwnd
        save_config(self.cfg)
        log.info("calibrated %s", self.cfg["target"])
        self.update_pos_label()
        msg = "تم حفظ مكان الحقل في نافذة:\n%s" % (self.cfg["target"]["title"] or self.cfg["target"]["cls"])
        if not winput.is_admin() and winput.hwnd_is_elevated(hwnd):
            msg += ("\n\n⚠ برنامج الاشتراكات يعمل كمسؤول (Administrator)، وويندوز يمنع الكتابة فيه.\n"
                    "اضغط زر (🛡 تشغيل كمسؤول).")
        messagebox.showinfo(APP_TITLE, msg)

    def resolve_target(self):
        """يرجع (hwnd, x, y) لحقل البحث الحالي أو None."""
        t = self.cfg.get("target")
        if not t:
            return None
        hwnd = self.hwnd
        if not (winput.is_window(hwnd) and winput.window_title(hwnd) == t.get("title")):
            hwnd = winput.find_window(t.get("title", ""), t.get("cls", ""))
            self.hwnd = hwnd
        if (not hwnd or winput.window_class(hwnd) != t["cls"] or not t["title"]
                or winput.window_title(hwnd) != t["title"]):
            return None
        l, tp, r, b = winput.window_rect(hwnd)
        w, h = max(1, r - l), max(1, b - tp)
        if [w, h] == list(t.get("size", [])):
            x, y = l + t["rel"][0], tp + t["rel"][1]
        else:  # تغيّر حجم النافذة: نستعمل النسبة
            x, y = l + t["frac"][0] * w, tp + t["frac"][1] * h
        return hwnd, int(x), int(y)

    # ------------------------------------------------------------ الإرسال
    def on_click(self, event=None):
        if event is not None and event.type == tk.EventType.ButtonRelease:
            if self.tree.identify_region(event.x, event.y) != "cell":
                return
            iid = self.tree.identify_row(event.y)
        else:
            iid = self.tree.focus()
        if not iid or self.busy:
            return
        it = self.items[int(iid)]
        if (event is not None and event.type == tk.EventType.ButtonRelease
                and self.tree.identify_column(event.x) == "#1"):
            self.details(it)
            return
        text = it["sub"] if self.send_var.get() == "sub" and it["sub"] else \
            shorten_name(it["name"], WORD_CHOICES.get(self.words_var.get(), 0))
        self.tree.selection_set(iid)
        self.root.after(30, lambda: self.send(it, iid, text))

    def send(self, it, iid, text):
        if self.busy or self.calibrating or not self.tree.exists(iid) or self.items[int(iid)] is not it:
            return
        auto = self.auto_var.get()
        if auto and (done_key(it) in self.done or it["color"] != GREEN):
            if not messagebox.askokcancel(APP_TITLE, "الاسم معلّم مسبقاً أو غير أخضر. متابعة خطوات البطاقة؟\n" + it["name"]):
                return
        self.busy = True
        try:
            if auto:
                self.enter_var.set(True)
                self.fold()
            if not self.deliver(text):
                return
            if auto:
                self.sequence = Sequence(self.hwnd, it, [a.get() for a in self.aliases])
                self.active_row = (it, iid)
                self.root.after(350, self.advance)
            else:
                self.mark_row(it, iid)
                self.set_status("أُرسل للبحث • " + text)
        except Exception as e:
            log.exception("deliver failed")
            messagebox.showerror(APP_TITLE, "تعذّر بدء العملية:\n%s" % e)
        finally:
            if not self.sequence:
                self.restore()

    def mark_row(self, it, iid):
        self.done.add(done_key(it))
        self.refresh()
        if self.tree.exists(iid):
            self.tree.selection_set(iid)
            self.tree.see(iid)

    def fold(self):
        for win in (self.details_win, self.settings_win):
            if win and win.winfo_exists():
                win.destroy()
        self.old_geometry = self.root.geometry()
        self.panel.pack_forget()
        self.running.pack(fill="both", expand=True)
        self.progress.config(text="جارٍ البحث…")
        self.root.minsize(self.px(260), self.px(42))
        self.root.geometry("%dx%d" % (self.px(310), self.px(48)))
        self.root.update_idletasks()

    def restore(self):
        self.busy = False
        if hasattr(self, "old_geometry"):
            self.running.pack_forget()
            self.panel.pack(fill="both", expand=True)
            self.root.minsize(self.px(315), self.px(235))
            self.root.geometry(self.old_geometry)
            del self.old_geometry

    def cancel(self):
        if self.sequence:
            self.finish("توقّفت المتابعة بطلبك.")

    def finish(self, msg):
        seq, self.sequence = self.sequence, None
        try:
            seq.reader.close()
        finally:
            self.restore()
            self.set_status(msg)

    def advance(self):
        seq = self.sequence
        if not seq:
            return
        try:
            index = seq.index
            self.progress.config(text="%d / 5   %s" % (index+1, STEPS[index][0]))
            if seq.tick():
                self.mark_row(*self.active_row)
                self.finish("ضُغط زر بطاقة التفعيل • راجع النتيجة")
                return
            self.root.after(350 if seq.index != index else 105, self.advance)
        except Stopped as e:
            self.finish("توقف عند " + STEPS[seq.index][0] + " • " + str(e))
        except Exception:
            log.exception("activation stopped")
            self.finish("تعذّرت متابعة الخطوات. راجع السجل.")

    def deliver(self, text):
        """يكتب النص في حقل البحث. يرجع True عند النجاح."""
        if not winput.IS_WIN:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.set_status("تم نسخ: " + text)
            return False
        if not self.cfg.get("target"):
            winput.set_clipboard(text)
            messagebox.showwarning(APP_TITLE, "تم نسخ الاسم فقط.\nاضغط (🎯 تحديد حقل البحث) أولاً "
                                              "حتى يكتب البرنامج الاسم تلقائياً.")
            return False
        target = self.resolve_target()
        if not target:
            winput.set_clipboard(text)
            messagebox.showwarning(APP_TITLE, "لم أجد نافذة برنامج الاشتراكات.\n"
                                              "افتح البرنامج ثم حاول مجدداً، أو أعد (🎯 تحديد حقل البحث).\n"
                                              "الاسم منسوخ، الصقه بـ Ctrl+V.")
            return False
        hwnd, x, y = target
        if not winput.is_admin() and winput.hwnd_is_elevated(hwnd):
            winput.set_clipboard(text)
            messagebox.showwarning(APP_TITLE, "برنامج الاشتراكات يعمل كمسؤول، وويندوز يمنع الكتابة فيه.\n"
                                              "اضغط زر (🛡 تشغيل كمسؤول).\nالاسم منسوخ، الصقه بـ Ctrl+V.")
            return False

        old = winput.get_cursor()
        if not winput.force_foreground(hwnd):
            messagebox.showwarning(APP_TITLE, "تعذّر إظهار نافذة الاشتراكات.")
            return False
        time.sleep(0.12)

        def focused():
            return winput.user32.GetForegroundWindow() == hwnd and winput.root_at(x, y) == hwnd

        if not focused():
            messagebox.showwarning(APP_TITLE, "حقل البحث مغطّى. حرّك النافذة وحاول مجدداً.")
            return False
        paste = self.method_var.get() == "paste"
        if paste and not winput.set_clipboard(text):
            raise RuntimeError("تعذّر النسخ إلى الحافظة.")
        try:
            if not winput.click(x, y, allowed=(hwnd,)):
                raise RuntimeError("تعذّر النقر داخل حقل البحث.")
            time.sleep(0.2)
            if not focused():
                raise RuntimeError("تغيّرت نافذة البحث.")
            ok = (winput.hotkey(winput.VK_CONTROL, winput.VK_A) and winput.press(winput.VK_DELETE)
                  and winput.press(winput.VK_END) and winput.hotkey(winput.VK_SHIFT, winput.VK_HOME)
                  and winput.press(winput.VK_DELETE))
            time.sleep(0.05)
            if ok and focused():
                ok = winput.hotkey(winput.VK_CONTROL, winput.VK_V) if paste else winput.type_unicode(text)
            else:
                ok = False
            if ok and self.enter_var.get():
                time.sleep(0.15)
                ok = focused() and winput.press(winput.VK_RETURN)
            time.sleep(0.05)
        finally:
            winput.set_cursor(*old)
        if not ok:
            messagebox.showwarning(APP_TITLE, "توقفت الكتابة، تحقّق من حقل البحث.")
        return bool(ok)

    # ------------------------------------------------------------ متفرقات
    def toggle_done(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        k = done_key(self.items[int(iid)])
        self.done.symmetric_difference_update({k})
        self.refresh()

    def clear_done(self):
        self.done.clear()
        self.refresh()

    def run_as_admin(self):
        self.on_close(save_only=True)
        winput.release_instance()  # حتى تقبل النسخة الجديدة بالتشغيل
        if winput.relaunch_as_admin():
            self.root.destroy()
        else:
            winput.single_instance()
            messagebox.showwarning(APP_TITLE, "لم تتم الموافقة على التشغيل كمسؤول.")

    def open_log(self):
        try:
            os.startfile(os.path.join(data_dir(), "activator.log"))  # noqa
        except Exception:
            messagebox.showinfo(APP_TITLE, "ملف السجل:\n" + os.path.join(data_dir(), "activator.log"))

    def on_tk_error(self, exc, val, tb):
        log.error("tk error\n%s", "".join(traceback.format_exception(exc, val, tb)))
        self.set_status("⚠ خطأ: %s" % val)

    def on_close(self, save_only=False):
        if self.sequence:
            self.cancel()
        self.cfg.update(filter=self.filter_var.get(), send=self.send_var.get(), enter=self.enter_var.get(),
                        method=self.method_var.get(), words=self.words_var.get(), topmost=self.top_var.get(),
                        compact_geometry=self.root.geometry(), done=sorted(self.done),
                        auto=self.auto_var.get(), aliases=[v.get().strip() for v in self.aliases])
        save_config(self.cfg)
        if not save_only:
            self.root.destroy()


def main():
    setup_logging()
    file_arg = shell_integration.find_file_arg(sys.argv[1:])
    if winput.IS_WIN:
        try:  # دقة صحيحة لإحداثيات الماوس على الشاشات المكبّرة
            ctypes_ = __import__("ctypes")
            ctypes_.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        if not winput.single_instance():
            if file_arg:
                send_to_running_instance(file_arg)  # النسخة العاملة ستفتح الملف
            else:
                root = tk.Tk()
                root.withdraw()
                messagebox.showinfo(APP_TITLE, "البرنامج يعمل بالفعل.")
            return
    root = tk.Tk()
    App(root, initial_file=file_arg)
    log.info("started v%s admin=%s", VERSION, winput.is_admin() if winput.IS_WIN else "-")
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        setup_logging()
        log.exception("fatal")
        raise
