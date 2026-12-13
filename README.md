# DAIS: Do As I Say

Lightweight, cross-platform (Windows & Linux) local AI assistant that turns voice (`"Hey Sack"`), desktop chat, terminal text, or LAN web commands into OS, browser, and web-search actions with local TTS talk-back.

## Features
- **Hands-Free Voice + Text:** Always-on `"Hey Sack"` wake-word detection (`Silero VAD` + `faster-whisper`) alongside typed commands.
- **Cross-Platform Desktop & Browser Control:** Opens desktop apps, sets system volume, controls media playback, and automates Microsoft Edge tabs via CDP.
- **Web Access & Multi-Step Reasoning:** Searches the web (`web_search`), reads webpages (`fetch_webpage`), and loops tool results back to your local LLM.
- **Local TTS Talk-Back:** Speaks replies aloud via `pyttsx3` (SAPI5 on Windows, `espeak-ng` on Linux).
- **LLM Health Check:** Verifies the configured LLM endpoint (`/models`) before executing tasks.
- **Desktop GUI & System Tray:** Live status tray icon, optional minimize-to-tray on close, configurable start-on-boot, and an expanded chat interface when maximized.
- **LAN Web Remote:** Built-in web server (`http://<lan-ip>:8765`) for controlling DAIS from any phone or device on your local network.

---

## Installation

### Quick Install (Recommended)

**Linux (Ubuntu/Debian):**
```bash
./install.sh          # or ./install.sh --dev to include pytest
```

**Windows (PowerShell):**
```powershell
.\install.ps1         # or .\install.ps1 -Dev to include pytest
```

### Manual Install
1. **Linux system dependencies** (Ubuntu/Debian):
   ```bash
   sudo apt update
   sudo apt install -y python3-venv libportaudio2 pulseaudio-utils playerctl espeak-ng libxcb-cursor0
   ```
2. **Create virtual environment & install package:**
   ```bash
   python3 -m venv venv
   source venv/bin/activate        # Windows: .\venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   ```

---

## Usage

### Launch Desktop GUI (Default)
```bash
python3 agent.py
# or, with venv activated:
dais
dais-gui
```
- **Tray Icon:** Shows live status (`Standby` green, `Listening` blue, `Executing` amber, `Stopped` gray). Click to hide/restore or right-click for quick actions.
- **Chat Interface:** Maximize the window (or click **Open Chat (Maximize)**) to view the conversation log and send typed commands.
- **Settings:** Toggle **Minimize to tray on close** and **Start on system boot** directly in the window or tray menu.
- **Quit:** Type `q` (or `quit`/`exit`) in the chat box or terminal, press `Ctrl+C`, or choose **Quit DAIS** from the tray menu.

### Launch Headless CLI Mode
```bash
python3 agent.py --cli
# or, with venv activated:
dais-cli
```
- Say `"Hey Sack, set volume to 40"` or `"Hey Sack"` (wait for chime) then speak your command.
- Or type any command directly in the terminal and press Enter. Type `q` + Enter to quit.

### LAN Web Access
When `web_server.enabled` is `true` (default), DAIS prints its LAN URL on startup (e.g., `http://192.168.1.50:8765`). Open that URL from any device on the same network to view status, monitor activity, and send commands.

If `web_server.auth_token` is set, open `http://<lan-ip>:8765/?token=<your-token>` (or pass `Authorization: Bearer <your-token>` to `/api/*`).

---

## Configuration

A default `config.json` is created automatically on first run:
- **Linux:** `~/.config/dais/config.json`
- **Windows:** `%APPDATA%\dais\config.json`

See [config.example.json](config.example.json) for all available options (`llm`, `tts`, `whisper`, `browser`, `voice`, `web`, `web_server`).

Common environment variable overrides:
- `DAIS_CONFIG` — custom path to `config.json`
- `DAIS_LLM_BASE_URL` — OpenAI-compatible endpoint (default: `http://localhost:11434/v1`)
- `DAIS_LLM_MODEL` — model name (default: `qwen3.5:4b`)
- `DAIS_LLM_API_KEY` — API key (default: `ollama`)
- `DAIS_TTS_ENABLED` — `true` / `false`
- `DAIS_WEB_ENABLED`, `DAIS_WEB_HOST`, `DAIS_WEB_PORT`, `DAIS_WEB_TOKEN` — LAN web server overrides
- `DAIS_EDGE_DEBUG_PORT`, `DAIS_EDGE_EXECUTABLE`, `DAIS_EDGE_USER_DATA_DIR` — browser overrides

---

## Running Tests
```bash
./venv/bin/python -m unittest discover -s tests -v
```
