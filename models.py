"""Recommended GGUF files, CUDA placement and resumable downloads."""
import hashlib
import json
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import NamedTuple

MODELS = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf8"))
CONTEXTS = (8192, 16384, 32768, 65536, 131072, 262144)
MIB = 1024 ** 2


class GPU(NamedTuple):
    device: str
    name: str
    total: int
    free: int


class Settings(NamedTuple):
    context: int = 0  # zero requests automatic sizing
    fast: bool = False
    preset: str = "legacy"
    devices: str = "auto"  # auto, all, or comma-separated CUDA identifiers
    split: str = ""


def devices(exe):
    result = subprocess.run([str(exe), "--list-devices"], capture_output=True,
                            text=True, errors="replace", timeout=15,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("llama-server could not list devices.")
    pattern = r"^\s*(CUDA\d+): (.+?) \((\d+) MiB, (\d+) MiB free\)"
    return [GPU(dev, name, int(total), int(free)) for dev, name, total, free in
            re.findall(pattern, result.stdout + "\n" + result.stderr, re.M)]


def targets(cards):
    selected = []
    for name, pattern in (("RTX 3090", r"\bRTX\s+3090\b(?!\s+Ti\b)"), ("P40", r"\bP40\b")):
        card = next((c for c in cards if re.search(pattern, c.name, re.I)), None)
        selected.append((name, [card] if card else []))
    both = selected[0][1] + selected[1][1]
    return selected + [("3090 + P40", both if len(both) == 2 else [])]


def plan(request, gpus, size):
    """Estimate a Q8 KV cache and leave headroom for compute buffers per GPU."""
    model = MODELS[request.preset]
    if not gpus:
        raise ValueError("No CUDA GPU detected by llama-server. Check the driver and CUDA build.")
    if request.context and request.context not in CONTEXTS:
        raise ValueError("Unsupported context size.")
    ordered = sorted(gpus, key=lambda g: ("3090" in g.name, g.free), reverse=True)
    if request.devices in dict(targets(gpus)):
        group = dict(targets(gpus))[request.devices]
        if not group:
            raise ValueError("The benchmark GPU configuration is no longer available.")
        groups = [group]
    elif request.devices == "auto":
        groups = [[g] for g in ordered] + ([ordered] if len(ordered) > 1 else [])
    elif request.devices == "all":
        if len(ordered) < 2:
            raise ValueError("Multiple CUDA GPUs required for this setting.")
        groups = [ordered]
    else:
        group = [g for g in ordered if g.device == request.devices]
        if not group:
            raise ValueError("Selected GPU is unavailable.")
        groups = [group]
    limit = request.context or model["context"]
    contexts = [limit] if request.context else [c for c in reversed(CONTEXTS) if c <= limit]
    # Prefer one card when it can provide at least half the preset target.
    candidates = [(ctx, group) for ctx in contexts for group in groups]
    candidates.sort(key=lambda pair: (len(pair[1]) > 1 or pair[0] < limit // 2))
    for ctx, group in candidates:
        required = size / MIB + ctx * model["kv_kib"] / 1024
        available = [g.free - 1536 for g in group]
        if min(available) > 0 and sum(available) >= required:
            return request._replace(context=ctx, devices=",".join(g.device for g in group),
                                    split=",".join(map(str, available)) if len(group) > 1 else "")
    raise ValueError("Insufficient free VRAM for this selection. Try Auto context or a smaller model.")


def model_path(root, preset):
    return Path(root) / "models" / MODELS[preset]["filename"]


def installed(root, preset):
    path = model_path(root, preset)
    model = MODELS[preset]
    if not path.is_file():
        return False
    size = path.stat().st_size
    return size > 0 and size == model.get("size", size)


def download(root, preset, report, cancel):
    import msvcrt
    model = MODELS[preset]
    if "repo" not in model:
        raise ValueError("Existing Q3 is a local-only preset.")
    path = model_path(root, preset)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".gguf.part")
    with path.with_suffix(".toggle-download").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("This download is already running.") from exc
        if path.exists():
            raise FileExistsError(f"Existing model left untouched. Check {path}.")
        size = model["size"]
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            raise ValueError(f"Oversized partial file. Check {part}.")
        if shutil.disk_usage(path.parent).free < size - offset + 256 * MIB:
            raise OSError("Insufficient disk space for this model.")
        url = "https://huggingface.co/{repo}/resolve/{revision}/{filename}".format(**model)
        if offset < size:
            report("Connecting to Hugging Face...")
            req = urllib.request.Request(url, headers={"Range": f"bytes={offset}-"} if offset else {})
            with urllib.request.urlopen(req, timeout=45) as response:
                if response.status == 206:
                    if response.headers.get("Content-Range") != f"bytes {offset}-{size-1}/{size}":
                        raise ValueError("Unexpected download range. Retry later.")
                elif response.status == 200:
                    if offset:
                        raise ValueError("Server did not resume the partial file. Retry later.")
                else:
                    raise ValueError("Unexpected download response.")
                last = 0
                with part.open("ab") as out:
                    while offset < size:
                        if cancel.is_set():
                            report("Download paused. Select Download to resume.")
                            return
                        chunk = response.read(min(4 * MIB, size - offset))
                        if not chunk:
                            raise IOError("Incomplete download. Select Download to resume.")
                        out.write(chunk)
                        offset += len(chunk)
                        if time.monotonic() - last > 0.3:
                            report(f"Downloading {model['title']}  {offset/size:.1%}  ({offset/1e9:.2f} GB)")
                            last = time.monotonic()
        report("Verifying SHA-256...")
        digest = hashlib.sha256()
        with part.open("rb") as data:
            while chunk := data.read(8 * MIB):
                if cancel.is_set():
                    report("Verification paused. Select Download to resume.")
                    return
                digest.update(chunk)
        if digest.hexdigest() != model["sha256"]:
            part.unlink()
            raise ValueError("Checksum mismatch. The invalid download was discarded.")
        part.rename(path)
        report(f"{model['title']} verified and installed.")
