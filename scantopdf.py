"""ScanToPDF - scan documents (WIA scanners) or import images, then save as one PDF."""
import os
import tempfile
import time
import uuid
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from PIL import Image, ImageTk

import ai_lines
import tracer
import viewport

WIA_PNG = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
BLUE, GREEN = "#1fa0d8", "#3cb878"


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
        self._view_src = self._view_mode = self._view_img = None
        self._img_box, self._disp_scale = (0, 0, 1, 1), 1.0

        self._build_header()
        self._build_toolbar()
        self._build_tracebar()
        self._build_body()
        self._build_footer()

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
        body = ttk.PanedWindow(self, orient="horizontal")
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
