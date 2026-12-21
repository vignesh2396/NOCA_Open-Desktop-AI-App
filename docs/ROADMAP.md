# Open Desktop AI — Roadmap

## Batch 1 (Current): NOCA Evaluation, Integration & Windows POC
- Upstream evaluation of NVIDIA NOCA (`v0.0.1` / `ccf20b80fa8633a611d3690a40a612aca763dc09`)
- Windows compatibility & licensing review
- Loopback TLS + SHA-256 scoped controller host (`computer_controller.exe`)
- SafetyGuard (enable/disable, emergency stop, allowlist, approvals, secret redaction)
- Restricted MCP server adapter for OpenCode
- Real Windows acceptance tests (Notepad, Paint, Observation, Interruption, Error Recovery)

## Batch 2: Desktop Shell & Cloud AI Runtime
- Evaluate and scaffold **Tauri + React** standalone Windows shell (installing Rust/cargo toolchain)
- OS keychain credential storage (Windows Credential Manager via `keyring`) for BYOK API keys
- Direct provider adapters: OpenAI, Anthropic, Google Gemini (plus enterprise Azure OpenAI, Amazon Bedrock, Google Vertex AI)
- Interactive human-in-the-loop approval overlay and global hardware emergency-stop hotkey (`Ctrl+Shift+Esc` / configurable)
- Evidence-based step verification & task audit journal (inspired by NOCA's orchestrator/assessor design)

## Batch 3: Real-Time Experience & Clean Packaging
- Real-time voice input/output pipeline with barge-in / mid-task interruption
- Streaming screen understanding with explicit user privacy toggles (never silent background capture)
- Evaluate `browser_controller` (CDP) integration with explicit Chromium provisioning
- Resolve upstream GPLv3+ transitive dependencies (`pyautogui`/`MouseInfo`/`pymsgbox`) by building a minimal signed Apache-2.0 computer controller if NVIDIA has not resolved them upstream
- Windows installer & code-signing pipeline
