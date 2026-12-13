# DAIS — TODO & Wishlist

Tracked from [Local Voice-Controlled LLM Setup.pdf](Local%20Voice-Controlled%20LLM%20Setup.pdf) and current codebase state.

---

## Completed Foundation
- [x] Cross-platform OS & Edge support (`Windows` + `Ubuntu/Linux`) in `agent.py` and `pyproject.toml`
- [x] Training-free `"Hey Sack"` wake-word detection using `Silero VAD` + `faster-whisper` (removes 5s recording cap)
- [x] Dual voice + text input loop (`queue.Queue`, `agent_busy` mic gating, Playwright-safe main thread)
- [x] Silero VAD type-hinting fix (`Any` + `get_speech_prob()`)

---

## Near-Term TODOs

### 1. Multi-Step Tool Loop & Cross-Tab Browser Workflows
- [x] **Agentic `while` loop in `process_instruction()`**: Feed tool return values back to `client.chat.completions.create()` as `{"role": "tool", "tool_call_id": call.id, "content": result}` until `msg.tool_calls` is empty, enabling "read X from Tab A, then do Y in Tab B".
- [ ] **Lightweight Playwright cross-tab tools**:
  - [ ] `read_tab(domain_keyword: str) -> str` to extract visible text/elements from an open tab.
  - [ ] `interact_with_tab(domain_keyword: str, url_or_action: str, text_to_type: str) -> str` to switch tabs and fill/click based on extracted data.

### 2. Desktop App & Browser Ergonomics
- [ ] **Friendly app aliases in `open_desktop_app()`**: Map common names (`calculator`, `terminal`, `file explorer`, `files`, `text editor`) to OS-specific binaries (`calc`, `wt`, `explorer` on Windows; `gnome-calculator`, `gnome-terminal`, `nautilus`, `gnome-text-editor` on Linux).
- [ ] **External hyperlink routing setup (docs/script)**:
  - [ ] Windows: Override `HKCU:\Software\Classes\MSEdgeHTM\shell\open\command` with `--remote-debugging-port=9222 --user-data-dir=... --single-argument %1`.
  - [ ] Linux: Override `~/.local/share/applications/microsoft-edge.desktop` with `--remote-debugging-port=9222 --user-data-dir=$HOME/.config/microsoft-edge-agent` and run `update-desktop-database`.
- [x] **Configuration**: Move hardcoded values (`base_url`, `model`, `DEBUG_PORT`, `USER_DATA_DIR`) to environment variables or a config file.
- [x] **Offline Whisper cache**: Switch `WhisperModel("small.en", ...)` to `local_files_only=True` once cached (or make configurable).

---

## Wishlist / Future Capabilities

### 3. Dedicated Low-CPU Wake Word (`openWakeWord`)
- [ ] Train a custom `hey_sack.onnx` model via the `openWakeWord` Colab notebook or `livekit-wakeword` (`livekit-wakeword train --phrase "hey sack" --output ./hey_sack.onnx`).
- [ ] Swap the Silero VAD + Whisper standby gate for `openWakeWord` (keeping Silero VAD for dynamic command end-pointing) to reduce idle CPU usage when room chatter occurs.

### 4. Arbitrary-Site Browser Autonomy (`browser-use`)
- [ ] Register `run_complex_browser_task(task: str)` using `browser-use` + `ChatOpenAI` attached to the same Edge CDP port (`http://localhost:9222`) as a fallback for unfamiliar multi-tab workflows without hardcoded selectors.

### 5. Android App Automation & Extraction
- [ ] **ADB + `uiautomator2` prototype**: Add an Android tool (e.g., `search_bigbasket_android` / `check_android_app`) over Wireless ADB that dumps UI XML (`d.xpath("//*[@text!='']")`) and parses structured items/prices/stock with `qwen3.5:4b`.
- [ ] **Playwright mobile-web fallback**: Support mobile viewport/user-agent in Edge CDP when web catalogs match the Android app.
- [ ] **General-purpose Android agents**: Evaluate `DroidRun` (`droidrun` with LAN Ollama) or multimodal screenshot-based VLM loops (`d.screenshot()` → `qwen3.5:4b`) for apps without accessible UI XML.
