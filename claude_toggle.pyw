"""Claude Toggle window. Double-click this file to open it.

Run with --sandbox FOLDER to try the buttons without touching Claude or the server.
"""
import os
from pathlib import Path
from PIL import Image, ImageTk
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

import core

ASSETS = Path(__file__).resolve().parent / "assets"
BASE, PANEL, LINE = "#0c1327", "#161f38", "#303c59"
WHITE, MUTED = "#f3f6ff", "#b6c3dd"
CORAL, MINT = "#ffab88", "#83e8cd"

CONTEXTS = {"262K (recommended)": 262144, "131K (less GPU memory)": 131072}
MODES = {"claude": "Claude (claude.ai)", "local": "Local LLM",
         "other": "Other gateway"}


class App:
    def __init__(self, root, config, system, sandbox=False):
        self.root, self.config, self.system = root, config, system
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
                (0, "Use Claude", "cloud", CORAL, "#ffc2ab", self.use_claude),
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
        label(options, "Local model", WHITE, 11, True).grid(row=0, column=0, sticky="w")
        label(options, core.MODEL_LABEL, MUTED, 9).grid(row=0, column=1, sticky="e")
        tk.Frame(options, height=1, bg=LINE).grid(row=1, column=0, columnspan=2,
                                                sticky="ew", pady=12)
        label(options, "Context size").grid(row=2, column=0, sticky="w", padx=(0, 28))
        self.context = tk.StringVar(value=next(iter(CONTEXTS)))
        combo = ttk.Combobox(options, textvariable=self.context, values=list(CONTEXTS),
                             state="readonly", width=24, font=("Segoe UI", 10))
        combo.grid(row=2, column=1, sticky="e")
        self.fast = tk.BooleanVar(value=False)
        self.stop_server = tk.BooleanVar(value=True)
        self.claude_button, self.local_button = buttons.winfo_children()
        self.controls = [self.claude_button, self.local_button, combo]
        for row, (title, var) in enumerate((
                ("Turn off thinking for faster replies", self.fast),
                ("Stop the local server when switching to Claude", self.stop_server)), 3):
            check = ttk.Checkbutton(options, text=title, variable=var, cursor="hand2")
            check.grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 0))
            self.controls.append(check)

        self.progress = tk.StringVar(value="Switching closes and reopens Claude Desktop.")
        footer = tk.Frame(frame, bg=BASE)
        footer.grid(row=4, column=0, sticky="ew")
        self.notice = label(footer, image=self.icons["switch"])
        self.notice.pack(side="left", padx=(0, 8))
        label(footer, textvariable=self.progress, color=MUTED, size=9,
              wraplength=360, justify="left").pack(side="left")
        self.tray = None
        self.setup_tray(header)
        self.poll_messages()
        self.refresh_status()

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
            self.progress.set("Wait for the switch to finish before exiting.")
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
            elif kind == "error":
                self.notice.configure(image=self.icons["warning"])
                self.progress.set("The switch did not finish.")
                messagebox.showerror("Claude Toggle", value, parent=self.root)
            elif kind == "finished":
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
        self.messages.put(("status", (mode, server, state)))

    def check_status(self):
        if not self.checking:
            self.checking = True
            threading.Thread(target=self.read_status, daemon=True).start()

    def refresh_status(self):
        self.check_status()
        self.root.after(5000, self.refresh_status)

    def set_busy(self, busy):
        self.busy = busy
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
        if not self.busy and self.confirm("the local LLM"):
            context, fast = CONTEXTS[self.context.get()], self.fast.get()
            self.run(lambda report: core.switch_to_local(
                self.config, self.system, context, fast, report))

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
