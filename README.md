# Claude Toggle

Switch Claude Desktop on Windows between claude.ai and a local Qwen model served by llama.cpp. This is an unofficial tool for a specific local setup.

**Switching force-closes Claude Desktop.** Finish running tasks first. Launch from File Explorer so quitting Claude does not take the launcher down with it. Each mode has separate chats and Code sessions.

![Claude Toggle window in sandbox mode](assets/window.png)

## Recommended models

These are recommendations for an RTX 3090 and Tesla P40 with 24 GiB each. The context targets are estimates. Hardware performance, tool use and Claude Desktop compatibility have not been benchmarked for these presets.

| Preset | Model | GGUF | Download | Auto context target |
| --- | --- | --- | ---: | ---: |
| Fast | Qwen3.5 9B | Q8_0 | 9.5 GB | 128K |
| Coding | Qwen3-Coder 30B-A3B Instruct | Q4_K_M | 18.6 GB | 32K |
| Reasoning | Qwen3.6 27B | Q4_K_M | 16.8 GB | 64K |
| Balanced | Qwen3.6 35B-A3B | UD-Q4_K_M | 22.1 GB | 32K |
| High quality | Qwen3.6 35B-A3B | UD-Q6_K | 29.3 GB | 128K |
| Maximum fidelity | Qwen3.6 35B-A3B | Q8_0 | 36.9 GB | 64K |
| Cloud | Claude via **Claude Cloud** | — | None | Provider managed |

Choose a local preset under **Recommended models** and click **Download**. Confirm the file, source and space required. The app downloads only the selected GGUF to `C:\LocalAI\models`. Use **Pause** and **Download** to resume. The app checks the SHA-256 from [the pinned Unsloth Hugging Face catalog](models.json) before renaming the partial download. Existing files are never overwritten. For files you supplied yourself, the app only checks the expected size. The separate **Existing Q3** option keeps the original Qwen3.6 35B UD-Q3_K_XL file available without downloading a replacement.

Select **Use Local LLM** to apply the model. The window remembers the last preset from Claude's saved profile. **Claude Cloud** returns to claude.ai without a local download.

### GPU and context

The app polls `llama-server.exe --list-devices` about every five seconds and shows free and total VRAM per CUDA GPU. Check that your llama.cpp build supports both cards, particularly Pascal on the P40. A missing GPU cannot be selected. The cloud button still works without CUDA.

- **Auto** prefers the RTX 3090 at a given context. It favors a single GPU if it can reach at least half the target, then considers splitting layers across cards in proportion to available memory. Select **All GPUs** to force splitting, or pick a specific device.
- **Auto context** steps down to 8K as needed. A manual choice from 8K through 256K is a fixed request. The estimate includes model bytes, a per-model Q8 cache allowance and 1.5 GiB per GPU for runtime buffers. Actual use varies. If loading fails, try a smaller context.
- The preview uses current free VRAM. The launch calculation runs again after unloading the previous server. The app checks the context reported by the new server. Shorter contexts may cause long Claude conversations to fail.

## Setup

Install Python 3.11 or later with Tk and the Windows Python launcher. From this directory run

    py -3 -m pip install -r requirements.txt

The tool expects the Windows Store version of Claude Desktop and these existing files under `C:\LocalAI`. The local server, model and key are not included.

- `llama.cpp\llama-server.exe` with CUDA, Jinja, Q8 KV cache, layer splitting and Anthropic Messages support.
- `api-key.txt` containing a single ASCII key. Restrict read access to your Windows account and trusted administrators.

The app starts llama-server directly. Keep its console open. The original `start-llm.cmd` is only used to restore a previous legacy Q3 server during rollback.

Claude Desktop must already have a saved gateway profile with a sealed bearer key for `http://127.0.0.1:8080`. Existing Local Qwen users can reuse their profile. For a new installation, configure the gateway and matching key in Claude Desktop first. If the key changes, update both the local key file and the Local Qwen profile in Claude. The toggle cannot compare the sealed key with the server key.

## Use

| Launcher | Action |
| --- | --- |
| Claude Toggle.bat | Open the window. Choose **Hide to tray** to keep it available. |
| Use Local LLM.bat | Defaults to existing Q3. Example flags include `--preset balanced --gpu auto --context 32768 --fast`. |
| Use Claude.bat | Return to claude.ai and release GPU memory unless passed `--keep-server`. |

CLI preset names are `fast`, `coding`, `reasoning`, `balanced`, `quality`, `maximum` and `legacy`. Omit `--context` for automatic sizing. The separate `--fast` flag disables thinking.

Right-click the tray icon to show the window, switch using the window's current options, or exit. Both switches require confirmation. Closing the window exits the toggle.

## Local speed benchmark

Start a local model and wait for **Running**. Choose **Test running model** while Claude is idle. The test uses the active server even if you have selected another preset in the dropdown. It leaves Claude Desktop open. Requests share the server with Claude and can temporarily delay other work.

One 16-token warm-up precedes three 128-token generations through llama.cpp's native `/completion` endpoint. Each request uses the same synthetic prompt, greedy decoding and disabled prompt caching. The results show median prompt and generation throughput, elapsed time to first nonempty streamed text, and total request time. These are inference speed measurements. They do not measure chat quality or tool accuracy.

**CSV** opens `%LOCALAPPDATA%\ClaudeToggle\benchmarks.csv`. Each completed benchmark adds one row with model, device IDs, split, context, thinking setting and measurements. No prompt, output text or credentials are saved. **Stop benchmark** takes effect on the next stream event. Sandbox mode disables benchmarking.

### Compare installed models across GPUs

Select **Test all GPUs** and confirm the detected presets. The batch tests each installed catalog file, including Existing Q3, on the RTX 3090, the Tesla P40, and both together. No downloads are started. Each combination uses the same 8K context, Q8 KV cache, one warm-up and three measured runs. Combined mode splits layers by available memory. Missing hardware, estimated VRAM shortfalls and failed runs appear without a rank. Select a row to see details.

Wait for active requests to finish first. The batch temporarily stops the managed local server, tests each combination on a separate loopback port, then attempts to restore the original server settings even on cancellation. Claude Desktop stays open. **Stop benchmark** can take until the next stream event or timeout. Results already completed are kept.

**Rankings** shows the latest batch, ordered by median generation tokens per second with lower first-text latency breaking ties. These are speed comparisons across different tokenizers, not model quality scores. The table is saved to `%LOCALAPPDATA%\ClaudeToggle\rankings.json` after each combination. Successful measurements also append to the CSV.

### Select the fastest available setup

Open **Rankings** and click **Use fastest**. The app selects the highest median generation speed among completed results with an installed model and detected GPUs. Lower first-text latency breaks ties. It selects the tested 8K context and restores the default thinking setting. Check the VRAM estimate, then click **Use Local LLM** to switch. The layer split is recalculated using free VRAM at launch. This ranks speed only.

## Checks and recovery

- Before each switch the tool checks the package identity, executable, expected settings names in the installed app and configuration structure. These checks passed on 20.3155.2.0. Updates can still change behavior.
- The local check validates the executable, model arguments and TCP peer before sending a key. It checks health, the authenticated properties request and context size. The toggle reuses Claude's sealed credential in the profile. Legacy backups from older releases may contain plaintext keys.
- After launch the tool checks that the Desktop process stays running and the saved mode matches. It does not send a test prompt or verify sign-in.
- A failed switch attempts to restore the previous settings, managed server options and Desktop running state. It cannot recover interrupted work or roll back a power loss. A second launcher cannot switch concurrently.
- For manual recovery, quit Claude from its tray menu, set `deploymentMode` to `"1p"` in `%LOCALAPPDATA%\Claude-3p\claude_desktop_config.json` and reopen Claude. Changed files have adjacent `.toggle-bak` copies when a previous version existed.

Claude's internal settings and the `claude-local` alias for Qwen are unsupported. The alias avoids the app's model name check. Local mode can still involve network activity.

## Development

Run these commands on Windows. Use a fresh sandbox directory because sandbox switches write test settings there.

    py -3 -m unittest discover
    pyw -3 claude_toggle.pyw --sandbox some-empty-folder
