"""ScanToPDF - scan documents (WIA scanners) or import images, then save as one PDF."""
import os
import queue
import tempfile
import threading
import time
import urllib.parse
import webbrowser
import uuid
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from PIL import Image, ImageTk

import ai_lines
import helpbot
import livechat
import tracer
import viewport

WIA_PNG = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
BLUE, GREEN = "#1fa0d8", "#3cb878"
# Where 'Send feedback' goes. Set once as the developer: an email address or a GitHub
# "new issue" link, e.g. "https://github.com/<you>/MetraLab-ScanToCAD/issues/new".
# Users can override it in the chat's settings (gear button).
FEEDBACK_TARGET = ""


def scan_one():
    """Open the Windows scan dialog and return a PIL image (or None if cancelled)."""
    import win32com.client  # Windows only

    dialog = win32com.client.Dispatch("WIA.CommonDialog")
    # DeviceType=1 (scanner), Intent, Bias, Format, AlwaysSelectDevice, UseCommonUI, CancelError
    item = dialog.ShowAcquireImage(1, 0, 0, WIA_PNG, True, True, False)
    if item is None:
        return None
    path = os.path.join(tempfile.gettempdir(), f"scan_{uuid.uuid4().hex}.png")
    item.SaveFile(path)
    try:
        with Image.open(path) as im:
            img = im.copy()
    finally:
        os.remove(path)
    return img


def apply_mode(img, mode):
    img = img.convert("RGB") if img.mode not in ("RGB", "L", "1") else img
    if mode == "Grayscale":
        return img.convert("L")
    if mode == "Black & white":
        return img.convert("L").point(lambda p: 255 if p > 160 else 0).convert("1")
    return img.convert("RGB")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ScanToPDF")
        self.geometry("1100x700")
        self.minsize(760, 480)
        self.pages = []  # list of {"img": PIL.Image, "name": str}
        self._preview_ref = None
        self.zoom, self.pan, self._drag = 1.0, [0.0, 0.0], None
        self._last_idx = None
        self.chat_visible, self._chat_greeted, self._chat_busy = False, False, False
        self._chat_hist, self._chat_q = [], queue.Queue()
        self._view_src = self._view_mode = self._view_img = None
        self._img_box, self._disp_scale = (0, 0, 1, 1), 1.0

        self._build_header()
        self._build_toolbar()
        self._build_tracebar()
        self._build_body()
        self._build_footer()
        self._build_chat()

        self.bind("<Delete>", lambda e: self.delete_page())
        self.bind("<Control-s>", lambda e: self.save_pdf())
        self.bind("<Control-0>", lambda e: self.fit_view())

    # ---------- UI ----------
    def _build_header(self):
        bar = tk.Frame(self, bg="white")
        bar.pack(fill="x")
        f = ("Segoe UI", 22, "bold")
        tk.Label(bar, text="scan", fg=BLUE, bg="white", font=f).pack(side="left", padx=(14, 0), pady=6)
        tk.Label(bar, text="to", fg=GREEN, bg="white", font=f).pack(side="left")
        tk.Label(bar, text="pdf", fg=BLUE, bg="white", font=f).pack(side="left")

    def _build_toolbar(self):
        bar = ttk.Frame(self, padding=6)
        bar.pack(fill="x")
        for text, cmd in [
            ("Scan", self.scan),
            ("Add images…", self.add_images),
            ("Add PDF…", self.add_pdf),
            ("Rotate ⟲", lambda: self.rotate(90)),
            ("Rotate ⟳", lambda: self.rotate(-90)),
            ("Up", lambda: self.move(-1)),
            ("Down", lambda: self.move(1)),
            ("Delete", self.delete_page),
            ("Clear all", self.clear),
        ]:
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=2)

    def _build_tracebar(self):
        row1 = ttk.Frame(self, padding=(6, 0, 6, 2))
        row1.pack(fill="x")
        ttk.Button(row1, text="Trace lines", command=self.trace_page).pack(side="left", padx=2)
        ttk.Button(row1, text="Read text (AI)", command=self.read_text).pack(side="left", padx=2)
        ttk.Button(row1, text="Export DXF…", command=self.export_dxf).pack(side="left", padx=2)
        ttk.Button(row1, text="Vector PDF → DXF…", command=self.vector_pdf_to_dxf).pack(side="left", padx=2)
        ttk.Label(row1, text="Line engine:").pack(side="left", padx=(16, 2))
        self.engine = tk.StringVar(value=ai_lines.CLASSIC)
        ttk.Combobox(row1, textvariable=self.engine, state="readonly", width=22,
                     values=ai_lines.ENGINES).pack(side="left")
        ttk.Button(row1, text="AI settings…", command=self.ai_settings).pack(side="left", padx=4)
        self.chat_btn = ttk.Button(row1, text="Chat / Feedback", command=self.toggle_chat)
        self.chat_btn.pack(side="left", padx=4)

        row2 = ttk.Frame(self, padding=(6, 0, 6, 4))
        row2.pack(fill="x")
        self.trace_mode = tk.StringVar(value="Scan (uneven paper)")
        ttk.Combobox(row2, textvariable=self.trace_mode, state="readonly", width=19,
                     values=["Scan (uneven paper)", "Clean / digital plot"]).pack(side="left", padx=2)
        self.dpi = tk.IntVar(value=200)
        ttk.Label(row2, text="DPI").pack(side="left", padx=(8, 0))
        ttk.Spinbox(row2, from_=72, to=1200, increment=50, textvariable=self.dpi, width=5).pack(side="left", padx=2)
        self.dxf_scale = tk.IntVar(value=1)
        ttk.Label(row2, text="Scale 1:").pack(side="left", padx=(8, 0))
        ttk.Spinbox(row2, from_=1, to=5000, textvariable=self.dxf_scale, width=5).pack(side="left", padx=2)
        self.min_len = tk.DoubleVar(value=5.0)
        ttk.Label(row2, text="Min line (mm)").pack(side="left", padx=(8, 0))
        ttk.Spinbox(row2, from_=1, to=100, increment=1, textvariable=self.min_len, width=4).pack(side="left", padx=2)
        self.declutter = tk.BooleanVar(value=True)
        ttk.Checkbutton(row2, text="Ignore text in lines", variable=self.declutter).pack(side="left", padx=(8, 0))
        self.use_ocr = tk.BooleanVar(value=True)
        ttk.Checkbutton(row2, text="AI text in DXF", variable=self.use_ocr).pack(side="left", padx=(8, 0))
        self.verify = tk.BooleanVar(value=True)
        ttk.Checkbutton(row2, text="Verify AI lines on ink", variable=self.verify).pack(side="left", padx=(8, 0))
        self.show_trace = tk.BooleanVar(value=True)
        ttk.Checkbutton(row2, text="Show overlay", variable=self.show_trace,
                        command=self._draw_trace).pack(side="left", padx=(8, 0))

    def _build_body(self):
        body = self.body = ttk.PanedWindow(self, orient="horizontal")
        body.pack(fill="both", expand=True, padx=6, pady=4)

        left = ttk.Frame(body)
        self.listbox = tk.Listbox(left, exportselection=False, width=28, font=("Segoe UI", 10))
        sb = ttk.Scrollbar(left, command=self.listbox.yview)
        self.listbox.config(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.listbox.bind("<<ListboxSelect>>", lambda e: self.show_preview())
        body.add(left, weight=1)

        self.canvas = tk.Canvas(body, bg="#e9ecef", highlightthickness=0)
        self.canvas.bind("<Configure>", lambda e: self.show_preview())
        self.canvas.bind("<Control-MouseWheel>", self.on_zoom)       # Windows / macOS
        self.canvas.bind("<Control-Button-4>", self.on_zoom)         # Linux
        self.canvas.bind("<Control-Button-5>", self.on_zoom)
        self.canvas.bind("<ButtonPress-1>", lambda e: setattr(self, "_drag", (e.x, e.y)))
        self.canvas.bind("<B1-Motion>", self.on_pan)
        self.canvas.bind("<Double-Button-1>", lambda e: self.fit_view())
        self.canvas.bind("<Enter>", lambda e: self.canvas.focus_set())
        body.add(self.canvas, weight=4)

    def _build_footer(self):
        bar = ttk.Frame(self, padding=6)
        bar.pack(fill="x")
        ttk.Label(bar, text="Mode:").pack(side="left")
        self.mode = tk.StringVar(value="Color")
        ttk.Combobox(bar, textvariable=self.mode, state="readonly", width=14,
                     values=["Color", "Grayscale", "Black & white"]).pack(side="left", padx=4)
        ttk.Label(bar, text="JPEG quality:").pack(side="left", padx=(12, 0))
        self.quality = tk.IntVar(value=85)
        ttk.Spinbox(bar, from_=30, to=100, textvariable=self.quality, width=5).pack(side="left", padx=4)
        self.effect = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Scan line effect", variable=self.effect).pack(side="left", padx=(12, 0))
        self.status = ttk.Label(bar, text="0 pages")
        self.status.pack(side="left", padx=16)
        ttk.Button(bar, text="Save as PDF", command=self.save_pdf).pack(side="right")
        ttk.Button(bar, text="Fit", width=5, command=self.fit_view).pack(side="right", padx=6)
        ttk.Label(bar, text="Ctrl+Wheel: zoom   Drag: pan   Ctrl+0: fit",
                  foreground="#6b7280").pack(side="right", padx=6)

    # ---------- page list ----------
    def refresh(self, select=None):
        self.listbox.delete(0, "end")
        for i, p in enumerate(self.pages, 1):
            self.listbox.insert("end", f"{i:>2}.  {p['name']}")
        self.status.config(text=f"{len(self.pages)} page(s)")
        if self.pages:
            idx = min(max(select if select is not None else len(self.pages) - 1, 0), len(self.pages) - 1)
            self.listbox.selection_set(idx)
            self.listbox.see(idx)
        self.show_preview()

    def selected(self):
        sel = self.listbox.curselection()
        return sel[0] if sel else None

    def show_preview(self):
        self.canvas.delete("all")
        idx = self.selected()
        if idx is None:
            self._last_idx = None
            return
        if idx != self._last_idx:  # new page selected -> fit to window
            self.zoom, self.pan, self._last_idx = 1.0, [0.0, 0.0], idx
        page = self.pages[idx]
        if self._view_src is not page["img"] or self._view_mode != self.mode.get():
            self._view_src, self._view_mode = page["img"], self.mode.get()
            self._view_img = apply_mode(page["img"], self._view_mode).convert("RGB")
        cw, ch = max(self.canvas.winfo_width(), 50), max(self.canvas.winfo_height(), 50)
        tile, pos, self._img_box, self._disp_scale = viewport.render_view(
            self._view_img, cw, ch, self.zoom, self.pan)
        if tile is not None:
            self._preview_ref = ImageTk.PhotoImage(tile)
            self.canvas.create_image(pos[0], pos[1], image=self._preview_ref, anchor="nw")
        self._draw_trace()

    def fit_view(self):
        self.zoom, self.pan = 1.0, [0.0, 0.0]
        self.show_preview()

    def on_zoom(self, event):
        if self.selected() is None:
            return
        up = getattr(event, "delta", 0) > 0 or getattr(event, "num", 0) == 4
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        self.zoom, self.pan = viewport.zoom_at(self.zoom, self.pan, self._img_box, cw, ch,
                                               event.x, event.y, 1.2 if up else 1 / 1.2)
        self.show_preview()

    def on_pan(self, event):
        if self._drag is None or self.selected() is None:
            return
        self.pan[0] += event.x - self._drag[0]
        self.pan[1] += event.y - self._drag[1]
        self._drag = (event.x, event.y)
        self.show_preview()

    def _t(self, x, y):
        x0, y0 = self._img_box[:2]
        return x0 + x * self._disp_scale, y0 + y * self._disp_scale

    def _draw_trace(self):
        self.canvas.delete("trace")
        idx = self.selected()
        if idx is None or not self.show_trace.get():
            return
        for x1, y1, x2, y2 in self.pages[idx].get("lines") or []:
            self.canvas.create_line(*self._t(x1, y1), *self._t(x2, y2),
                                    fill="#e8433f", width=1.5, tags="trace")
        for t in self.pages[idx].get("texts") or []:
            pts = [c for p in t["pts"] for c in self._t(*p)]
            self.canvas.create_polygon(*pts, outline="#2a6fdb", fill="", width=1.5, tags="trace")

    def animate_trace(self, lines, steps=45):
        """Draw the traced lines top-to-bottom behind a moving green scan line."""
        self.fit_view()
        self.canvas.delete("trace")
        self.update_idletasks()
        x0, y0, x1, y1 = self._img_box
        H = self.pages[self.selected()]["img"].size[1]
        order = sorted(lines, key=lambda l: min(l[1], l[3]))
        scan = self.canvas.create_line(x0 - 6, y0, x1 + 6, y0, fill=GREEN, width=3)
        p = 0
        for i in range(steps + 1):
            y = y0 + (y1 - y0) * i / steps
            self.canvas.coords(scan, x0 - 6, y, x1 + 6, y)
            while p < len(order) and min(order[p][1], order[p][3]) <= H * i / steps:
                l = order[p]
                self.canvas.create_line(*self._t(l[0], l[1]), *self._t(l[2], l[3]),
                                        fill="#e8433f", width=1.5, tags="trace")
                p += 1
            self.update()
            time.sleep(0.012)
        self.canvas.delete(scan)
        self._draw_trace()

    def animate_scan(self, steps=40):
        """Sweep a green scan line down the current page, revealing it as it goes."""
        if not self.effect.get() or self.selected() is None:
            return
        self.fit_view()
        self.update_idletasks()
        x0, y0, x1, y1 = self._img_box
        cover = self.canvas.create_rectangle(x0, y0, x1, y1, fill="#e9ecef", outline="")
        glow = self.canvas.create_rectangle(x0, y0, x1, y0, fill="#bfeed4", outline="")
        line = self.canvas.create_line(x0 - 6, y0, x1 + 6, y0, fill=GREEN, width=3)
        for i in range(steps + 1):
            y = y0 + (y1 - y0) * i / steps
            self.canvas.coords(cover, x0, y, x1, y1)
            self.canvas.coords(glow, x0, max(y0, y - 14), x1, y)
            self.canvas.coords(line, x0 - 6, y, x1 + 6, y)
            self.update()
            time.sleep(0.012)
        self.canvas.delete(cover, glow, line)

    # ---------- actions ----------
    def scan(self):
        try:
            while True:
                img = scan_one()
                if img is None:
                    break
                n = len(self.pages) + 1
                dpi = img.info.get("dpi")
                if dpi and 72 <= dpi[0] <= 1200:
                    self.dpi.set(int(round(dpi[0])))
                self.pages.append({"img": img, "name": f"Scan {n}", "lines": None, "texts": None})
                self.refresh()
                self.animate_scan()
                if not messagebox.askyesno("ScanToPDF", "Page added. Scan another page?"):
                    break
        except ImportError:
            messagebox.showerror("ScanToPDF", "Scanning requires Windows with pywin32 (WIA).")
        except Exception as e:
            messagebox.showerror("Scan failed", f"{e}\n\nMake sure a WIA-compatible scanner is connected.")

    def add_images(self):
        files = filedialog.askopenfilenames(
            title="Select images",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.gif *.webp")])
        for f in files:
            try:
                with Image.open(f) as im:
                    self.pages.append({"img": im.copy(), "name": os.path.basename(f), "lines": None, "texts": None})
            except Exception as e:
                messagebox.showwarning("ScanToPDF", f"Could not open {f}\n{e}")
        if files:
            self.refresh()

    def add_pdf(self):
        files = filedialog.askopenfilenames(title="Select PDF files", filetypes=[("PDF", "*.pdf")])
        if not files:
            return
        try:
            import pymupdf
        except ImportError:
            messagebox.showerror("ScanToPDF", "PDF import needs PyMuPDF (pip install PyMuPDF).")
            return
        for f in files:
            try:
                with pymupdf.open(f) as doc:
                    total = len(doc)
                    for n, page in enumerate(doc, 1):
                        self.status.config(text=f"Importing {os.path.basename(f)}  {n}/{total}")
                        self.update()
                        pix = page.get_pixmap(dpi=int(self.dpi.get()), alpha=False)
                        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                        self.pages.append({"img": img, "name": f"{os.path.basename(f)} p{n}", "lines": None, "texts": None})
                        self.refresh()
                        if total <= 10:
                            self.animate_scan(steps=20)
            except Exception as e:
                messagebox.showwarning("ScanToPDF", f"Could not open {f}\n{e}")
        self.refresh()

    def trace_page(self):
        i = self.selected()
        if i is None:
            messagebox.showinfo("ScanToPDF", "Select a page first.")
            return False
        page = self.pages[i]
        self.config(cursor="watch")
        self.update()
        try:
            engine = self.engine.get()
            if engine == ai_lines.CLASSIC:
                lines = tracer.trace_lines(
                    page["img"], dpi=int(self.dpi.get()), mode=self.trace_mode.get(),
                    min_len_mm=float(self.min_len.get()), declutter=self.declutter.get())
            else:
                self.status.config(text=f"Running {engine}… (large pages can take a minute)")
                lines = ai_lines.detect(
                    engine, page["img"], ai_lines.load_config(), dpi=int(self.dpi.get()),
                    min_len_mm=float(self.min_len.get()), poll=self.update,
                    verify=self.verify.get(), mode=self.trace_mode.get(),
                    declutter=self.declutter.get())
        except Exception as e:
            messagebox.showerror("Trace failed", str(e))
            return False
        finally:
            self.config(cursor="")
        page["lines"] = lines
        self.status.config(text=f"{len(lines)} lines traced ({self.engine.get()})")
        if self.effect.get() and self.show_trace.get():
            self.animate_trace(lines)
        else:
            self._draw_trace()
        return True

    def ai_settings(self):
        cfg = ai_lines.load_config()
        win = tk.Toplevel(self)
        win.title("AI line engines")
        win.transient(self)
        win.geometry("760x640")
        body = ttk.Frame(win, padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(body, justify="left", foreground="#6b7280", text=(
            "Each engine runs in YOUR Python environment (see AI_ENGINES.md), so PyTorch / TFLite\n"
            "stay out of the .exe. Set the paths for the engines you want to try.")).pack(anchor="w")
        vars_ = {}

        def row(parent, key, label, kind):
            f = ttk.Frame(parent)
            f.pack(fill="x", pady=2)
            ttk.Label(f, text=label, width=44).pack(side="left")
            v = tk.StringVar(value=cfg.get(key, ""))
            vars_[key] = v
            ttk.Entry(f, textvariable=v).pack(side="left", fill="x", expand=True, padx=4)
            if kind != "text":
                def browse():
                    p = filedialog.askdirectory() if kind == "dir" else filedialog.askopenfilename()
                    if p:
                        v.set(p)
                ttk.Button(f, text="…", width=3, command=browse).pack(side="left")

        for engine, fields in ai_lines.FIELDS.items():
            box = ttk.LabelFrame(body, text=engine, padding=6)
            box.pack(fill="x", pady=4)
            for key, label, kind in fields:
                row(box, key, label, kind)
            if engine in ai_lines.DEFAULT_THRESHOLD:
                row(box, f"thr_{engine}", "Threshold (blank = default "
                    f"{ai_lines.DEFAULT_THRESHOLD[engine]})", "text")
        tl = ttk.LabelFrame(body, text="Tiling (all engines except custom)", padding=6)
        tl.pack(fill="x", pady=4)
        row(tl, "tile", "Tile size px (blank = 512)", "text")
        row(tl, "overlap", "Tile overlap px (blank = 64)", "text")

        def ok():
            for k, v in vars_.items():
                val = v.get().strip()
                if k.startswith("thr_") or k in ("tile", "overlap"):
                    try:
                        cfg[k] = float(val) if val else None
                    except ValueError:
                        messagebox.showerror("ScanToPDF", f"'{k}' must be a number.", parent=win)
                        return
                    if cfg[k] is None:
                        cfg.pop(k)
                else:
                    cfg[k] = val
            ai_lines.save_config(cfg)
            win.destroy()

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=8)
        ttk.Button(bar, text="Save", command=ok).pack(side="right")
        ttk.Button(bar, text="Cancel", command=win.destroy).pack(side="right", padx=6)

    # ---------- chat / feedback ----------
    def _build_chat(self):
        f = self.chat_frame = ttk.Frame(self.body, padding=6)
        head = ttk.Frame(f)
        head.pack(fill="x")
        ttk.Label(head, text="Chat / Feedback", font=("Segoe UI", 11, "bold")).pack(side="left")
        ttk.Button(head, text="⚙", width=3, command=self.chat_settings).pack(side="right")
        ttk.Button(head, text="Send feedback", command=self.chat_feedback).pack(side="right", padx=4)
        nb = ttk.Notebook(f)
        nb.pack(fill="both", expand=True, pady=(4, 0))
        h, live_tab = ttk.Frame(nb, padding=4), ttk.Frame(nb, padding=4)
        nb.add(h, text="Help")
        nb.add(live_tab, text="Live chat")
        self.chat_mode = ttk.Label(h, foreground="#6b7280", wraplength=300, justify="left")
        self.chat_mode.pack(fill="x", pady=(2, 4))
        box = ttk.Frame(h)
        box.pack(fill="both", expand=True)
        self.chat_text = tk.Text(box, width=38, wrap="word", state="disabled", relief="flat",
                                 bg="#ffffff", font=("Segoe UI", 10), padx=8, pady=6)
        sb = ttk.Scrollbar(box, command=self.chat_text.yview)
        self.chat_text.config(yscrollcommand=sb.set)
        self.chat_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.chat_text.tag_config("user_h", foreground=BLUE, font=("Segoe UI", 9, "bold"))
        self.chat_text.tag_config("bot_h", foreground=GREEN, font=("Segoe UI", 9, "bold"))
        self.chat_text.tag_config("sys", foreground="#6b7280", font=("Segoe UI", 9, "italic"))
        self.chat_status = ttk.Label(h, text="", foreground="#6b7280")
        self.chat_status.pack(fill="x")
        row = ttk.Frame(h)
        row.pack(fill="x", pady=(4, 0))
        self.chat_entry = ttk.Entry(row)
        self.chat_entry.pack(side="left", fill="x", expand=True)
        self.chat_entry.bind("<Return>", lambda e: self.chat_send())
        ttk.Button(row, text="Send", command=self.chat_send).pack(side="left", padx=(4, 0))
        self._build_live(live_tab)

    def _chat_refresh_mode(self):
        if ai_lines.load_config().get("anthropic_key", "").strip():
            self.chat_mode.config(text="AI mode: your questions are sent to Claude (needs internet). "
                                       "Messages are also saved on this PC.")
        else:
            self.chat_mode.config(text="Offline help: answers common questions without internet. Add an "
                                       "API key in ⚙ to ask Claude. Messages are saved on this PC.")

    def toggle_chat(self):
        if self.chat_visible:
            self.body.forget(self.chat_frame)
        else:
            self.body.add(self.chat_frame, weight=2)
            self.chat_btn.config(text="Chat / Feedback")
            self._chat_refresh_mode()
            if not self._chat_greeted:
                self._chat_greeted = True
                self.chat_say("bot", "Hi! Ask me anything about ScanToPDF - scanning, PDFs, line tracing, "
                                     "text reading or DXF export. Your questions appear here. Unanswered ones "
                                     "are flagged so they can be improved.")
            self.chat_entry.focus_set()
        self.chat_visible = not self.chat_visible

    def chat_say(self, role, text):
        t = self.chat_text
        t.config(state="normal")
        name = {"user": "You", "bot": "Help"}.get(role)
        if name:
            t.insert("end", name + "\n", (role + "_h",))
        t.insert("end", text + "\n\n", (role,) if role == "sys" else ())
        t.config(state="disabled")
        t.see("end")

    def chat_send(self):
        q = self.chat_entry.get().strip()
        if not q or self._chat_busy:
            return
        self.chat_entry.delete(0, "end")
        self.chat_say("user", q)
        cfg = ai_lines.load_config()
        key = cfg.get("anthropic_key", "").strip()
        if not key:
            self._chat_offline(q)
            return
        self._chat_busy = True
        self.chat_status.config(text="Thinking…")
        helpbot.log("user", q)
        self._chat_hist.append({"role": "user", "content": q})
        ctx = (f"engine={self.engine.get()}, pages={len(self.pages)}, DPI={self.dpi.get()}, "
               f"scale=1:{self.dxf_scale.get()}")
        hist, model = list(self._chat_hist), cfg.get("claude_model") or helpbot.DEFAULT_MODEL

        def work():
            try:
                self._chat_q.put(("ok", q, helpbot.ask_claude(hist, key, model, ctx)))
            except Exception as e:  # network, key, quota ...
                self._chat_q.put(("err", q, str(e)))

        threading.Thread(target=work, daemon=True).start()
        self.after(150, self._chat_poll)

    def _chat_offline(self, q, note=None):
        """Answer from the built-in FAQ. `note` is set when this is a fallback after a Claude error."""
        ans, found = helpbot.answer(q)
        if note:
            self.chat_say("sys", note)
        else:
            helpbot.log("user", q, found)       # (the Claude path already logged the question)
        helpbot.log("bot", ans, found)
        self.chat_say("bot", ans)

    def _chat_poll(self):
        try:
            kind, q, text = self._chat_q.get_nowait()
        except queue.Empty:
            self.after(150, self._chat_poll)
            return
        self._chat_busy = False
        self.chat_status.config(text="")
        if kind == "ok":
            self._chat_hist.append({"role": "assistant", "content": text})
            helpbot.log("bot", text)
            self.chat_say("bot", text)
        else:
            self._chat_hist.pop()  # drop the question that got no answer
            self._chat_offline(q, note=f"Claude is unavailable ({text}). Using offline help instead.")

    def chat_feedback(self):
        target = (ai_lines.load_config().get("feedback_url") or FEEDBACK_TARGET).strip()
        if not target:
            messagebox.showinfo("ScanToPDF", "No feedback address is set yet. Click the ⚙ button and enter "
                                "an email address or a GitHub issues link.\n\nYour chat is saved at:\n"
                                + helpbot.LOG_PATH)
            return
        body = helpbot.transcript() or "(no messages yet)"
        if target.lower().startswith("http"):
            url = target + ("&" if "?" in target else "?") + urllib.parse.urlencode(
                {"title": "ScanToPDF feedback", "body": body[-3000:]})
        else:
            url = "mailto:" + target + "?" + urllib.parse.urlencode(
                {"subject": "ScanToPDF feedback", "body": body[-1500:]}, quote_via=urllib.parse.quote)
        webbrowser.open(url)
        self.chat_say("sys", "Opened your browser / mail app with this chat. Press send there to submit it.")

    def chat_settings(self):
        cfg = ai_lines.load_config()
        win = tk.Toplevel(self)
        win.title("Chat settings")
        win.transient(self)
        win.geometry("560x400")
        body = ttk.Frame(win, padding=10)
        body.pack(fill="both", expand=True)
        vars_ = {}
        for key, label, secret in (
                ("anthropic_key", "Claude API key (optional)", True),
                ("claude_model", f"Claude model (blank = {helpbot.DEFAULT_MODEL})", False),
                ("feedback_url", "Feedback email or GitHub issues link", False),
                ("firebase_api_key", "Firebase Web API key (live chat)", False),
                ("firebase_db_url", "Firebase database URL (live chat)", False)):
            ttk.Label(body, text=label).pack(anchor="w", pady=(6, 0))
            default = {"feedback_url": FEEDBACK_TARGET, "firebase_api_key": livechat.FIREBASE_API_KEY,
                       "firebase_db_url": livechat.FIREBASE_DB_URL}.get(key, "")
            v = tk.StringVar(value=cfg.get(key) or default)
            vars_[key] = v
            ttk.Entry(body, textvariable=v, show="*" if secret else "").pack(fill="x")
        ttk.Label(body, foreground="#6b7280", wraplength=520, justify="left", text=(
            "With a key, questions are sent to Anthropic's API and billed to your account. The key is "
            "saved in plain text in .scantopdf.json on this PC - never put a key into a shared build.")
                  ).pack(anchor="w", pady=8)

        def ok():
            for k, v in vars_.items():
                cfg[k] = v.get().strip()
            ai_lines.save_config(cfg)
            self._chat_refresh_mode()
            win.destroy()

        bar = ttk.Frame(body)
        bar.pack(fill="x")
        ttk.Button(bar, text="Save", command=ok).pack(side="right")
        ttk.Button(bar, text="Cancel", command=win.destroy).pack(side="right", padx=6)

    # ---------- live chat (Firebase, login by email) ----------
    def _build_live(self, parent):
        self.live = None                      # livechat.Client once logged in
        self._live_q = queue.Queue()
        self._live_room, self._live_last, self._live_busy, self._live_tick_on = None, None, False, False
        self._live_seen = set()
        cfg = ai_lines.load_config()

        # -- login screen
        self.live_login = ttk.Frame(parent)
        ttk.Label(self.live_login, wraplength=300, justify="left", text=(
            "Log in to chat live with another user by typing their email address. "
            "New here? Enter an email and password (6+ characters) and click Sign up.")).pack(anchor="w", pady=4)
        self.live_email = tk.StringVar(value=cfg.get("live_email", ""))
        self.live_pw = tk.StringVar()
        ttk.Label(self.live_login, text="Email").pack(anchor="w")
        ttk.Entry(self.live_login, textvariable=self.live_email).pack(fill="x")
        ttk.Label(self.live_login, text="Password").pack(anchor="w", pady=(6, 0))
        pw = ttk.Entry(self.live_login, textvariable=self.live_pw, show="*")
        pw.pack(fill="x")
        pw.bind("<Return>", lambda e: self.live_auth("login"))
        bar = ttk.Frame(self.live_login)
        bar.pack(fill="x", pady=8)
        ttk.Button(bar, text="Log in", command=lambda: self.live_auth("login")).pack(side="left")
        ttk.Button(bar, text="Sign up", command=lambda: self.live_auth("signup")).pack(side="left", padx=4)
        ttk.Button(bar, text="Forgot password", command=lambda: self.live_auth("reset")).pack(side="left")
        self.live_msg = ttk.Label(self.live_login, wraplength=300, justify="left", foreground="#b45309")
        self.live_msg.pack(anchor="w")

        # -- chat screen
        self.live_main = ttk.Frame(parent)
        top = ttk.Frame(self.live_main)
        top.pack(fill="x")
        self.live_who = ttk.Label(top, foreground="#6b7280")
        self.live_who.pack(side="left")
        ttk.Button(top, text="Log out", command=self.live_logout).pack(side="right")
        peer = ttk.Frame(self.live_main)
        peer.pack(fill="x", pady=4)
        ttk.Label(peer, text="Chat with:").pack(side="left")
        self.live_peer = tk.StringVar(value=cfg.get("live_peer", ""))
        pe = ttk.Entry(peer, textvariable=self.live_peer)
        pe.pack(side="left", fill="x", expand=True, padx=4)
        pe.bind("<Return>", lambda e: self.live_open())
        ttk.Button(peer, text="Open", command=self.live_open).pack(side="left")
        box = ttk.Frame(self.live_main)
        box.pack(fill="both", expand=True)
        self.live_text = tk.Text(box, width=38, wrap="word", state="disabled", relief="flat",
                                 bg="#ffffff", font=("Segoe UI", 10), padx=8, pady=6)
        sb = ttk.Scrollbar(box, command=self.live_text.yview)
        self.live_text.config(yscrollcommand=sb.set)
        self.live_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.live_text.tag_config("me_h", foreground=BLUE, font=("Segoe UI", 9, "bold"))
        self.live_text.tag_config("other_h", foreground=GREEN, font=("Segoe UI", 9, "bold"))
        self.live_text.tag_config("sys", foreground="#6b7280", font=("Segoe UI", 9, "italic"))
        self.live_status = ttk.Label(self.live_main, foreground="#6b7280")
        self.live_status.pack(fill="x")
        row = ttk.Frame(self.live_main)
        row.pack(fill="x", pady=(4, 0))
        self.live_entry = ttk.Entry(row)
        self.live_entry.pack(side="left", fill="x", expand=True)
        self.live_entry.bind("<Return>", lambda e: self.live_send())
        ttk.Button(row, text="Send", command=self.live_send).pack(side="left", padx=(4, 0))

        self.live_login.pack(fill="both", expand=True)
        self.after(200, self._live_pump)

    def _live_async(self, fn, done):
        """Run fn() in a thread (network!) and call done(result, error) back on the Tk thread."""
        def work():
            try:
                self._live_q.put((done, fn(), None))
            except Exception as e:
                self._live_q.put((done, None, e))
        threading.Thread(target=work, daemon=True).start()

    def _live_pump(self):
        try:
            while True:
                done, res, exc = self._live_q.get_nowait()
                done(res, exc)
        except queue.Empty:
            pass
        self.after(200, self._live_pump)

    def live_auth(self, mode):
        email, pw = self.live_email.get().strip(), self.live_pw.get()
        if mode != "reset" and not pw:
            self.live_msg.config(text="Please enter a password.")
            return
        try:
            cfg = ai_lines.load_config()
            client = livechat.Client(cfg.get("firebase_api_key") or livechat.FIREBASE_API_KEY,
                                     cfg.get("firebase_db_url") or livechat.FIREBASE_DB_URL)
        except Exception as e:
            self.live_msg.config(text=str(e))
            return
        self.live_msg.config(text="Working…")

        def fn():
            if mode == "signup":
                client.sign_up(email, pw)
            elif mode == "login":
                client.sign_in(email, pw)
            else:
                client.reset_password(email)
                return None
            return client

        def done(res, exc):
            if exc:
                self.live_msg.config(text=str(exc))
            elif mode == "reset":
                self.live_msg.config(text="If that email has an account, a password-reset mail was sent.")
            else:
                self._live_logged_in(res)

        self._live_async(fn, done)

    def _live_logged_in(self, client):
        self.live = client
        self.live_pw.set("")
        cfg = ai_lines.load_config()
        cfg["live_email"] = client.email
        ai_lines.save_config(cfg)
        self.live_msg.config(text="")
        self.live_who.config(text=f"Signed in as {client.email}")
        self.live_login.pack_forget()
        self.live_main.pack(fill="both", expand=True)
        if not self._live_tick_on:
            self._live_tick_on = True
            self.after(2500, self._live_tick)
        if self.live_peer.get().strip():
            self.live_open()

    def live_logout(self):
        self.live, self._live_room, self._live_last = None, None, None
        self.live_main.pack_forget()
        self.live_login.pack(fill="both", expand=True)

    def live_open(self):
        if self.live is None:
            return
        try:
            room = livechat.room_for(self.live.email, self.live_peer.get())
        except livechat.ChatError as e:
            self.live_status.config(text=str(e))
            return
        self._live_room, self._live_last, self._live_seen = room, None, set()
        self.live_text.config(state="normal")
        self.live_text.delete("1.0", "end")
        self.live_text.insert("end", f"Chat with {self.live_peer.get().strip().lower()} - say hello!\n\n", ("sys",))
        self.live_text.config(state="disabled")
        self.live_status.config(text="")
        cfg = ai_lines.load_config()
        cfg["live_peer"] = self.live_peer.get().strip()
        ai_lines.save_config(cfg)
        self._live_fetch()
        self.live_entry.focus_set()

    def _live_tick(self):
        if self.live is None:
            self._live_tick_on = False
            return
        self._live_fetch()
        self.after(2500, self._live_tick)

    def _live_fetch(self):
        if self.live is None or not self._live_room or self._live_busy:
            return
        self._live_busy = True
        client, room, last = self.live, self._live_room, self._live_last

        def done(msgs, exc):
            self._live_busy = False
            if client is not self.live or room != self._live_room:
                return                                    # logged out / switched chat meanwhile
            if exc:
                self.live_status.config(text=str(exc))
                return
            self.live_status.config(text="")
            for m in msgs or []:
                if m["key"] in self._live_seen:
                    continue
                self._live_seen.add(m["key"])
                self._live_last = max(self._live_last or "", m["key"])
                self._live_render(m)

        self._live_async(lambda: client.fetch(room, last), done)

    def _live_render(self, m):
        mine = str(m.get("from", "")).lower() == self.live.email
        ts = m.get("ts")
        stamp = time.strftime("%H:%M", time.localtime(ts / 1000)) if isinstance(ts, (int, float)) else ""
        t = self.live_text
        t.config(state="normal")
        t.insert("end", f"{'You' if mine else m.get('from', '?')}  {stamp}\n", ("me_h" if mine else "other_h",))
        t.insert("end", str(m["text"]) + "\n\n")
        t.config(state="disabled")
        t.see("end")
        if not mine and not self.chat_visible:
            self.chat_btn.config(text="Chat / Feedback ●")      # new message while the panel is closed

    def live_send(self):
        text = self.live_entry.get().strip()
        if not text:
            return
        if self.live is None or not self._live_room:
            self.live_status.config(text="Enter an email and click Open first.")
            return
        self.live_entry.delete(0, "end")
        client, room = self.live, self._live_room

        def done(res, exc):
            if exc:
                self.live_status.config(text=f"Not sent: {exc}")
                self.live_entry.insert(0, text)
            else:
                self._live_fetch()                         # show it right away

        self._live_async(lambda: client.send(room, text), done)

    def read_text(self):
        i = self.selected()
        if i is None:
            messagebox.showinfo("ScanToPDF", "Select a page first.")
            return False
        page = self.pages[i]
        self.status.config(text="Reading text (first run loads the AI model)…")
        self.config(cursor="watch")
        self.update()
        try:
            texts = tracer.ocr_text(page["img"])
        except ImportError:
            messagebox.showerror("ScanToPDF", "AI text needs rapidocr-onnxruntime (pip install rapidocr-onnxruntime).")
            return False
        except Exception as e:
            messagebox.showerror("Text recognition failed", str(e))
            return False
        finally:
            self.config(cursor="")
        page["texts"] = texts
        self.status.config(text=f"{len(texts)} text items read")
        self._draw_trace()
        return True

    def export_dxf(self):
        i = self.selected()
        if i is None:
            messagebox.showinfo("ScanToPDF", "Select a page first.")
            return
        page = self.pages[i]
        if page.get("lines") is None and not self.trace_page():
            return
        if self.use_ocr.get() and page.get("texts") is None:
            self.read_text()
        texts = page.get("texts") if self.use_ocr.get() else None
        if not page["lines"] and not texts:
            messagebox.showinfo("ScanToPDF", "Nothing found. Try lowering 'Min line (mm)'.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".dxf", filetypes=[("DXF", "*.dxf")],
                                            initialfile="trace.dxf")
        if not path:
            return
        try:
            tracer.save_dxf(page["lines"], page["img"].size[1], path,
                            dpi=int(self.dpi.get()), scale=float(self.dxf_scale.get()), texts=texts)
            messagebox.showinfo("ScanToPDF", f"Saved {len(page['lines'])} lines and "
                                             f"{len(texts or [])} text items (mm) to:\n{path}")
        except ImportError:
            messagebox.showerror("ScanToPDF", "DXF export needs ezdxf (pip install ezdxf).")
        except Exception as e:
            messagebox.showerror("DXF export failed", str(e))

    def vector_pdf_to_dxf(self):
        """Exact conversion for digital (vector) PDFs such as AutoCAD plots."""
        src = filedialog.askopenfilename(title="Select vector PDF", filetypes=[("PDF", "*.pdf")])
        if not src:
            return
        try:
            import pymupdf
            with pymupdf.open(src) as doc:
                count = len(doc)
            page_no = 1
            if count > 1:
                page_no = simpledialog.askinteger("ScanToPDF", f"Page number (1-{count}):",
                                                  initialvalue=1, minvalue=1, maxvalue=count) or 1
            dst = filedialog.asksaveasfilename(defaultextension=".dxf", filetypes=[("DXF", "*.dxf")],
                                               initialfile=os.path.splitext(os.path.basename(src))[0] + ".dxf")
            if not dst:
                return
            self.config(cursor="watch")
            self.update()
            n = tracer.pdf_to_dxf(src, dst, page_no - 1, scale=float(self.dxf_scale.get()))
            messagebox.showinfo("ScanToPDF", f"Saved {n} vector entities (+ text) to:\n{dst}")
        except ImportError:
            messagebox.showerror("ScanToPDF", "Needs PyMuPDF and ezdxf.")
        except Exception as e:
            messagebox.showerror("PDF to DXF failed", str(e))
        finally:
            self.config(cursor="")

    def rotate(self, angle):
        i = self.selected()
        if i is None:
            return
        self.pages[i]["img"] = self.pages[i]["img"].rotate(angle, expand=True)
        self.pages[i]["lines"] = None
        self.pages[i]["texts"] = None
        self.refresh(i)

    def move(self, d):
        i = self.selected()
        if i is None or not 0 <= i + d < len(self.pages):
            return
        self.pages[i], self.pages[i + d] = self.pages[i + d], self.pages[i]
        self.refresh(i + d)

    def delete_page(self):
        i = self.selected()
        if i is None:
            return
        del self.pages[i]
        self.refresh(i)

    def clear(self):
        if self.pages and messagebox.askyesno("ScanToPDF", "Remove all pages?"):
            self.pages.clear()
            self.refresh()

    def save_pdf(self):
        if not self.pages:
            messagebox.showinfo("ScanToPDF", "No pages to save.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".pdf", filetypes=[("PDF", "*.pdf")],
                                            initialfile="scan.pdf")
        if not path:
            return
        try:
            imgs = [apply_mode(p["img"], self.mode.get()) for p in self.pages]
            imgs[0].save(path, "PDF", save_all=True, append_images=imgs[1:],
                         resolution=200.0, quality=int(self.quality.get()))
            messagebox.showinfo("ScanToPDF", f"Saved {len(imgs)} page(s) to:\n{path}")
            if os.name == "nt":
                os.startfile(path)
        except Exception as e:
            messagebox.showerror("Save failed", str(e))


if __name__ == "__main__":
    App().mainloop()
