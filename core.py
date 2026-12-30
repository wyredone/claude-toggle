"""Switch Claude Desktop between claude.ai and a local llama.cpp server.

Claude Desktop (Windows) reads these from %LOCALAPPDATA%\\Claude-3p:
  claude_desktop_config.json   "deploymentMode": "1p" (claude.ai) or "3p" (gateway)
  configLibrary\\_meta.json     which saved gateway profile is applied
  configLibrary\\<id>.json      the gateway profile itself
This layout is not a public interface, so a Claude update could change it.
"""
import json
import models
from models import MODELS, Settings
import os
import http.client
import mmap
import tempfile
import contextlib
import psutil
import subprocess
import time
from pathlib import Path

PROFILE_ID = "7c1a0e52-3f4b-4d8a-9b61-10ca1c1a0de0"
PROFILE_NAME = "Local Qwen"
# Claude Desktop flags gateway model names it recognises as non-Anthropic, so the
# local model is listed under an alias. llama-server serves its one model whatever
# name is requested. The label shows what is really answering.
MODEL_ALIAS = "claude-local"
MODEL_LABEL = "Qwen3.6 35B (local)"
BASE_URL = "http://127.0.0.1:8080"
CLAUDE_APP_ID = r"shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)


class ToggleError(Exception):
    """A problem to show the user as written."""


def read_json(path):
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ToggleError(f"{path} is not valid JSON, so it was left alone.\n{e}") from e
    if not isinstance(data, dict):
        raise ToggleError(f"{path} does not hold a JSON object, so it was left alone.")
    return data



def replace_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path, data):
    if path.exists():
        previous = read_json(path)
        credential = previous.get("inferenceGatewayApiKey")
        if credential and not str(credential).startswith("__sealed__:v1:"):
            del previous["inferenceGatewayApiKey"]
        replace_bytes(path.with_name(path.name + ".toggle-bak"),
                      json.dumps(previous, indent=2).encode())
    replace_bytes(path, json.dumps(data, indent=2).encode())


class ClaudeConfig:
    def __init__(self, claude_dir):
        self.dir = Path(claude_dir)
        self.desktop = self.dir / "claude_desktop_config.json"
        self.meta = self.dir / "configLibrary" / "_meta.json"
        self.profile = self.dir / "configLibrary" / f"{PROFILE_ID}.json"

    def mode(self):
        """'claude', 'local', or 'other' (some other third-party setup)."""
        if read_json(self.desktop).get("deploymentMode") == "1p":
            return "claude"
        applied = read_json(self.meta).get("appliedId")
        if not applied:
            return "claude"
        if not isinstance(applied, str) or Path(applied).name != applied or ":" in applied:
            raise ToggleError("Invalid applied profile ID.")
        profile = read_json(self.dir / "configLibrary" / f"{applied}.json")
        if not profile.get("inferenceProvider"):
            return "claude"
        return "local" if applied == PROFILE_ID else "other"

    def validate(self, local):
        mode = read_json(self.desktop).get("deploymentMode")
        if mode not in (None, "1p", "3p"):
            raise ToggleError("Unrecognized Claude deployment mode. No settings changed.")
        if local:
            meta = read_json(self.meta)
            if not isinstance(meta.get("entries", []), list):
                raise ToggleError("Unexpected Claude profile library format.")
            profile = read_json(self.profile)
            if profile.get("inferenceProvider", "gateway") != "gateway":
                raise ToggleError("The local profile belongs to another provider.")

    def use_local(self, api_key, label=MODEL_LABEL):
        if not api_key.startswith("__sealed__:v1:"):
            raise ToggleError("Refusing to write an unsealed gateway key.")
        # Read everything first so a damaged file stops the switch before any write.
        desktop = read_json(self.desktop)
        meta = read_json(self.meta)
        profile = read_json(self.profile)
        entries = meta.get("entries", [])
        if not isinstance(entries, list):
            raise ToggleError(f"Unexpected 'entries' value in {self.meta}.")

        profile.update({
            "inferenceProvider": "gateway",
            "inferenceCredentialKind": "static",
            "inferenceGatewayBaseUrl": BASE_URL,
            "inferenceGatewayApiKey": api_key,
            "inferenceGatewayAuthScheme": "bearer",
            "inferenceModels": [{"name": MODEL_ALIAS, "labelOverride": label}],
            "deploymentDisplayName": PROFILE_NAME,
            "desktopHome": "standard",
            "disableDeploymentModeChooser": False,
        })
        profile.pop("chatTabEnabled", None)  # deprecated, replaced by desktopHome
        meta["entries"] = [e for e in entries
                           if not (isinstance(e, dict) and e.get("id") == PROFILE_ID)]
        meta["entries"].append({"id": PROFILE_ID, "name": PROFILE_NAME})
        meta["appliedId"] = PROFILE_ID
        desktop["deploymentMode"] = "3p"

        write_json(self.profile, profile)
        write_json(self.meta, meta)
        write_json(self.desktop, desktop)

    def use_claude(self):
        desktop = read_json(self.desktop)
        desktop["deploymentMode"] = "1p"
        write_json(self.desktop, desktop)


def powershell(script):
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    if result.returncode != 0:
        raise ToggleError(result.stderr.strip() or "A PowerShell command failed.")
    return result.stdout.strip()


# Desktop app processes only; the Claude Code engine lives in a different folder.
FIND_CLAUDE = ("@(Get-Process -Name claude -ErrorAction SilentlyContinue | "
               "Where-Object { $_.Path -like '*\\WindowsApps\\Claude_*\\app\\Claude.exe' })")


class System:
    """Everything that touches processes, the registry or the network."""

    def __init__(self, llm_dir=r"C:\LocalAI", port=8080):
        self.port = port
        self.llm_dir = Path(llm_dir)
        self.script = self.llm_dir / "start-llm.cmd"
        self.key_file = self.llm_dir / "api-key.txt"
        self.server_exe = self.llm_dir / "llama.cpp" / "llama-server.exe"

    # --- checks ---
    def preflight_claude(self):
        try:
            import winreg
        except ImportError as e:
            raise ToggleError("This app only runs on Windows.") from e
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Policies\Claude") as key:
                    if winreg.QueryInfoKey(key)[1]:
                        raise ToggleError("A Windows policy manages Claude on this PC, "
                                          "so local settings would be ignored.")
            except FileNotFoundError:
                pass
        package = powershell("(Get-AppxPackage -Name Claude | Select-Object "
                             "Version,PackageFamilyName,InstallLocation | ConvertTo-Json)")
        if not package:
            raise ToggleError("The Claude Desktop app was not found.")

        info = json.loads(package)
        version = info["Version"]
        root = Path(info["InstallLocation"]) / "app"
        self.desktop_exe = root / "Claude.exe"
        family = CLAUDE_APP_ID.split("\\")[1].split("!")[0]
        if info["PackageFamilyName"] != family or not self.desktop_exe.is_file():
            raise ToggleError(f"Unsupported Claude package {version}.")
        markers = (b"deploymentMode", b"appliedId", b"configLibrary",
                   b"inferenceGatewayApiKey", b"inferenceGatewayBaseUrl", b"__sealed__:v1:")
        with (root / "resources" / "app.asar").open("rb") as f:
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as app:
                for marker in markers:
                    if app.find(marker) < 0:
                        raise ToggleError(f"Claude {version} failed compatibility check for {marker.decode()}.")
        return version

    def credential(self, config):
        profile = read_json(config.profile)
        sealed = profile.get("inferenceGatewayApiKey")
        if not sealed:
            for path in config.meta.parent.glob("*.json"):
                candidate = read_json(path)
                if candidate.get("inferenceGatewayBaseUrl") == BASE_URL:
                    profile = candidate
                    sealed = profile.get("inferenceGatewayApiKey")
                    if sealed:
                        break
        if (not isinstance(sealed, str) or not sealed.startswith("__sealed__:v1:")
                or profile.get("inferenceGatewayBaseUrl") != BASE_URL):
            raise ToggleError("Set up the local gateway key in Claude Desktop first. "
                              "See README for the required profile.")
        return sealed

    def api_key(self):
        try:
            key = self.key_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError) as e:
            raise ToggleError(f"Could not read the API key file {self.key_file}.") from e
        if not key or not key.isprintable():
            raise ToggleError(f"{self.key_file} is empty or invalid.")
        return key

    # --- Claude Desktop ---
    def stop_claude(self):
        # "exit 0": a process that already ended is fine; the loop below checks the result.
        powershell(FIND_CLAUDE + " | Stop-Process -Force -ErrorAction SilentlyContinue; exit 0")
        for _ in range(20):
            if powershell(FIND_CLAUDE + ".Count") == "0":
                return
            time.sleep(1)
        raise ToggleError("Claude did not close. Quit it from the system tray, then try again.")

    def start_claude(self):
        subprocess.Popen(["explorer.exe", CLAUDE_APP_ID])
        stable = 0
        for _ in range(40):
            if self.desktop_running():
                stable += 1
                if stable >= 4:
                    return
            else:
                stable = 0
            time.sleep(0.5)
        raise ToggleError("Claude Desktop did not stay running.")

    def desktop_running(self):
        psutil.process_iter.cache_clear()
        return any(p.info["exe"] and Path(p.info["exe"]) == self.desktop_exe
                   for p in psutil.process_iter(["exe"]))

    # --- local server ---
    def managed(self):
        psutil.process_iter.cache_clear()
        found = []
        for proc in psutil.process_iter(["exe"]):
            if not proc.info["exe"] or Path(proc.info["exe"]) != self.server_exe:
                continue
            try:
                args = proc.cmdline()
                if "--list-devices" in args:
                    continue
                if (args[args.index("--port")+1] if "--port" in args else "8080") != str(self.port):
                    continue
                path = Path(args[args.index("-m")+1])
                preset = next((key for key in MODELS if models.model_path(self.llm_dir, key) == path), None)
                if (not preset
                        or args[args.index("--host")+1] != "127.0.0.1"
                        or Path(args[args.index("--api-key-file")+1]) != self.key_file):
                    raise ValueError
                ctx = int(args[args.index("-c")+1])
                fast = "--reasoning" in args and args[args.index("--reasoning")+1] == "off"
                devices = args[args.index("--device")+1] if "--device" in args else "legacy"
                split = args[args.index("--tensor-split")+1] if "--tensor-split" in args else ""
                if ctx not in models.CONTEXTS or (devices == "legacy" and preset != "legacy"):
                    raise ValueError
                found.append((proc, Settings(ctx, fast, preset, devices, split)))
            except psutil.NoSuchProcess:
                continue
            except (IndexError, ValueError):
                raise ToggleError("Unrecognized local server arguments. Close it manually first.")
        if len(found) > 1:
            raise ToggleError("Multiple local servers detected.")
        return found[0] if found else (None, None)

    def server_settings(self):
        return self.managed()[1]

    @contextlib.contextmanager
    def request(self, path, proc, key=None, payload=None):
        # Verify the peer of this exact connection before sending credentials.
        # HTTPConnection uses neither proxy settings nor automatic redirects.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.connect()
            client = conn.sock.getsockname()
            if not any(c.pid == proc.pid and c.laddr == ("127.0.0.1", self.port)
                       and c.raddr == client for c in psutil.net_connections("tcp")) or not proc.is_running():
                raise ToggleError(f"Port {self.port} does not belong to the expected local server.")
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            if payload is None:
                conn.request("GET", path, headers=headers)
            else:
                conn.sock.settimeout(90)
                headers["Content-Type"] = "application/json"
                conn.request("POST", path, json.dumps(payload).encode(), headers)
            response = conn.getresponse()
            if response.status == 503:
                raise ConnectionError("Loading")
            if response.status != 200:
                raise ToggleError(f"Local server returned HTTP {response.status} at {path}.")
            yield response
        finally:
            conn.close()

    def _get(self, path, proc, key=None):
        with self.request(path, proc, key) as response:
            return json.load(response)

    def server_status(self):
        proc, settings = self.managed()
        if not proc:
            return "stopped", None
        try:
            if self._get("/health", proc).get("status") != "ok":
                return "loading", None
            props = self._get("/props", proc, self.api_key())
            context = props.get("default_generation_settings", {}).get("n_ctx")
            if context != settings[0]:
                raise ToggleError("The server reported an unexpected context size.")
            return "ready", context
        except (OSError, http.client.HTTPException):
            return "loading", None

    def stop_server(self):
        proc, _ = self.managed()
        if proc:
            try:
                proc.terminate()
                proc.wait(20)
            except psutil.NoSuchProcess:
                pass

    def command(self, settings):
        if settings.devices == "legacy":
            # Rollback of a server started by the original batch file.
            return ["cmd.exe", "/c", str(self.script), str(settings.context)] + (
                ["fast"] if settings.fast else [])
        command = [str(self.server_exe), "-m", str(models.model_path(self.llm_dir, settings.preset)),
                   "-c", str(settings.context), "--device", settings.devices,
                   "-ngl", "99", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
                   "-np", "1", "--fit", "off", "--jinja", "--alias", MODEL_ALIAS,
                   "--host", "127.0.0.1", "--port", str(self.port), "--api-key-file", str(self.key_file)]
        if settings.split:
            command.extend(["--split-mode", "layer", "--tensor-split", settings.split])
        if settings.fast:
            command.extend(["--reasoning", "off"])
        return command

    def ensure_server(self, request, report, timeout=240):
        if not self.server_exe.is_file():
            raise ToggleError(f"Missing {self.server_exe}.")
        if not models.installed(self.llm_dir, request.preset):
            raise ToggleError("Model missing or wrong size. Download the selected preset first.")
        self.api_key()
        running = self.server_settings()
        if running and request.devices == "auto" and not request.context and (
                running.preset == request.preset and running.fast == request.fast
                and running.devices != "legacy" and running.context == MODELS[request.preset]["context"]):
            request = running
        process = None
        if running != request:
            if running and request.devices != "legacy" and not models.devices(self.server_exe):
                raise ToggleError("No CUDA device detected. Existing server left running.")
            if running:
                report("Restarting the local server...")
                self.stop_server()
            if any(c.laddr.port == self.port and c.status == psutil.CONN_LISTEN
                   for c in psutil.net_connections("tcp")):
                raise ToggleError(f"Another program is already using port {self.port}.")
            if request.devices != "legacy" and not request.split:
                # Measure again after releasing the previous model's allocations.
                size = models.model_path(self.llm_dir, request.preset).stat().st_size
                request = models.plan(request, models.devices(self.server_exe), size)
            report(f"Loading {request.preset} on {request.devices} at {request.context//1024}K...")
            process = subprocess.Popen(self.command(request), cwd=self.llm_dir, creationflags=NEW_CONSOLE)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server_status() == ("ready", request.context) and self.server_settings() == request:
                return request
            if process is not None and process.poll() is not None:
                break
            time.sleep(2)
        raise ToggleError("The local server did not become ready. Check its console window.")


class DryRunSystem(System):
    """Used by --sandbox: reports what would happen and touches no processes."""

    def preflight_claude(self):
        pass

    def credential(self, config):
        return "__sealed__:v1:sandbox-key"

    def desktop_running(self):
        return False

    def server_settings(self):
        return None

    def stop_claude(self):
        pass

    def start_claude(self):
        pass

    def server_status(self):
        return "stopped", None

    def stop_server(self):
        pass

    def ensure_server(self, request, report, timeout=240):
        report("Sandbox: the server would be started here.")
        return request


@contextlib.contextmanager
def switch_lock(config):
    import msvcrt
    config.dir.mkdir(parents=True, exist_ok=True)
    with (config.dir / ".toggle-lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ToggleError("Another switch is already running.") from exc
        yield


def switch(config, system, target, settings, stop_server, report):
    with switch_lock(config):
        version = system.preflight_claude()
        if version:
            report(f"Claude {version} passed compatibility checks.")
        local = target == "local"
        config.validate(local)
        credential = system.credential(config) if local else None
        manage = local or stop_server
        previous = system.server_settings() if manage else None
        was_open = system.desktop_running()
        closed = launched = False
        snapshot = {}
        try:
            if local:
                settings = system.ensure_server(settings, report)
            report("Closing Claude Desktop...")
            closed = True
            system.stop_claude()
            config.validate(local)
            paths = [config.desktop, config.profile, config.meta]
            snapshot = {p: p.read_bytes() if p.exists() else None for p in paths}
            report("Saving settings...")
            if local:
                if system.credential(config) != credential:
                    raise ToggleError("The gateway credential changed during the switch.")
                config.use_local(credential, MODELS[settings.preset]["label"] + " (local)")
            else:
                config.use_claude()
            report("Verifying Claude Desktop startup...")
            launched = True
            system.start_claude()
            expected = "3p" if local else "1p"
            if config.mode() != target or read_json(config.desktop).get("deploymentMode") != expected:
                raise ToggleError("Claude did not retain the requested mode.")
            if local:
                settings = system.ensure_server(settings, report)
            elif stop_server:
                system.stop_server()
        except (Exception, KeyboardInterrupt) as failure:
            report("Switch failed. Restoring previous settings...")
            errors = []

            def attempt(action):
                try:
                    action()
                    return True
                except Exception as exc:
                    errors.append(str(exc))
                    return False

            safe = not launched or attempt(system.stop_claude)
            if safe:
                for path, data in snapshot.items():
                    def restore():
                        if data is None:
                            path.unlink(missing_ok=True)
                        elif not path.exists() or path.read_bytes() != data:
                            replace_bytes(path, data)
                    attempt(restore)

            def restore_server():
                if system.server_settings() != previous:
                    if previous:
                        system.ensure_server(previous, report)
                    else:
                        system.stop_server()

            if manage:
                attempt(restore_server)
            if safe and closed and was_open:
                attempt(lambda: system.desktop_running() or system.start_claude())
            if errors:
                raise ToggleError(f"{failure}. Rollback incomplete: " + " / ".join(errors)) from failure
            raise
        if local:
            report(f"Selected {MODELS[settings.preset]['label']}  ·  {settings.devices}  ·  "
                   + (f"{settings.context//1024}K context" if settings.context else "Auto context"))
        else:
            report("Done. Claude Desktop is set to claude.ai.")


def switch_to_local(config, system, context, fast, report, preset="legacy", gpu="auto"):
    import re
    if gpu not in ("auto", "all", *dict(models.targets([]))) and not re.fullmatch(r"CUDA[0-9]+", gpu):
        raise ToggleError("Choose auto, all or a CUDA device such as CUDA0.")
    if preset not in MODELS or context not in (0, *models.CONTEXTS):
        raise ToggleError("Unknown preset or context.")
    switch(config, system, "local", Settings(context, fast, preset, gpu), False, report)


def switch_to_claude(config, system, stop_server, report):
    switch(config, system, "claude", None, stop_server, report)
