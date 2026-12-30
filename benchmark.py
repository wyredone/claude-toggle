"""Fixed-workload speed test for the current local llama.cpp process."""
import csv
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
