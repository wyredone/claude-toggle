"""Claude Toggle window. Double-click this file to open it.

Run with --sandbox FOLDER to try the buttons without touching Claude or the server.
"""
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

import core

CONTEXTS = {"262K (recommended)": 262144, "131K (less GPU memory)": 131072}
MODES = {"claude": "Claude (claude.ai)", "local": "Local LLM",
         "other": "Another third-party setup"}


class App:
    def __init__(self, root, config, system, sandbox=False):
        self.root, self.config, self.system = root, config, system
        self.messages = queue.Queue()
        self.busy = False
        self.checking = False

        root.title("Claude Toggle" + (" (sandbox)" if sandbox else ""))
        root.resizable(False, False)
        frame = ttk.Frame(root, padding=18)
        frame.grid()

        self.mode_text = tk.StringVar(value="Checking...")
        self.server_text = tk.StringVar(value="Checking...")
        for row, (label, var) in enumerate((("Claude Desktop is set to:", self.mode_text),
                                            ("Local server:", self.server_text))):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=2)
            ttk.Label(frame, textvariable=var, font=("Segoe UI", 10, "bold")).grid(
                row=row, column=1, sticky="w", padx=(10, 0), pady=2)

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", pady=14)
        buttons.columnconfigure((0, 1), weight=1, uniform="b")
        style = ttk.Style()
        style.configure("Big.TButton", font=("Segoe UI", 12), padding=12)
        self.claude_button = ttk.Button(buttons, text="Use Claude", style="Big.TButton",
                                        command=self.use_claude)
        self.local_button = ttk.Button(buttons, text="Use Local LLM", style="Big.TButton",
                                       command=self.use_local)
        self.claude_button.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.local_button.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        options = ttk.LabelFrame(frame, text="Options", padding=10)
        options.grid(row=3, column=0, columnspan=2, sticky="ew")
        ttk.Label(options, text="Local context size:").grid(row=0, column=0, sticky="w")
        self.context = tk.StringVar(value=next(iter(CONTEXTS)))
        ttk.Combobox(options, textvariable=self.context, values=list(CONTEXTS),
                     state="readonly", width=24).grid(row=0, column=1, sticky="w", padx=8)
        self.fast = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text="Thinking off (quicker local replies)",
                        variable=self.fast).grid(row=1, column=0, columnspan=2,
                                                 sticky="w", pady=(8, 0))
        self.stop_server = tk.BooleanVar(value=True)
        ttk.Checkbutton(options, text="Stop the local server when switching to Claude",
                        variable=self.stop_server).grid(row=2, column=0, columnspan=2,
                                                        sticky="w")

        self.progress = tk.StringVar(value="Switching closes and reopens Claude Desktop.")
        ttk.Label(frame, textvariable=self.progress, wraplength=400, justify="left").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(12, 0))

        self.tray = None
        self.setup_tray(frame)
        self.poll_messages()
        self.refresh_status()

    def setup_tray(self, frame):
        try:
            import pystray
            from PIL import Image, ImageDraw
            image = Image.new("RGBA", (64, 64))
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((1, 1, 62, 62), radius=14, fill="#193447")
            draw.polygon([(10, 20), (39, 20), (39, 12), (55, 25),
                          (39, 36), (39, 29), (10, 29)], fill="#f6ac77")
            draw.polygon([(54, 44), (25, 44), (25, 52), (9, 39),
                          (25, 28), (25, 35), (54, 35)], fill="#77e3cf")

            def item(label, action, default=False):
                return pystray.MenuItem(label, lambda: self.messages.put(("tray", action)),
                                        default=default)

            menu = pystray.Menu(item("Show Claude Toggle", self.show, True),
                                item("Use Claude", self.use_claude),
                                item("Use Local LLM", self.use_local),
                                item("Exit", self.quit))
            self.tray = pystray.Icon("ClaudeToggle", image, self.root.title(), menu)
            self.tray.run_detached()
        except Exception:
            self.tray = None
            self.progress.set("Tray unavailable. Check requirements.txt.")
            return
        ttk.Button(frame, text="Hide to tray", command=self.root.withdraw).grid(
            row=5, column=1, sticky="e", pady=(8, 0))
        self.root.protocol("WM_DELETE_WINDOW", self.quit)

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
                self.mode_text.set(value[0])
                self.server_text.set(value[1])
                self.checking = False
                if self.tray:
                    self.tray.title = f"{self.root.title()} - {value[0]} - {value[1]}"
            elif kind == "error":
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
            mode = "Unknown (settings unreadable)"
        try:
            state, context = self.system.server_status()
            server = {"ready": "Running", "loading": "Loading...",
                      "stopped": "Stopped"}[state]
            if context:
                server += f" ({context // 1024}K context)"
        except Exception:
            server = "Unknown"
        self.messages.put(("status", (mode, server)))

    def check_status(self):
        if not self.checking:
            self.checking = True
            threading.Thread(target=self.read_status, daemon=True).start()

    def refresh_status(self):
        self.check_status()
        self.root.after(5000, self.refresh_status)

    def set_busy(self, busy):
        self.busy = busy
        for button in (self.claude_button, self.local_button):
            button.state(["disabled" if busy else "!disabled"])

    def confirm(self, target):
        return messagebox.askokcancel(
            "Claude Toggle",
            f"Switch to {target}?\n\nClaude Desktop will be force-closed and reopened. "
            "Anything it is working on will stop, including Code sessions and their "
            "terminals.", icon="warning", parent=self.root)

    def run(self, task):
        self.set_busy(True)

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
