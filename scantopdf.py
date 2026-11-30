"""ScanToPDF - scan documents (WIA scanners) or import images, then save as one PDF."""
import os
import tempfile
import time
import uuid
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from PIL import Image, ImageTk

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
        self.geometry("980x640")
        self.minsize(760, 480)
        self.pages = []  # list of {"img": PIL.Image, "name": str}
        self._preview_ref = None

        self._build_header()
        self._build_toolbar()
        self._build_body()
        self._build_footer()

        self.bind("<Delete>", lambda e: self.delete_page())
        self.bind("<Control-s>", lambda e: self.save_pdf())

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
            return
        img = apply_mode(self.pages[idx]["img"], self.mode.get()).convert("RGB")
        w, h = max(self.canvas.winfo_width() - 20, 50), max(self.canvas.winfo_height() - 20, 50)
        img.thumbnail((w, h))
        self._preview_ref = ImageTk.PhotoImage(img)
        cx, cy = self.canvas.winfo_width() // 2, self.canvas.winfo_height() // 2
        self.canvas.create_image(cx, cy, image=self._preview_ref)
        iw, ih = img.size
        self._img_box = (cx - iw // 2, cy - ih // 2, cx + iw // 2, cy + ih // 2)

    def animate_scan(self, steps=40):
        """Sweep a green scan line down the current page, revealing it as it goes."""
        if not self.effect.get() or self.selected() is None:
            return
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
                self.pages.append({"img": img, "name": f"Scan {n}"})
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
                    self.pages.append({"img": im.copy(), "name": os.path.basename(f)})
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
                        pix = page.get_pixmap(dpi=150, alpha=False)
                        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                        self.pages.append({"img": img, "name": f"{os.path.basename(f)} p{n}"})
                        self.refresh()
                        if total <= 10:
                            self.animate_scan(steps=20)
            except Exception as e:
                messagebox.showwarning("ScanToPDF", f"Could not open {f}\n{e}")
        self.refresh()

    def rotate(self, angle):
        i = self.selected()
        if i is None:
            return
        self.pages[i]["img"] = self.pages[i]["img"].rotate(angle, expand=True)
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
