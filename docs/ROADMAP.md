# Open Desktop AI — Roadmap

Free, open-source (Apache-2.0), Windows-first personal AI desktop assistant powered by OpenCode or optional cloud BYOK APIs and verified NVIDIA NOCA controllers. No enterprise SSO, RBAC, multi-tenant servers, Docker, WSL2, or local LLM requirements.

## Completed
- **Batch 1:** NOCA `v0.0.1` evaluation, Ed25519 manifest check, loopback TLS + SHA-256 scoped token controller host, `SafetyGuard`, restricted MCP server, live Notepad/Paint/OpenCode verification.
- **Batch 2:** Persistent `ControllerLifecycleManager`, `ApprovedAppLauncher`, UIA-verified `VerifiedTextEntry`, `CredentialVault` (Windows Credential Manager / DPAPI), SHA-256 digest-bound `ApprovalManager`, `GlobalStopHotkey` (`Ctrl+Alt+Shift+F12`), `AgentRuntime` + mandatory `ActionDispatcher` (OpenCode, OpenAI, Anthropic, Gemini), loopback FastAPI host, React + TypeScript UI (6 screens).

## Batch 3 (Current): Usable Native Desktop App + Voice
- Install Rust toolchain + compile native **Tauri 2** Windows executable (`open-desktop-ai.exe`)
- Apache-2.0 `LICENSE` file at repository root
- Cloud speech-to-text (`OpenAIWhisperSTT`) + cloud TTS (`OpenAITTS`) + offline zero-key Windows SAPI fallback (`WindowsSapiTTS`)
- Push-to-talk audio recording (`sounddevice`) and instant voice/TTS interruption tied to `SafetyGuard` & `Ctrl+Alt+Shift+F12`
- Voice-to-OpenCode/NOCA workflow integrated across backend endpoints and Desktop UI (6 screens)

## Batch 4: Faster & Smarter Computer Interaction
- Faster screenshot capture / observation benchmarks (DXGI Desktop Duplication evaluation vs GDI)
- Fewer unnecessary model calls and faster OpenCode startup/session reuse
- Browser automation via NOCA `browser_controller` or Playwright (e.g., Chrome search → summarize → save to Notepad)
- Multi-application workflows and smarter recovery from failed actions

## Batch 5: Multi-PC Support & GitHub Sharing
- Simple Windows installer and portable build evaluation
- First-run setup wizard (OpenCode detection, optional BYOK provider keys stored per-machine, NOCA setup script)
- GitHub-friendly docs and automated CI build/test workflows

## Batch 6: Daily-Use Personal Assistant Capabilities
- Continuous voice conversation & better barge-in / correction
- Reusable workflows, task history, multi-monitor support, custom shortcuts, and context-aware desktop interaction
- Optional future local-model support
