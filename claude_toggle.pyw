"""Claude Toggle window. Double-click this file to open it.

Run with --sandbox FOLDER to try the buttons without touching Claude or the server.
"""
import json
import os
from pathlib import Path
from PIL import Image, ImageTk
import queue
import sys
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox, ttk

import benchmark
import core
import models

ASSETS = Path(__file__).resolve().parent / "assets"
BASE, PANEL, LINE = "#0c1327", "#161f38", "#303c59"
WHITE, MUTED = "#f3f6ff", "#b6c3dd"
CORAL, MINT = "#ffab88", "#83e8cd"

CONTEXTS = {"Auto": 0, **{f"{c//1024}K": c for c in models.CONTEXTS}}
PRESETS = {k: f"{m['title']}  ·  {m['label']}" for k, m in models.MODELS.items()}
MODES = {"claude": "Claude (claude.ai)", "local": "Local LLM",
         "other": "Other gateway"}


class App:
    def __init__(self, root, config, system, sandbox=False):
        self.root, self.config, self.system = root, config, system
        self.sandbox = sandbox
        self.gpus = []
        self.board = None
        self.bench_cancel = None
        self.history = Path(os.environ["LOCALAPPDATA"]) / "ClaudeToggle" / "benchmarks.csv"
        self.cancel = None
        self.messages = queue.Queue()
        self.busy = False
        self.checking = False

        root.title("Claude Toggle" + (" (sandbox)" if sandbox else ""))
        root.resizable(False, False)
        root.iconbitmap(default=str(ASSETS / "app.ico"))
        root.configure(bg=BASE)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.icons = {name: tk.PhotoImage(file=str(ASSETS / f"{name}.png"))
                      for name in ("cloud", "local", "ready", "stopped", "loading",
                                   "warning", "switch", "tray")}
        with Image.open(ASSETS / "app.ico") as icon:
            self.icons["app"] = ImageTk.PhotoImage(icon.ico.getimage((48, 48)))
            self.tray_image = icon.ico.getimage((64, 64)).copy()

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TCheckbutton", background=PANEL, foreground=WHITE,
                        font=("Segoe UI", 10), indicatorbackground=BASE,
                        indicatorforeground=BASE, indicatormargin=8, padding=0)
        style.map("TCheckbutton", background=[("active", PANEL)],
                  foreground=[("disabled", MUTED)],
                  indicatorbackground=[("selected", MINT), ("active", LINE)])
        style.configure("TCombobox", padding=5, arrowcolor=MUTED,
                        bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                        background=LINE, foreground=WHITE)
        style.map("TCombobox", fieldbackground=[("readonly", BASE)],
                  foreground=[("readonly", WHITE)], selectbackground=[("readonly", BASE)],
                  selectforeground=[("readonly", WHITE)])
        root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 10))

        def label(parent, text="", color=WHITE, size=10, bold=False, **kwargs):
            return tk.Label(parent, text=text, bg=parent["bg"], fg=color, bd=0,
                            font=("Segoe UI", size, "bold" if bold else "normal"), **kwargs)

        frame = tk.Frame(root, bg=BASE, padx=22, pady=20)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        header = tk.Frame(frame, bg=BASE)
        header.grid(row=0, column=0, sticky="ew")
        label(header, image=self.icons["app"]).pack(side="left", padx=(0, 12))
        label(header, root.title(), WHITE, 17, True).pack(side="left")

        status = tk.Frame(frame, bg=PANEL, padx=14, pady=12)
        status.grid(row=1, column=0, sticky="ew", pady=(18, 12))
        status.columnconfigure((0, 2), weight=1, uniform="status")
        self.mode_text = tk.StringVar(value="Checking...")
        self.server_text = tk.StringVar(value="Checking...")
        for col, title, var in ((0, "Desktop mode", self.mode_text),
                                (2, "Local server", self.server_text)):
            label(status, title, MUTED, 9).grid(row=0, column=col, sticky="w")
            field = label(status, textvariable=var, image=self.icons["loading"],
                          compound="left", bold=True, anchor="w")
            field.grid(row=1, column=col, sticky="w", pady=(4, 0))
            if col == 0:
                self.mode_field = field
            else:
                self.server_field = field
        tk.Frame(status, width=1, bg=LINE).grid(row=0, column=1, rowspan=2,
                                               sticky="ns", padx=14)

        buttons = tk.Frame(frame, bg=BASE)
        buttons.grid(row=2, column=0, sticky="ew")
        buttons.columnconfigure((0, 1), weight=1, uniform="actions")
        for col, title, icon, accent, hover, action in (
                (0, "Claude Cloud", "cloud", CORAL, "#ffc2ab", self.use_claude),
                (1, "Use Local LLM", "local", MINT, "#a4f5df", self.use_local)):
            name = icon + ".TButton"
            style.configure(name, font=("Segoe UI", 11, "bold"), padding=(16, 12),
                            background=accent, foreground=BASE, borderwidth=0, relief="flat")
            style.map(name, background=[("disabled", LINE), ("active", hover)],
                      foreground=[("disabled", MUTED)])
            button = ttk.Button(buttons, text="  " + title, image=self.icons[icon],
                                compound="left", command=action, style=name, cursor="hand2")
            button.grid(row=0, column=col, sticky="ew", padx=(0, 6) if not col else (6, 0))

        options = tk.Frame(frame, bg=PANEL, padx=15, pady=14)
        options.grid(row=3, column=0, sticky="ew", pady=(18, 14))
        options.columnconfigure(1, weight=1)
        self.claude_button, self.local_button = buttons.winfo_children()
        self.controls = [self.claude_button, self.local_button]
        label(options, "Recommended models", WHITE, 11, True).grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.file_status = label(options, color=MUTED, size=9)
        self.file_status.grid(row=0, column=1, sticky="e")
        default = "balanced"
        if not sandbox:
            if models.installed(system.llm_dir, "legacy"):
                default = "legacy"
            try:
                saved = core.read_json(config.profile).get("inferenceModels", [])
                if saved and isinstance(saved, list) and isinstance(saved[0], dict):
                    for key, model in models.MODELS.items():
                        if saved[0].get("labelOverride") == model["label"] + " (local)":
                            default = key
            except (core.ToggleError, OSError, ValueError):
                pass
        self.preset = tk.StringVar(value=PRESETS[default])
        self.gpu = tk.StringVar(value="Auto")
        self.context = tk.StringVar(value="Auto")

        def picker(var, values, row, col, width):
            box = ttk.Combobox(options, textvariable=var, values=list(values),
                               state="readonly", width=width, font=("Segoe UI", 10))
            box.grid(row=row, column=col, sticky="ew", pady=(7, 0))
            box.bind("<<ComboboxSelected>>", self.update_plan)
            self.controls.append(box)
            return box

        self.selector = picker(self.preset, PRESETS.values(), 1, 0, 40)
        self.download_btn = tk.Button(options, text="Download", bg=LINE, fg=MINT,
                activebackground=BASE, activeforeground=WHITE, disabledforeground=MUTED,
                relief="flat", bd=0, font=("Segoe UI", 10, "bold"), padx=12,
                cursor="hand2", command=self.download)
        self.download_btn.grid(row=1, column=1, sticky="nsew", padx=(10, 0), pady=(7, 0))
        tk.Frame(options, height=1, bg=LINE).grid(row=2, column=0, columnspan=2,
                                                sticky="ew", pady=12)
        label(options, "GPU selection", MUTED, 9).grid(row=3, column=0, sticky="w")
        label(options, "Context", MUTED, 9).grid(row=3, column=1, sticky="w", padx=(10, 0))
        self.gpu_picker = picker(self.gpu, ["Auto", "All GPUs"], 4, 0, 24)
        picker(self.context, CONTEXTS, 4, 1, 10).grid_configure(padx=(10, 0))
        self.vram = label(options, "Checking CUDA devices...", MUTED, 9, justify="left")
        self.vram.grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))
        self.estimate = label(options, color=MINT, size=9, wraplength=425, justify="left")
        self.estimate.grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.fast = tk.BooleanVar(value=False)
        self.stop_server = tk.BooleanVar(value=True)
        self.update_plan()
        for row, (title, var) in enumerate((
                ("Turn off thinking for faster replies", self.fast),
                ("Stop the local server when switching to Claude", self.stop_server)), 7):
            check = ttk.Checkbutton(options, text=title, variable=var, cursor="hand2")
            check.grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 0))
            self.controls.append(check)

        tools = tk.Frame(frame, bg=BASE)
        tools.grid(row=4, column=0, sticky="ew", pady=(0, 12))
        self.bench_button = tk.Button(tools, text="Test running model", bg=LINE,
                fg=MINT, activebackground=PANEL, activeforeground=WHITE, relief="flat",
                font=("Segoe UI", 10, "bold"), cursor="hand2", padx=12, pady=5,
                command=self.benchmark, state="disabled" if sandbox else "normal")
        self.bench_button.pack(side="left")
        self.history_button = tk.Button(tools, text="CSV", bg=BASE, fg=MUTED,
                activebackground=PANEL, activeforeground=WHITE, relief="flat", cursor="hand2",
                font=("Segoe UI", 9), command=self.open_history,
                state="normal" if not sandbox and self.history.exists() else "disabled")
        self.history_button.pack(side="right")
        self.batch_button = tk.Button(tools, text="Test all GPUs", bg=LINE, fg=MINT,
                activebackground=PANEL, activeforeground=WHITE, relief="flat", padx=10, pady=5,
                font=("Segoe UI", 10, "bold"), cursor="hand2", command=self.batch,
                state="disabled" if sandbox else "normal")
        self.batch_button.pack(side="left", padx=6)
        tk.Button(tools, text="Rankings", bg=BASE, fg=MUTED, activebackground=PANEL,
                  activeforeground=WHITE, relief="flat", cursor="hand2", font=("Segoe UI", 9),
                  command=self.rankings, state="disabled" if sandbox else "normal").pack(side="left")
        self.progress = tk.StringVar(value="Switching closes and reopens Claude Desktop.")
        footer = tk.Frame(frame, bg=BASE)
        footer.grid(row=5, column=0, sticky="ew")
        self.notice = label(footer, image=self.icons["switch"])
        self.notice.pack(side="left", padx=(0, 8))
        label(footer, textvariable=self.progress, color=MUTED, size=9,
              wraplength=360, justify="left").pack(side="left")
        self.tray = None
        self.setup_tray(header)
        self.poll_messages()
        self.refresh_status()

    def selection(self):
        key = next(k for k, name in PRESETS.items() if name == self.preset.get())
        gpu = {"Auto": "auto", "All GPUs": "all"}.get(self.gpu.get(), self.gpu.get().split()[0])
        if self.gpu.get() in dict(models.targets([])):
            gpu = self.gpu.get()
        return key, gpu, CONTEXTS[self.context.get()]

    def update_plan(self, event=None):
        key, gpu, context = self.selection()
        model = models.MODELS[key]
        present = not self.sandbox and models.installed(self.system.llm_dir, key)
        size = model.get("size", 0)
        if present:
            size = models.model_path(self.system.llm_dir, key).stat().st_size
        self.file_status.configure(text=f"{size/1e9:.1f} GB" if size else "Local file")
        if self.cancel is None:
            self.download_btn.configure(text="Installed" if present else
                ("Local only" if key == "legacy" else "Download"),
                state="disabled" if self.busy or present or self.sandbox or key == "legacy" else "normal")
        if self.sandbox:
            note = "Sandbox mode  ·  Downloads and hardware checks disabled"
        elif not size:
            note = "Existing Q3 file missing. Choose a recommended model."
        elif self.gpus:
            try:
                planned = models.plan(models.Settings(context, False, key, gpu), self.gpus, size)
                note = f"Estimated  ·  {planned.devices}  ·  {planned.context//1024}K context"
            except ValueError:
                note = "No fit with current free VRAM. Rechecked after unload."
        else:
            note = f"Recommended context up to {model['context']//1024}K  ·  CUDA required"
        self.estimate.configure(text=note)

    def download(self):
        if self.cancel is not None:
            self.cancel.set()
            self.download_btn.configure(text="Pausing...", state="disabled")
            return
        if self.busy or self.sandbox:
            return
        key, _, _ = self.selection()
        model = models.MODELS[key]
        if not messagebox.askokcancel("Download recommended model",
                f"{model['filename']}\n{model['size']/1e9:.2f} GB from Hugging Face\n"
                f"{model['repo']}\n\nSave to {self.system.llm_dir / 'models'}?",
                parent=self.root):
            return
        self.cancel = threading.Event()
        self.download_btn.configure(text="Pause", state="normal")
        self.run(lambda report: models.download(self.system.llm_dir, key, report, self.cancel))

    def select_fastest(self):
        if self.busy or self.sandbox:
            return
        try:
            key, row = benchmark.fastest(self.score_rows, self.system.llm_dir, self.gpus)
        except (core.ToggleError, OSError) as exc:
            messagebox.showinfo("Use fastest", str(exc), parent=self.board)
            return
        self.preset.set(PRESETS[key])
        self.gpu.set(row["gpu"])
        self.context.set("8K")
        self.fast.set(False)
        self.update_plan()
        self.progress.set(f"Fastest available: {row['gpu']} at {row['generation_tps']} tokens/s. "
                          "Choose Use Local LLM to switch.")
        self.board.destroy()
        self.show()

    def rankings(self, rows=None):
        if rows is None:
            try:
                rows = json.loads(self.history.with_name("rankings.json").read_text(encoding="utf8"))
            except FileNotFoundError:
                rows = []
            except (OSError, ValueError) as exc:
                messagebox.showerror("Rankings", str(exc), parent=self.root)
                return
        if self.board is None or not self.board.winfo_exists():
            win = self.board = tk.Toplevel(self.root, bg=BASE, padx=16, pady=14)
            win.title("Claude Toggle  ·  GPU rankings")
            tk.Label(win, text="Local speed rankings", bg=BASE, fg=WHITE,
                     font=("Segoe UI", 16, "bold")).pack(anchor="w")
            tk.Label(win, text="8K context   ·   Median of 3 runs   ·   Higher generation speed wins",
                     bg=BASE, fg=MUTED, font=("Segoe UI", 10)).pack(anchor="w", pady=(3, 12))
            style = ttk.Style(win)
            style.configure("Scores.Treeview", background=PANEL, fieldbackground=PANEL,
                            foreground=WHITE, rowheight=27, font=("Segoe UI", 10))
            style.configure("Scores.Treeview.Heading", background=LINE, foreground=WHITE)
            columns = ("Rank", "Model", "GPU", "Gen tok/s", "Prompt tok/s", "First text ms", "Status")
            self.scores = ttk.Treeview(win, columns=columns, show="headings", height=12,
                                       style="Scores.Treeview", selectmode="browse")
            for name, width in zip(columns, (50, 205, 106, 88, 108, 100, 95)):
                self.scores.heading(name, text=name)
                self.scores.column(name, width=width, anchor="center")
            scroll = ttk.Scrollbar(win, command=self.scores.yview)
            self.scores.configure(yscrollcommand=scroll.set)
            self.best_button = tk.Button(win, text="Use fastest", command=self.select_fastest,
                                         bg=MINT, fg=BASE, relief="flat", padx=12, pady=5)
            self.best_button.pack(side="bottom", anchor="e", pady=(6, 0))
            self.stop_batch = tk.Button(win, text="Stop benchmark", command=self.benchmark,
                                        bg=LINE, fg=WHITE, relief="flat", padx=10, pady=4)
            self.stop_batch.pack(side="bottom", anchor="e", pady=(8, 0))
            self.detail = tk.StringVar()
            tk.Label(win, textvariable=self.detail, bg=BASE, fg=MUTED, wraplength=730,
                     justify="left").pack(side="bottom", anchor="w", pady=(10, 0))
            scroll.pack(side="right", fill="y")
            self.scores.pack(fill="both", expand=True)
            self.scores.tag_configure("winner", foreground=MINT)
            self.scores.tag_configure("other", foreground=CORAL)
            self.scores.bind("<<TreeviewSelect>>", self.score_detail)
        self.stop_batch.configure(state="normal" if self.bench_cancel else "disabled")
        self.score_rows = rows
        self.best_button.configure(state="disabled" if self.busy or not rows else "normal")
        self.scores.delete(*self.scores.get_children())
        for i, row in enumerate(rows):
            done = "generation_tps" in row
            tag = "winner" if done and i == 0 else "other" if not done else "normal"
            self.scores.insert("", "end", iid=str(i), tags=(tag,), values=(
                i+1 if done else "—", row["model"], row["gpu"], row.get("generation_tps", "—"),
                row.get("prompt_tps", "—"), row.get("first_text_ms", "—"), row["status"].split(":")[0]))
        self.detail.set("Select a row for details." if rows else "Use Test all GPUs to build the rankings.")
        self.board.lift()

    def score_detail(self, event):
        selection = self.scores.selection()
        if selection:
            row = self.score_rows[int(selection[0])]
            self.detail.set(row["status"] if "utc" not in row else
                            f"{row['utc']}   ·   {row['devices']}   ·   {row['elapsed_s']} s per request")

    def batch(self):
        if self.busy or self.sandbox:
            return
        presets = [m["title"] for k, m in models.MODELS.items()
                   if models.installed(self.system.llm_dir, k)]
        if not presets:
            messagebox.showinfo("GPU benchmark", "Download a recommended model first.", parent=self.root)
            return
        if not messagebox.askokcancel("Benchmark all installed presets",
                f"{', '.join(presets)}\n\nTest each on RTX 3090, P40 and both GPUs at 8K context "
                f"({len(presets)*3} combinations). This may take a while.\n\n"
                "Local requests will be interrupted. Wait for active tasks to finish. "
                "The previous server will be restored afterward. Claude Desktop stays open.",
                parent=self.root):
            return
        self.bench_cancel = threading.Event()
        self.bench_button.configure(text="Stop benchmark")
        if self.board is not None and not self.board.winfo_exists():
            self.board = None
        self.progress.set("Checking installed models and CUDA devices...")

        def task(report):
            rows = benchmark.batch(self.config, self.system, self.history, report, self.bench_cancel,
                                    lambda data: self.messages.put(("rankings", data)))
            count = sum("generation_tps" in row for row in rows)
            state = "Stopped" if self.bench_cancel.is_set() else "Finished"
            report(f"{state}  ·  {count} ranked  ·  {len(rows)-count} skipped or failed")

        self.run(task)

    def open_history(self):
        try:
            os.startfile(self.history)
        except OSError:
            messagebox.showinfo("Benchmark history", str(self.history), parent=self.root)

    def benchmark(self):
        if self.bench_cancel is not None:
            self.bench_cancel.set()
            self.bench_button.configure(text="Stopping...", state="disabled")
            return
        if self.busy or self.sandbox:
            return
        if not messagebox.askokcancel("Local speed benchmark",
                "Test the model currently running on the local server?\n\n"
                "One warm-up and three timed runs use a fixed prompt. Other requests may "
                "wait. Leave Claude idle for comparable results.", parent=self.root):
            return
        self.bench_cancel = threading.Event()
        self.bench_button.configure(text="Stop benchmark")

        def task(report):
            result = benchmark.run(self.config, self.system, self.history, report, self.bench_cancel)
            if result:
                self.messages.put(("benchmark", result))
            else:
                report("Benchmark stopped. No result saved.")

        self.run(task)

    def setup_tray(self, header):
        try:
            import pystray

            def item(label, action, default=False):
                return pystray.MenuItem(label, lambda: self.messages.put(("tray", action)),
                                        default=default)

            menu = pystray.Menu(item("Show Claude Toggle", self.show, True),
                                item("Use Claude", self.use_claude),
                                item("Use Local LLM", self.use_local),
                                item("Exit", self.quit))
            self.tray = pystray.Icon("ClaudeToggle", self.tray_image, self.root.title(), menu)
            self.tray.run_detached()
        except Exception:
            self.tray = None
            self.progress.set("Tray unavailable. Check requirements.txt.")
            return
        tk.Button(header, text="  Hide to tray", image=self.icons["tray"], compound="left",
                  bg=BASE, fg=MUTED, activebackground=PANEL, activeforeground=WHITE,
                  relief="flat", bd=0, cursor="hand2", font=("Segoe UI", 9),
                  command=self.root.withdraw).pack(side="right", padx=(16, 0))

    def show(self):
        self.root.deiconify()
        self.root.lift()

    def quit(self):
        if self.busy:
            self.progress.set("Wait for the operation to finish or stop it first.")
            return
        if self.tray:
            self.tray.stop()
        self.root.destroy()

    # Worker threads never touch widgets; they post to this queue.
    def poll_messages(self):
        while not self.messages.empty():
            kind, value = self.messages.get()
            if kind == "tray":
                self.show()
                value()
                if value == self.quit and not self.busy:
                    return
            elif kind == "progress":
                self.progress.set(value)
            elif kind == "gpus":
                self.gpus = value
                choices = ["Auto", "All GPUs"] + [f"{g.device}  {g.name}" for g in value]
                if self.gpu.get() in dict(models.targets([])):
                    choices.append(self.gpu.get())
                self.gpu_picker.configure(values=choices)
                self.vram.configure(text="\n".join(
                    f"{g.device}  {g.name}    {g.free/1024:.1f} / {g.total/1024:.1f} GiB free"
                    for g in value) or ("VRAM monitoring disabled" if self.sandbox else "No CUDA devices visible to llama-server"))
                self.update_plan()
            elif kind == "status":
                mode, server, state = value
                self.mode_text.set("  " + mode)
                self.server_text.set("  " + server)
                icon = {MODES["claude"]: "cloud", MODES["local"]: "local",
                        MODES["other"]: "switch"}.get(mode, "warning")
                self.mode_field.configure(image=self.icons[icon])
                self.server_field.configure(image=self.icons[state])
                self.checking = False
                if self.tray:
                    self.tray.title = f"{self.root.title()} - {value[0]} - {value[1]}"
            elif kind == "rankings":
                if self.history.exists():
                    self.history_button.configure(state="normal")
                if self.board is None or self.board.winfo_exists():
                    self.rankings(value)
            elif kind == "benchmark":
                self.history_button.configure(state="normal")
                self.progress.set(f"{value['model']}  ·  {value['generation_tps']} tokens/s")
                messagebox.showinfo("Benchmark results",
                    f"{value['model']}  ·  {value['devices']}  ·  {value['context']//1024}K context\n"
                    f"Median of {value['runs']} runs, 128 output tokens each\n\n"
                    f"Generation     {value['generation_tps']} tokens/s\n"
                    f"Prompt processing     {value['prompt_tps']} tokens/s\n"
                    f"First text     {value['first_text_ms']} ms\n"
                    f"Total time     {value['elapsed_s']} s\n\nSaved to {self.history}",
                    parent=self.root)
            elif kind == "error":
                self.notice.configure(image=self.icons["warning"])
                self.progress.set("Benchmark failed." if self.bench_cancel else
                                  "Download failed." if self.cancel else "The switch did not finish.")
                messagebox.showerror("Claude Toggle", value, parent=self.root)
            elif kind == "finished":
                self.cancel = None
                self.bench_cancel = None
                self.bench_button.configure(text="Test running model")
                self.set_busy(False)
                self.check_status()
        self.root.after(150, self.poll_messages)

    def read_status(self):
        try:
            mode = MODES[self.config.mode()]
        except (core.ToggleError, OSError, ValueError):
            mode = "Settings unreadable"
        try:
            state, context = self.system.server_status()
            server = {"ready": "Running", "loading": "Loading...",
                      "stopped": "Stopped"}[state]
            if context:
                server += f" ({context // 1024}K context)"
        except Exception:
            server, state = "Unknown", "warning"
        try:
            gpus = [] if self.sandbox else models.devices(self.system.server_exe)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            gpus = []
        self.messages.put(("gpus", gpus))
        self.messages.put(("status", (mode, server, state)))

    def check_status(self):
        if not self.checking and self.bench_cancel is None:
            self.checking = True
            threading.Thread(target=self.read_status, daemon=True).start()

    def refresh_status(self):
        self.check_status()
        self.root.after(5000, self.refresh_status)

    def set_busy(self, busy):
        self.busy = busy
        if self.board is not None and self.board.winfo_exists():
            self.stop_batch.configure(state="normal" if self.bench_cancel else "disabled")
            self.best_button.configure(state="disabled" if busy or not self.score_rows else "normal")
        self.batch_button.configure(state="disabled" if busy or self.sandbox else "normal")
        self.bench_button.configure(state="disabled" if self.sandbox or
                                    (busy and self.bench_cancel is None) else "normal")
        self.update_plan()
        for button in self.controls:
            button.state(["disabled" if busy else "!disabled"])

    def confirm(self, target):
        return messagebox.askokcancel(
            "Claude Toggle",
            f"Switch to {target}?\n\nClaude Desktop will be force-closed and reopened. "
            "Anything it is working on will stop, including Code sessions and their "
            "terminals.", icon="warning", parent=self.root)

    def run(self, task):
        self.set_busy(True)
        self.notice.configure(image=self.icons["switch"])

        def work():
            try:
                task(lambda text: self.messages.put(("progress", text)))
            except Exception as e:  # shown to the user, since .pyw has no console
                self.messages.put(("error", str(e) or repr(e)))
            finally:
                self.messages.put(("finished", None))

        threading.Thread(target=work).start()

    def use_local(self):
        if self.busy:
            return
        key, gpu, context = self.selection()
        if not self.sandbox and not models.installed(self.system.llm_dir, key):
            self.progress.set("Download the selected model first or choose an installed preset.")
            return
        if self.confirm(self.preset.get()):
            fast = self.fast.get()
            self.run(lambda report: core.switch_to_local(
                self.config, self.system, context, fast, report, key, gpu))

    def use_claude(self):
        if not self.busy and self.confirm("Claude"):
            stop = self.stop_server.get()
            self.run(lambda report: core.switch_to_claude(
                self.config, self.system, stop, report))


def main(argv):
    if len(argv) == 2 and argv[0] == "--sandbox":
        config, system, sandbox = core.ClaudeConfig(argv[1]), core.DryRunSystem(), True
    elif not argv:
        folder = os.path.join(os.environ["LOCALAPPDATA"], "Claude-3p")
        config, system, sandbox = core.ClaudeConfig(folder), core.System(), False
    else:
        raise SystemExit("usage: claude_toggle.pyw [--sandbox FOLDER]")
    root = tk.Tk()
    App(root, config, system, sandbox)
    root.mainloop()


if __name__ == "__main__":
    main(sys.argv[1:])
