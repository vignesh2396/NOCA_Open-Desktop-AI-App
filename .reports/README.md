# Evidence Reports

Committed, analysis-friendly evidence for agent work slices. Every folder is
named `YYYY-MM-DD` and contains raw command output captured on that date.

Rules:

- Text only. Never commit secrets, session tokens, API keys, audio, or PII.
- Files are raw output, not hand-edited summaries. Interpretation belongs in
  `docs/BATCH4_REPORT.md` or the ADR.
- Regenerate rather than trust: each file names or implies the command that
  produced it.
- Large or binary artifacts (screenshots, videos, databases) stay out of Git
  and live under the gitignored `artifacts/` directory.

Current contents:

| Folder | File | Command |
|---|---|---|
| `2026-12-21` | `pytest.txt` | `python -m pytest -v` |
| `2026-12-21` | `ui-build.txt` | `npm --prefix desktop run build` |
| `2026-12-21` | `hex-smoke.txt` | SAPI-synthesized speech -> `HexSTT` end-to-end |
| `2026-12-21` | `host-standalone-check.txt` | `launch_desktop_app.py --no-window` + ping/status/UI probe |
| `2026-12-21` | `tauri-embed-check.txt` | Static check that the Tauri exe embeds the compiled UI |
| `2026-12-21` | `transcripts/` | `python scripts/export_session_transcript.py --out .reports/2026-12-21/transcripts` |
