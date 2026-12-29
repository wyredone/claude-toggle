# Claude Toggle

Switch Claude Desktop on Windows between claude.ai and a local Qwen model served by llama.cpp. This is an unofficial tool for a specific local setup.

**Switching force-closes Claude Desktop.** Finish running tasks first. Launch from File Explorer so quitting Claude does not take the launcher down with it. Each mode has separate chats and Code sessions.

![Claude Toggle window in sandbox mode](assets/window.png)

## Setup

Install Python 3 with Tk and the Windows Python launcher. From this directory run

    py -3 -m pip install -r requirements.txt

The tool expects the Windows Store version of Claude Desktop and these existing files under `C:\LocalAI`. The local server, model and key are not included.

- `llama.cpp\llama-server.exe` and `models\Qwen3.6-35B-A3B-UD-Q3_K_XL.gguf`
- `api-key.txt` containing a single ASCII key. Restrict read access to your Windows account and trusted administrators.
- `start-llm.cmd` accepting a context size (262144 or 131072) followed by optional `fast`. The script must launch the executable with absolute paths for `-m` and `--api-key-file`, `--host 127.0.0.1 --port 8080`, `-c` followed by the requested context, and `--reasoning off` for fast mode. Leave the console running.

Claude Desktop must already have a saved gateway profile with a sealed bearer key for `http://127.0.0.1:8080`. Existing Local Qwen users can reuse their profile. For a new installation, configure the gateway and matching key in Claude Desktop first. If the key changes, update both the local key file and the Local Qwen profile in Claude. The toggle cannot compare the sealed key with the server key.

## Use

| Launcher | Action |
| --- | --- |
| Claude Toggle.bat | Open the window. Choose **Hide to tray** to keep it available. |
| Use Local LLM.bat | Start or reuse Qwen. Accepts `--fast` and `--context 131072`. |
| Use Claude.bat | Return to claude.ai and release GPU memory unless passed `--keep-server`. |

Right-click the tray icon to show the window, switch using the window's current options, or exit. Both switches require confirmation. Closing the window exits the toggle.

## Checks and recovery

- Before each switch the tool checks the package identity, executable, expected settings names in the installed app and configuration structure. These checks passed on 20.3155.2.0. Updates can still change behavior.
- The local check validates the executable, model arguments and TCP peer before sending a key. It checks health, the authenticated properties request and context size. The toggle reuses Claude's sealed credential in the profile. Legacy backups from older releases may contain plaintext keys.
- After launch the tool checks that the Desktop process stays running and the saved mode matches. It does not send a test prompt or verify sign-in.
- A failed switch attempts to restore the previous settings, managed server options and Desktop running state. It cannot recover interrupted work or roll back a power loss. A second launcher cannot switch concurrently.
- For manual recovery, quit Claude from its tray menu, set `deploymentMode` to `"1p"` in `%LOCALAPPDATA%\Claude-3p\claude_desktop_config.json` and reopen Claude. Changed files have adjacent `.toggle-bak` copies when a previous version existed.

Claude's internal settings and the `claude-local` alias for Qwen are unsupported. The alias avoids the app's model name check. Local mode can still involve network activity. Long sessions may exceed the 131K setting.

## Development

Run these commands on Windows. Use a fresh sandbox directory because sandbox switches write test settings there.

    py -3 test_core.py
    pyw -3 claude_toggle.pyw --sandbox some-empty-folder
