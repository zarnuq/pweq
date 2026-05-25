#!/usr/bin/env python3
"""pweq-gen — draw an EQ curve, generate a PipeWire filter-chain config.

GUI (tkinter, stdlib only) to build a parametric EQ by dragging band points on
a log-frequency chart, then emit a `module-filter-chain` drop-in for one or more
output "sources" (DACs, optical, headphones...). Output uses the `param_eq`
builtin with omitted inputs/outputs, so a single mono chain is auto-duplicated
across FL/FR — the whole EQ is one node per sink instead of 32 nodes + 30 links.

Drop the generated file in ~/.config/pipewire/pipewire.conf.d/ and restart
PipeWire (`systemctl --user restart pipewire` or re-login).
"""
import json
import math
import os
import shutil
import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# ── Catppuccin Mocha (flat) ──────────────────────────────────────────────────
BASE, SURF0, SURF1 = "#1e1e2e", "#313244", "#45475a"
TEXT, SUB0 = "#cdd6f4", "#a6adc8"
MAUVE, BLUE, GREEN, RED = "#cba6f7", "#89b4fa", "#a6e3a1", "#f38ba8"

FMIN, FMAX = 20.0, 20000.0          # chart frequency range (Hz)
FS = 48000.0                        # sample rate, for response-curve math only
DEFAULT_FREQS = [25.399, 39.113, 60.231, 92.752, 142.831, 219.949, 338.705,
                 521.580, 803.195, 1236.862, 1904.676, 2933.061, 4516.699,
                 6955.385, 10710.781, 16493.816]
DEFAULT_PATH = os.path.expanduser(
    "~/.config/pipewire/pipewire.conf.d/sink-eq.conf")


def peaking_db(f, f0, gain_db, q):
    """Magnitude (dB) of an RBJ peaking biquad at frequency f."""
    if gain_db == 0:
        return 0.0
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * math.pi * f0 / FS
    alpha = math.sin(w0) / (2 * q)
    cw = math.cos(w0)
    b0, b1, b2 = 1 + alpha * A, -2 * cw, 1 - alpha * A
    a0, a1, a2 = 1 + alpha / A, -2 * cw, 1 - alpha / A
    w = 2 * math.pi * f / FS
    cos1, sin1, cos2, sin2 = math.cos(w), -math.sin(w), math.cos(2 * w), -math.sin(2 * w)
    nr, ni = b0 + b1 * cos1 + b2 * cos2, b1 * sin1 + b2 * sin2
    dr, di = a0 + a1 * cos1 + a2 * cos2, a1 * sin1 + a2 * sin2
    num = math.hypot(nr, ni)
    den = math.hypot(dr, di) or 1e-9
    return 20 * math.log10(num / den)


def solve(A, b):
    """Gauss-Jordan with partial pivoting; A is square, returns x with Ax=b."""
    n = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        piv = M[c][c] or 1e-12
        for r in range(n):
            if r != c:
                f = M[r][c] / piv
                for k in range(c, n + 1):
                    M[r][k] -= f * M[c][k]
    return [M[i][n] / (M[i][i] or 1e-12) for i in range(n)]


class EQChart(tk.Canvas):
    """Log-frequency chart with draggable band points + live response curve."""

    PAD_L, PAD_R, PAD_T, PAD_B = 52, 16, 14, 26

    def __init__(self, master, app):
        super().__init__(master, bg=BASE, highlightthickness=0)
        self.app = app
        self._drag = None
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Button-1>", self.on_press)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))
        self.bind("<Double-Button-1>", self.on_add)
        self.bind("<Button-3>", self.on_remove)

    # ── coordinate transforms ────────────────────────────────────────────────
    def _area(self):
        w, h = self.winfo_width(), self.winfo_height()
        return self.PAD_L, w - self.PAD_R, self.PAD_T, h - self.PAD_B

    def fx(self, f):
        l, r, _, _ = self._area()
        t = (math.log10(f) - math.log10(FMIN)) / (math.log10(FMAX) - math.log10(FMIN))
        return l + t * (r - l)

    def xf(self, x):
        l, r, _, _ = self._area()
        t = min(1, max(0, (x - l) / (r - l)))
        return 10 ** (math.log10(FMIN) + t * (math.log10(FMAX) - math.log10(FMIN)))

    def gy(self, g):
        _, _, t, b = self._area()
        R = self.app.grange
        return t + (R - g) / (2 * R) * (b - t)

    def yg(self, y):
        _, _, t, b = self._area()
        R = self.app.grange
        return max(-R, min(R, R - (y - t) / (b - t) * 2 * R))

    # ── interaction ──────────────────────────────────────────────────────────
    def _nearest(self, x, y):
        best, bd = None, 18 ** 2
        for i, (f, g) in enumerate(self.app.bands):
            d = (self.fx(f) - x) ** 2 + (self.gy(g) - y) ** 2
            if d < bd:
                best, bd = i, d
        return best

    def on_press(self, e):
        self._drag = self._nearest(e.x, e.y)

    def on_drag(self, e):
        if self._drag is None:
            return
        self.app.bands[self._drag][1] = round(self.yg(e.y), 2)  # gain only; freq locked
        self.redraw()

    def on_add(self, e):
        if self._nearest(e.x, e.y) is None:
            self.app.bands.append([round(self.xf(e.x), 3), round(self.yg(e.y), 2)])
            self.app.bands.sort(key=lambda b: b[0])
            self.redraw()

    def on_remove(self, e):
        i = self._nearest(e.x, e.y)
        if i is not None and len(self.app.bands) > 1:
            self.app.bands.pop(i)
            self.redraw()

    # ── drawing ──────────────────────────────────────────────────────────────
    def redraw(self):
        self.delete("all")
        if self.winfo_width() < 50:
            return
        l, r, t, b = self._area()
        R = self.app.grange
        # gain grid + labels
        step = 3 if R <= 12 else 6
        g = -((R // step) * step)
        while g <= R:
            y = self.gy(g)
            self.create_line(l, y, r, y, fill=SURF0 if g else SURF1)
            self.create_text(l - 6, y, text=f"{g:+.0f}", anchor="e", fill=SUB0,
                             font=("JetBrainsMono Nerd Font", 8))
            g += step
        # frequency grid + labels
        for f in (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            x = self.fx(f)
            self.create_line(x, t, x, b, fill=SURF0)
            lbl = f"{f // 1000}k" if f >= 1000 else str(f)
            self.create_text(x, b + 12, text=lbl, fill=SUB0,
                             font=("JetBrainsMono Nerd Font", 8))
        # combined response curve (from solved filter gains)
        q = self.app.q
        freqs = [bf for bf, _ in self.app.bands]
        gains = self.app.solved_gains()
        pts = []
        x = l
        while x <= r:
            f = self.xf(x)
            db = sum(peaking_db(f, freqs[j], gains[j], q) for j in range(len(gains)))
            pts += [x, self.gy(max(-R, min(R, db)))]
            x += 3
        if len(pts) >= 4:
            self.create_line(*pts, fill=MAUVE, width=2, smooth=True)
        # band handles
        for f, gn in self.app.bands:
            x, y = self.fx(f), self.gy(gn)
            self.create_oval(x - 5, y - 5, x + 5, y + 5, fill=BLUE, outline=TEXT)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("pweq-gen — PipeWire EQ configurator")
        self.configure(bg=BASE)
        self.geometry("980x560")
        self.bands = [[f, 0.0] for f in DEFAULT_FREQS]
        self.q = 2.3521
        self.grange = 12.0
        self.sources = []   # {id, desc, target, prio}
        self.fit_var = tk.BooleanVar(value=True)
        self._build()

    # ── layout ───────────────────────────────────────────────────────────────
    def _build(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        chart = EQChart(self, self)
        chart.place(relx=0, rely=0, relwidth=0.66, relheight=1)
        self.chart = chart

        side = tk.Frame(self, bg=BASE)
        side.place(relx=0.66, rely=0, relwidth=0.34, relheight=1)

        def lbl(text):
            tk.Label(side, text=text, bg=BASE, fg=MAUVE, anchor="w",
                     font=("JetBrainsMono Nerd Font", 10, "bold")).pack(
                         fill="x", padx=10, pady=(10, 2))

        def btn(parent, text, cmd, color=SURF0):
            return tk.Button(parent, text=text, command=cmd, bg=color, fg=TEXT,
                             activebackground=SURF1, activeforeground=TEXT,
                             relief="flat", bd=0, highlightthickness=0,
                             font=("JetBrainsMono Nerd Font", 9))

        # global controls
        lbl("Curve")
        row = tk.Frame(side, bg=BASE); row.pack(fill="x", padx=10)
        tk.Label(row, text="Q", bg=BASE, fg=TEXT).pack(side="left")
        self.q_var = tk.StringVar(value=str(self.q))
        tk.Entry(row, textvariable=self.q_var, width=8, bg=SURF0, fg=TEXT,
                 insertbackground=TEXT, relief="flat").pack(side="left", padx=4)
        tk.Label(row, text="± dB", bg=BASE, fg=TEXT).pack(side="left", padx=(8, 0))
        self.r_var = tk.StringVar(value=str(int(self.grange)))
        tk.Entry(row, textvariable=self.r_var, width=5, bg=SURF0, fg=TEXT,
                 insertbackground=TEXT, relief="flat").pack(side="left", padx=4)
        self.q_var.trace_add("write", lambda *_: self._apply_scalars())
        self.r_var.trace_add("write", lambda *_: self._apply_scalars())

        row2 = tk.Frame(side, bg=BASE); row2.pack(fill="x", padx=10, pady=4)
        btn(row2, "Flatten", self.flatten).pack(side="left", expand=True, fill="x", padx=2)
        btn(row2, "Load…", self.load).pack(side="left", expand=True, fill="x", padx=2)
        tk.Checkbutton(side, text="Smooth fit (solve gains so curve hits dots)",
                       variable=self.fit_var, command=self.chart.redraw, bg=BASE,
                       fg=TEXT, selectcolor=SURF0, activebackground=BASE,
                       activeforeground=TEXT, highlightthickness=0, anchor="w",
                       font=("JetBrainsMono Nerd Font", 8)).pack(fill="x", padx=8)
        tk.Label(side, text="drag points · double-click add · right-click remove",
                 bg=BASE, fg=SUB0, font=("JetBrainsMono Nerd Font", 7)).pack(padx=10)

        # sources
        lbl("Sources (output sinks)")
        self.srclist = tk.Listbox(side, bg=SURF0, fg=TEXT, selectbackground=MAUVE,
                                  selectforeground=BASE, relief="flat",
                                  highlightthickness=0, height=7,
                                  font=("JetBrainsMono Nerd Font", 9))
        self.srclist.pack(fill="x", padx=10, pady=2)
        srow = tk.Frame(side, bg=BASE); srow.pack(fill="x", padx=10)
        btn(srow, "Add", self.add_source).pack(side="left", expand=True, fill="x", padx=2)
        btn(srow, "Edit", self.edit_source).pack(side="left", expand=True, fill="x", padx=2)
        btn(srow, "Del", self.del_source).pack(side="left", expand=True, fill="x", padx=2)
        btn(srow, "Detect…", self.detect).pack(side="left", expand=True, fill="x", padx=2)

        # output
        lbl("Output file")
        self.path_var = tk.StringVar(value=DEFAULT_PATH)
        tk.Entry(side, textvariable=self.path_var, bg=SURF0, fg=TEXT,
                 insertbackground=TEXT, relief="flat").pack(fill="x", padx=10, pady=2)
        grow = tk.Frame(side, bg=BASE); grow.pack(fill="x", padx=10, pady=8)
        btn(grow, "Preview", self.preview).pack(side="left", expand=True, fill="x", padx=2)
        btn(grow, "Generate", self.generate, GREEN).pack(side="left", expand=True, fill="x", padx=2)

    # ── helpers ──────────────────────────────────────────────────────────────
    def _apply_scalars(self):
        try:
            self.q = float(self.q_var.get())
        except ValueError:
            pass
        try:
            self.grange = max(3.0, float(self.r_var.get()))
        except ValueError:
            pass
        self.chart.redraw()

    def flatten(self):
        for b in self.bands:
            b[1] = 0.0
        self.chart.redraw()

    def solved_gains(self):
        """Filter gains so the summed response passes through the dots.

        Off → dots are the gains (raw). On → least-squares (ridge) solve that
        compensates for band overlap, so the realized curve follows the dots
        and stays smooth instead of rippling/overshooting at any Q.
        """
        bands = self.bands
        n = len(bands)
        if not self.fit_var.get() or n < 2:
            return [g for _, g in bands]
        q = self.q
        logs = [math.log10(b[0]) for b in bands]
        tgt_pts = [b[1] for b in bands]
        # dense target: linear interp of dots across the log-freq span
        S = 96
        fr, tgt = [], []
        for k in range(S):
            lf = logs[0] + (logs[-1] - logs[0]) * k / (S - 1)
            fr.append(10 ** lf)
            for i in range(n - 1):
                if logs[i] <= lf <= logs[i + 1]:
                    a = (lf - logs[i]) / (logs[i + 1] - logs[i])
                    tgt.append(tgt_pts[i] * (1 - a) + tgt_pts[i + 1] * a)
                    break
            else:
                tgt.append(tgt_pts[-1])
        # per-unit-gain shape of each band at each sample freq
        M = [[peaking_db(fr[k], bands[j][0], 1.0, q) for j in range(n)]
             for k in range(S)]
        MtM = [[sum(M[k][i] * M[k][j] for k in range(S)) for j in range(n)]
               for i in range(n)]
        Mtt = [sum(M[k][i] * tgt[k] for k in range(S)) for i in range(n)]
        lam = 1e-3 * sum(MtM[i][i] for i in range(n)) / n   # ridge: keep stable
        for i in range(n):
            MtM[i][i] += lam
        return solve(MtM, Mtt)

    def _refresh_sources(self):
        self.srclist.delete(0, "end")
        for s in self.sources:
            self.srclist.insert("end", f"{s['id']:<8} {s['desc']}")

    # ── sources CRUD ─────────────────────────────────────────────────────────
    def add_source(self, prefill=None):
        self._source_dialog(prefill)

    def edit_source(self):
        sel = self.srclist.curselection()
        if sel:
            self._source_dialog(self.sources[sel[0]], index=sel[0])

    def del_source(self):
        sel = self.srclist.curselection()
        if sel:
            self.sources.pop(sel[0])
            self._refresh_sources()

    def _source_dialog(self, data, index=None):
        d = data or {}
        top = tk.Toplevel(self, bg=BASE)
        top.title("Source")
        top.transient(self)
        top.grab_set()
        fields = [("id", "id (→ eq_<id>)", d.get("id", "")),
                  ("desc", "description", d.get("desc", "")),
                  ("target", "target.object", d.get("target", "")),
                  ("prio", "priority", str(d.get("prio", 10000)))]
        vars_ = {}
        for i, (key, label, val) in enumerate(fields):
            tk.Label(top, text=label, bg=BASE, fg=TEXT, anchor="w").grid(
                row=i, column=0, sticky="w", padx=8, pady=4)
            v = tk.StringVar(value=val)
            tk.Entry(top, textvariable=v, width=42, bg=SURF0, fg=TEXT,
                     insertbackground=TEXT, relief="flat").grid(
                         row=i, column=1, padx=8, pady=4)
            vars_[key] = v

        def save():
            try:
                prio = int(vars_["prio"].get())
            except ValueError:
                prio = 10000
            entry = {"id": vars_["id"].get().strip() or "eq",
                     "desc": vars_["desc"].get().strip() or "EQ",
                     "target": vars_["target"].get().strip(),
                     "prio": prio}
            if index is None:
                self.sources.append(entry)
            else:
                self.sources[index] = entry
            self._refresh_sources()
            top.destroy()

        tk.Button(top, text="Save", command=save, bg=GREEN, fg=BASE,
                  relief="flat").grid(row=len(fields), column=1, sticky="e",
                                      padx=8, pady=8)

    def detect(self):
        try:
            out = subprocess.run(["pw-dump"], capture_output=True, text=True,
                                 timeout=5).stdout
            objs = json.loads(out)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Detect", f"pw-dump failed: {e}")
            return
        sinks = []
        for o in objs:
            p = (o.get("info") or {}).get("props") or {}
            if p.get("media.class") == "Audio/Sink" and \
               str(p.get("node.name", "")).startswith("alsa_output"):
                sinks.append((p["node.name"], p.get("node.description", "")))
        if not sinks:
            messagebox.showinfo("Detect", "No alsa_output sinks found.")
            return
        top = tk.Toplevel(self, bg=BASE)
        top.title("Detected sinks")
        top.transient(self); top.grab_set()
        lb = tk.Listbox(top, bg=SURF0, fg=TEXT, width=70, height=min(12, len(sinks)),
                        selectbackground=MAUVE, selectforeground=BASE, relief="flat")
        lb.pack(padx=8, pady=8)
        for name, desc in sinks:
            lb.insert("end", f"{desc}  —  {name}")

        def pick():
            s = lb.curselection()
            if s:
                name, desc = sinks[s[0]]
                top.destroy()
                slug = "".join(c for c in desc.lower().split(" ")[0] if c.isalnum())
                self._source_dialog({"id": slug or "eq", "desc": desc,
                                     "target": name, "prio": 10000})
        tk.Button(top, text="Use", command=pick, bg=GREEN, fg=BASE,
                  relief="flat").pack(pady=(0, 8))

    # ── config generation ────────────────────────────────────────────────────
    def _build_config(self):
        pairs = sorted(zip((b[0] for b in self.bands), self.solved_gains()))
        filt = "\n".join(
            f"                          {{ type = bq_peaking  freq = {f:>10.3f}"
            f"  q = {self.q:.4f}  gain = {g:>6.2f} }}" for f, g in pairs)
        blocks = []
        for s in self.sources:
            sink = f"effect_input.eq_{s['id']}"
            outn = f"effect_output.eq_{s['id']}"
            blocks.append(f"""    {{   name = libpipewire-module-filter-chain
        args = {{
            node.description = "{s['desc']}"
            media.name       = "{s['desc']}"
            filter.graph = {{
                nodes = [
                    {{ type = builtin  name = eq  label = param_eq
                      config = {{
                          filters = [
{filt}
                          ]
                      }}
                    }}
                ]
            }}
            capture.props = {{
                node.name        = "{sink}"
                media.class      = Audio/Sink
                audio.channels   = 2
                audio.position   = [ FL FR ]
                priority.session = {s['prio']}
                priority.driver  = {s['prio']}
            }}
            playback.props = {{
                node.name      = "{outn}"
                node.passive   = true
                audio.channels = 2
                audio.position = [ FL FR ]
                target.object  = "{s['target']}"
            }}
        }}
    }}""")
        header = ("# Generated by pweq-gen. Parametric EQ via param_eq builtin;\n"
                  "# inputs/outputs omitted so the mono chain auto-duplicates to\n"
                  "# FL/FR. One filter-chain per output source.\n"
                  "# Verify: wpctl status | grep effect_input.eq_\n\n")
        return header + "context.modules = [\n" + "\n".join(blocks) + "\n]\n"

    def preview(self):
        if not self.sources:
            messagebox.showwarning("Preview", "Add at least one source first.")
            return
        top = tk.Toplevel(self, bg=BASE)
        top.title("Preview")
        top.geometry("760x560")
        txt = tk.Text(top, bg=BASE, fg=TEXT, insertbackground=TEXT, relief="flat",
                      font=("JetBrainsMono Nerd Font", 9), wrap="none")
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", self._build_config())
        txt.config(state="disabled")

    def load(self):
        path = filedialog.askopenfilename(
            initialdir=os.path.dirname(DEFAULT_PATH),
            filetypes=[("conf", "*.conf"), ("all", "*")])
        if not path:
            return
        import re
        text = open(path).read()
        fre = [float(x) for x in re.findall(r'(?i)(?:"?freq"?)\s*=\s*([-\d.]+)', text)]
        gns = [float(x) for x in re.findall(r'(?i)(?:"?gain"?)\s*=\s*([-\d.]+)', text)]
        qs = [float(x) for x in re.findall(r'(?i)(?<![a-z])"?q"?\s*=\s*([-\d.]+)', text)]
        if not (fre and len(fre) == len(gns)):
            messagebox.showerror("Load", "No EQ bands found in file.")
            return
        seen = {}
        for f, g in zip(fre, gns):       # collapse duplicated L/R bands by freq
            seen.setdefault(round(f, 3), [f, g])
        self.bands = sorted(seen.values(), key=lambda b: b[0])
        if qs:
            self.q = qs[0]
            self.q_var.set(str(self.q))
        mx = max((abs(g) for _, g in self.bands), default=12)
        if mx > self.grange:
            self.r_var.set(str(int(math.ceil(mx / 3) * 3)))
        self.chart.redraw()
        messagebox.showinfo("Load", f"Loaded {len(self.bands)} bands.")

    def generate(self):
        if not self.sources:
            messagebox.showwarning("Generate", "Add at least one source first.")
            return
        path = os.path.expanduser(self.path_var.get())
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            shutil.copy2(path, path + ".bak")
        with open(path, "w") as f:
            f.write(self._build_config())
        messagebox.showinfo(
            "Generate",
            f"Wrote {path}\n" + (".bak backup made\n" if os.path.exists(path + ".bak") else "")
            + "\nRestart PipeWire:\n  systemctl --user restart pipewire")


if __name__ == "__main__":
    App().mainloop()
