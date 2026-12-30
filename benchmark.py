"""Fixed-workload speed test for the current local llama.cpp process."""
import contextlib
import csv
import http.client
import re
import socket
import subprocess
import models
import json
import math
import time
from datetime import datetime, timezone
from statistics import median

import core

PROMPT = ("A sensor records temperature, pressure, humidity and wind speed every minute. "
          "Each station stores hourly summaries for comparison with historical readings. " * 12
          + "\nDescribe ten ways to improve this monitoring system.\n1.")
RUNS = 3


def sample(system, proc, key, count, cancel):
    payload = dict(prompt=PROMPT, stream=True, n_predict=count, temperature=0,
                   seed=42, cache_prompt=False, ignore_eos=True)
    start = time.perf_counter()
    first = None
    with system.request("/completion", proc, key, payload) as response:
        for line in response:
            if cancel.is_set():
                return None
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            event = json.loads(data)
            if first is None and event.get("content"):
                first = (time.perf_counter() - start) * 1000
            if event.get("stop"):
                timing = event.get("timings") or {}
                rates = [timing.get(k) for k in ("prompt_per_second", "predicted_per_second")]
                if (first is None or timing.get("predicted_n") != count or
                        not all(isinstance(v, (float, int)) and math.isfinite(v) and v > 0
                                for v in rates)):
                    raise core.ToggleError("Incomplete benchmark or missing llama.cpp timings.")
                return dict(prompt_tps=rates[0], generation_tps=rates[1], first_text_ms=first,
                            elapsed_s=time.perf_counter() - start)
    raise core.ToggleError("The benchmark stream ended before the final timings.")


def run(config, system, destination, report, cancel):
    with core.switch_lock(config):
        return measure(system, destination, report, cancel)


def measure(system, destination, report, cancel):
    proc, settings = system.managed()
    if not proc or system.server_status()[0] != "ready":
        raise core.ToggleError("Start a local model with Use Local LLM and wait for Running.")
    key = system.api_key()
    label = core.MODELS[settings.preset]["label"]
    samples = []
    for index in range(RUNS + 1):
        if cancel.is_set():
            return None
        report(f"{label}  ·  " + (f"Benchmark {index}/{RUNS}" if index else "Warming up..."))
        result = sample(system, proc, key, 128 if index else 16, cancel)
        if result is None or cancel.is_set():
            return None
        if index:
            samples.append(result)
    row = dict(utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               model=label, devices=settings.devices, context=settings.context,
               split=settings.split, thinking_off=settings.fast, runs=RUNS, output_tokens=128)
    row.update({field: round(median(s[field] for s in samples), 2) for field in samples[0]})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("a", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=row.keys())
        if out.tell() == 0:
            writer.writeheader()
        writer.writerow(row)
    return row


def ranked(rows):
    return sorted(rows, key=lambda r: (-r.get("generation_tps", 0), r.get("first_text_ms", 0)))


targets = models.targets


def fastest(rows, root, cards):
    """Pick only completed, comparable measurements with hardware still present."""
    groups = dict(targets(cards))
    catalog = {m["label"]: key for key, m in models.MODELS.items()}
    eligible = []
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "Complete":
            continue
        if row.get("context") != 8192 or row.get("thinking_off") is not False:
            continue
        metrics = (row.get("generation_tps"), row.get("first_text_ms"))
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in metrics):
            continue
        key = catalog.get(str(row.get("model")))
        if key and groups.get(str(row.get("gpu"))) and models.installed(root, key):
            eligible.append(row)
    if not eligible:
        raise core.ToggleError("No matching result. Check installed models and CUDA devices, then run Test all GPUs.")
    winner = ranked(eligible)[0]
    return catalog[winner["model"]], winner


@contextlib.contextmanager
def isolated_server(system, settings, cancel):
    # Keep timed runs off Claude's gateway. Only terminate our own child.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    runner = core.System(system.llm_dir, port=port)
    child = subprocess.Popen(runner.command(settings), cwd=runner.llm_dir,
                             creationflags=core.NO_WINDOW, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 240
        while not cancel.is_set():
            if child.poll() is not None:
                raise core.ToggleError(f"Server exited during load (code {child.returncode}).")
            if time.monotonic() > deadline:
                raise core.ToggleError("Server load timed out.")
            proc, actual = runner.managed()
            if proc and (proc.pid != child.pid or actual != settings):
                raise core.ToggleError("Unexpected benchmark server.")
            if proc and runner.server_status() == ("ready", settings.context):
                yield runner
                return
            cancel.wait(1)
        yield None
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=20)


def batch(config, system, destination, report, cancel, publish):
    with core.switch_lock(config):
        presets = [key for key in models.MODELS if models.installed(system.llm_dir, key)]
        if not presets:
            raise core.ToggleError("No installed presets. Download a recommended model first.")
        if not any(group for _, group in targets(models.devices(system.server_exe))):
            raise core.ToggleError("llama.cpp cannot see an RTX 3090 or Tesla P40.")
        system.api_key()
        previous = system.server_settings()
        if previous and previous.devices == "legacy" and not system.script.is_file():
            raise core.ToggleError("Cannot restore the legacy server without start-llm.cmd.")
        if previous and not models.installed(system.llm_dir, previous.preset):
            raise core.ToggleError("Cannot restore the current server. Check its model file.")
        rows = []
        try:
            if cancel.is_set():
                return rows
            if previous:
                report("Unloading the current model...")
                system.stop_server()
            for preset in presets:
                path = models.model_path(system.llm_dir, preset)
                for index in range(3):
                    if cancel.is_set():
                        return ranked(rows)
                    gpu, group = targets(models.devices(system.server_exe))[index]
                    prefix = f"{len(rows)+1}/{len(presets)*3}  ·  {gpu}  ·  "
                    label = models.MODELS[preset]["label"]
                    report(prefix + label + "  ·  Checking VRAM")
                    row = dict(model=label, gpu=gpu)
                    try:
                        if not group:
                            raise ValueError("GPU unavailable")
                        device = "all" if len(group) == 2 else group[0].device
                        settings = models.plan(models.Settings(8192, False, preset, device),
                                               group, path.stat().st_size)
                    except ValueError as exc:
                        row["status"] = "Skipped: " + str(exc)
                    else:
                        report(prefix + label + "  ·  Loading")
                        try:
                            with isolated_server(system, settings, cancel) as runner:
                                if runner is None:
                                    return ranked(rows)
                                result = measure(runner, destination,
                                                 lambda msg: report(prefix + msg), cancel)
                                if result is None:
                                    return ranked(rows)
                                row.update(result, status="Complete")
                        except (core.ToggleError, OSError, ValueError, http.client.HTTPException) as exc:
                            if cancel.is_set():
                                return ranked(rows)
                            row["status"] = "Failed: " + str(exc)
                    rows.append(row)
                    current = ranked(rows)
                    core.replace_bytes(destination.with_name("rankings.json"),
                                       json.dumps(current, indent=2).encode())
                    publish(current)
            return ranked(rows)
        finally:
            if previous and system.server_settings() != previous:
                report("Restoring the previous local server...")
                try:
                    system.ensure_server(previous, report)
                except Exception as error:
                    raise core.ToggleError(f"Could not restore the previous server: {error}") from error
