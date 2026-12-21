import { useCallback, useEffect, useState } from "react";
import {
  api,
  initHostConnection,
  type ApprovalItem,
  type AuditItem,
  type HostEventItem,
  type StatusPayload,
  type TaskItem,
} from "./api";
import { checkForUpdate, getCurrentVersion, installUpdate, isTauri, type UpdateInfo } from "./updates";

type Screen = "home" | "execution" | "providers" | "permissions" | "settings" | "activity";

const STATE_BADGE: Record<string, string> = {
  ready: "green",
  busy: "blue",
  starting: "amber",
  stopping: "amber",
  stopped: "gray",
  failed: "red",
  completed: "green",
  running: "blue",
  cancelled: "amber",
  pending: "amber",
  approved: "green",
  rejected: "red",
  allow: "green",
  require_approval: "amber",
  block: "red",
};

function fmtMs(ms?: number | null): string {
  if (ms == null) return "—";
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${Math.round(ms)} ms`;
}

export default function App() {
  const [screen, setScreen] = useState<Screen>("home");
  const [connected, setConnected] = useState(false);
  const [status, setStatus] = useState<StatusPayload | null>(null);
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [events, setEvents] = useState<HostEventItem[]>([]);
  const [audit, setAudit] = useState<AuditItem[]>([]);
  const [vaultBackend, setVaultBackend] = useState<string>("windows_credential_manager");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Command composer state
  const [instruction, setInstruction] = useState("");
  const [runtimeId, setRuntimeId] = useState("opencode");
  const [modelSelections, setModelSelections] = useState<Record<string, string>>({});
  const [availableModels, setAvailableModels] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false);

  // BYOK form state (cleared immediately after save; never populated from backend)
  const [keyInputs, setKeyInputs] = useState<Record<string, string>>({});
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; message: string }>>({});

  // Settings draft
  const [hotkeyDraft, setHotkeyDraft] = useState("Ctrl+Alt+Shift+F12");
  const [voiceBusy, setVoiceBusy] = useState(false);

  // Application updates (Tauri only)
  const [updateInfo, setUpdateInfo] = useState<UpdateInfo | null>(null);
  const [currentVersion, setCurrentVersion] = useState<string | null>(null);
  const [updating, setUpdating] = useState(false);
  const [updatePct, setUpdatePct] = useState<number | null>(null);

  const refreshAll = useCallback(async () => {
    try {
      const [st, tk, ap, prov, act] = await Promise.all([
        api.getStatus(),
        api.listTasks(),
        api.listApprovals(),
        api.listProviders(),
        api.getActivity(),
      ]);
      setStatus(st);
      setTasks(tk.tasks);
      setApprovals(ap.approvals);
      setVaultBackend(prov.vault_backend);
      setEvents(act.events.slice().reverse());
      setAudit(act.audit.slice().reverse());
      setHotkeyDraft(st.settings.hotkey);
      setConnected(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    let cleanup: (() => void) | undefined;
    (async () => {
      try {
        const cfg = await initHostConnection();
        if (!cfg.token) {
          setError("No local session token found. Launch Open Desktop AI via scripts/launch_desktop_app.py.");
          return;
        }
        await refreshAll();
        cleanup = api.subscribeEvents((evt) => {
          setEvents((prev) => [evt, ...prev].slice(0, 120));
          if (["lifecycle", "approval", "task_started", "task_finished", "emergency_stop", "safety", "provider", "voice"].includes(evt.kind)) {
            void refreshAll();
          }
        });
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    })();
    return () => cleanup?.();
  }, [refreshAll]);

  // Check for updates quietly on launch; failures must never block the app.
  useEffect(() => {
    void getCurrentVersion().then(setCurrentVersion).catch(() => {});
    void checkForUpdate()
      .then(setUpdateInfo)
      .catch(() => {});
  }, []);

  async function handleInstallUpdate() {
    setError(null);
    setUpdating(true);
    setUpdatePct(null);
    try {
      await installUpdate(setUpdatePct);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setUpdating(false);
    }
  }

  async function handleCheckForUpdates() {
    setError(null);
    setNotice(null);
    try {
      const info = await checkForUpdate();
      setUpdateInfo(info);
      setNotice(info ? `Update v${info.version} is available.` : "You are running the latest version.");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  // Load the model list whenever the runtime changes and the host is reachable.
  useEffect(() => {
    if (!connected) return;
    let active = true;
    setAvailableModels([]);
    api
      .listModels(runtimeId)
      .then((res) => {
        if (active) setAvailableModels(res.models);
      })
      .catch(() => {
        if (active) setAvailableModels([]);
      });
    return () => {
      active = false;
    };
  }, [runtimeId, connected]);

  const modelId = modelSelections[runtimeId] ?? "";
  const activeRuntime = (status?.runtimes || []).find((rt) => rt.runtime_id === runtimeId);
  const effectiveModel = modelId || activeRuntime?.default_model || "runtime default";
  const activeTask = tasks.find((t) => t.status === "running") || tasks[0] || null;
  const pendingApprovals = approvals.filter((a) => a.status === "pending");

  async function handleExecute() {
    if (!instruction.trim() || !status) return;
    setError(null);
    setNotice(null);
    setSubmitting(true);
    try {
      await api.execute(instruction.trim(), runtimeId, status.default_session_id, modelId.trim() || undefined);
      setInstruction("");
      setScreen("execution");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleEmergencyStop() {
    setError(null);
    try {
      await api.emergencyStop();
      setNotice("Emergency stop engaged. Queued and future actions are blocked until reset.");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleResetStop() {
    setError(null);
    try {
      await api.resetStop();
      setNotice("Emergency stop cleared. Enable automation explicitly when ready.");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleSaveKey(provider: string) {
    const val = (keyInputs[provider] || "").trim();
    if (!val) return;
    setError(null);
    try {
      await api.saveKey(provider, val);
      setKeyInputs((prev) => ({ ...prev, [provider]: "" }));
      setNotice(`Encrypted ${provider} API key saved to ${vaultBackend}.`);
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleDeleteKey(provider: string) {
    setError(null);
    try {
      await api.deleteKey(provider);
      setTestResults((prev) => {
        const next = { ...prev };
        delete next[provider];
        return next;
      });
      setNotice(`Deleted stored credential for ${provider}.`);
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleTestProvider(provider: string) {
    setError(null);
    try {
      const res = await api.testProvider(provider);
      setTestResults((prev) => ({ ...prev, [provider]: { ok: res.ok, message: res.message } }));
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [provider]: { ok: false, message: err instanceof Error ? err.message : String(err) },
      }));
    }
  }

  async function handleApproval(item: ApprovalItem, approved: boolean) {
    setError(null);
    try {
      await api.decideApproval(item.id, approved, item.digest);
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleControllerStart() {
    setError(null);
    try {
      const res = await api.startController();
      if (!res.ok) setError(res.error || "NOCA controller failed to start.");
      else setNotice("NOCA controller started.");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleControllerStop() {
    setError(null);
    try {
      await api.stopController();
      setNotice("NOCA controller stopped.");
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleControllerSetup() {
    setError(null);
    setNotice("Downloading and verifying NVIDIA NOCA controllers…");
    try {
      const res = await api.setupController();
      if (!res.ok) setError(res.error || "NOCA setup failed.");
      else setNotice(`NOCA controllers verified at ${res.path}`);
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleVoiceToggle() {    if (!status) return;
    setError(null);
    setNotice(null);
    setVoiceBusy(true);
    try {
      if (status.voice?.recording) {
        const res = await api.voiceStopAndRun(runtimeId, status.default_session_id, modelId.trim() || undefined);
        if (!res.ok) {
          setError(res.transcription.error || "Voice recognition failed.");
        } else {
          setNotice(`Voice command heard: "${res.transcription.text}"`);
          setScreen("execution");
        }
      } else {
        await api.voiceStart();
        setNotice("Listening… click 'Stop & Send' when finished speaking.");
      }
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setVoiceBusy(false);
    }
  }

  const navItems: { id: Screen; label: string; badge?: number }[] = [
    { id: "home", label: "Home" },
    { id: "execution", label: "Execution" },
    { id: "providers", label: "AI Providers" },
    { id: "permissions", label: "Permissions", badge: pendingApprovals.length || undefined },
    { id: "settings", label: "Settings" },
    { id: "activity", label: "Activity" },
  ];

  const lcState = status?.lifecycle.state || "stopped";

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          <span>Open Desktop AI</span>
          <span className="brand-sub">Batch 3 · Open Source</span>
        </div>
        <div className="topbar-right">
          <span className={`badge ${STATE_BADGE[lcState] || "gray"}`}>
            NOCA: {lcState.toUpperCase()}
          </span>
          <span className={`badge ${status?.safety.stopped ? "red" : status?.safety.enabled ? "green" : "amber"}`}>
            {status?.safety.stopped ? "STOP LATCHED" : status?.safety.enabled ? "AUTOMATION ON" : "AUTOMATION OFF"}
          </span>
          {status?.safety.stopped ? (
            <button className="btn btn-success" onClick={handleResetStop}>
              Reset Stop
            </button>
          ) : (
            <button className="btn btn-danger" onClick={handleEmergencyStop}>
              STOP ({status?.hotkey.hotkey || "Ctrl+Alt+Shift+F12"})
            </button>
          )}
        </div>
      </header>

      <aside className="sidebar">
        {navItems.map((item) => (
          <button
            key={item.id}
            className={`nav-btn ${screen === item.id ? "active" : ""}`}
            onClick={() => setScreen(item.id)}
          >
            <span>{item.label}</span>
            {item.badge ? <span className="badge amber">{item.badge}</span> : null}
          </button>
        ))}

        <div className="sidebar-footer">
          <div><strong>Host:</strong> {connected ? "Loopback Auth OK" : "Disconnected"}</div>
          <div><strong>Controller PID:</strong> {status?.lifecycle.pid ?? "—"}</div>
          <div><strong>Startup:</strong> {fmtMs(status?.lifecycle.startup_ms)}</div>
          <div><strong>Epoch:</strong> #{status?.lifecycle.observation_epoch ?? 0}</div>
        </div>
      </aside>

      <main className="main">
        {error && (
          <div className="alert error" role="alert">
            <strong>Error:</strong> {error}{" "}
            <button className="btn" style={{ marginLeft: 10, padding: "2px 8px" }} onClick={() => setError(null)}>
              Dismiss
            </button>
          </div>
        )}
        {notice && (
          <div className="alert info">
            {notice}{" "}
            <button className="btn" style={{ marginLeft: 10, padding: "2px 8px" }} onClick={() => setNotice(null)}>
              Dismiss
            </button>
          </div>
        )}
        {updateInfo && (
          <div className="alert info row" style={{ justifyContent: "space-between" }}>
            <span>
              Update <strong>v{updateInfo.version}</strong> is available
              {currentVersion ? ` (you have v${currentVersion})` : ""}.
              {updateInfo.notes ? ` ${updateInfo.notes}` : ""}
            </span>
            <span className="row">
              {updating && updatePct !== null ? <span>{updatePct}%</span> : null}
              <button className="btn btn-primary" disabled={updating} onClick={handleInstallUpdate}>
                {updating ? "Updating…" : "Restart & Update"}
              </button>
              <button className="btn" disabled={updating} onClick={() => setUpdateInfo(null)}>
                Later
              </button>
            </span>
          </div>
        )}
        {pendingApprovals.length > 0 && screen !== "permissions" && (
          <div className="alert warn row" style={{ justifyContent: "space-between" }}>
            <span><strong>{pendingApprovals.length}</strong> sensitive action(s) awaiting your approval.</span>
            <button className="btn" onClick={() => setScreen("permissions")}>Review Approvals</button>
          </div>
        )}

        {screen === "home" && (
          <>
            <h1 className="page-title">Command Center</h1>
            <p className="page-desc">
              Enter a natural-language instruction. All AI runtimes route through SafetyGuard and the persistent NOCA controller.
            </p>

            <div className="grid-3" style={{ marginBottom: 14 }}>
              <div className="card" style={{ marginBottom: 0 }}>
                <div className="stat-label">Controller</div>
                <div className="stat-value" style={{ textTransform: "capitalize" }}>{lcState}</div>
                <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 4 }}>
                  Health: {status?.lifecycle.last_health_ok == null ? "Not probed" : status.lifecycle.last_health_ok ? `Healthy (${fmtMs(status.lifecycle.last_health_ms)})` : "Unhealthy"}
                </div>
                {status?.lifecycle.last_error && (
                  <div style={{ fontSize: 12, color: "var(--red)", marginTop: 4 }}>{status.lifecycle.last_error}</div>
                )}
                <div className="row" style={{ marginTop: 8, flexWrap: "wrap" }}>
                  <button className="btn" onClick={handleControllerStart}>Start</button>
                  <button className="btn" onClick={handleControllerStop}>Stop</button>
                  <button className="btn" onClick={handleControllerSetup} title="Download and verify the NVIDIA NOCA controllers">Get NOCA</button>
                </div>
              </div>
              <div className="card" style={{ marginBottom: 0 }}>
                <div className="stat-label">Approved Apps</div>
                <div className="stat-value">{status?.app_allowlist.length ?? 0}</div>
                <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 4 }}>
                  {status?.app_allowlist.join(", ") || "notepad, paint, calculator, explorer"}
                </div>
              </div>
              <div className="card" style={{ marginBottom: 0 }}>
                <div className="stat-label">Global Stop Hotkey</div>
                <div className="stat-value" style={{ fontSize: 15 }}>{status?.hotkey.hotkey || "Ctrl+Alt+Shift+F12"}</div>
                <div style={{ fontSize: 12, color: status?.hotkey.registered ? "var(--green)" : "var(--amber)", marginTop: 4 }}>
                  {status?.hotkey.registered ? "Registered system-wide" : status?.hotkey.error || "Not registered"}
                </div>
              </div>
            </div>

            <div className="card">
              <div className="card-title">
                <span>New Instruction</span>
                <div className="row" style={{ width: 460 }}>
                  <select value={runtimeId} onChange={(e) => setRuntimeId(e.target.value)} aria-label="AI runtime">
                    {(status?.runtimes || []).map((rt) => (
                      <option key={rt.runtime_id} value={rt.runtime_id}>
                        {rt.runtime_id.toUpperCase()} — {rt.status}
                      </option>
                    ))}
                  </select>
                  <input
                    list="model-options"
                    value={modelId}
                    onChange={(e) => setModelSelections((prev) => ({ ...prev, [runtimeId]: e.target.value }))}
                    aria-label="Model override"
                    placeholder={`Model (default: ${activeRuntime?.default_model || "runtime default"})`}
                    title="Pick a model discovered from the provider, or type any model id. Empty = runtime default."
                    style={{ flex: 1 }}
                  />
                  <datalist id="model-options">
                    {availableModels.map((m) => (
                      <option key={m} value={m} />
                    ))}
                  </datalist>
                </div>
              </div>
              <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 6 }}>
                Active model: <span className="mono">{effectiveModel}</span>
                {modelId ? " (override)" : " (runtime default)"}
                {availableModels.length > 0 ? ` · ${availableModels.length} model(s) discovered` : ""}
              </div>
              <textarea
                rows={4}
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                placeholder="Open Notepad and write a short paragraph explaining artificial intelligence."
              />
              <div className="row" style={{ justifyContent: "space-between", marginTop: 12 }}>
                <div className="row">
                  <button
                    className="btn"
                    onClick={() => setInstruction("Open Notepad and write Hello World from Open Desktop AI.")}
                  >
                    Notepad Demo
                  </button>
                  <button
                    className="btn"
                    onClick={() => setInstruction("Open Paint and confirm the window is ready.")}
                  >
                    Paint Demo
                  </button>
                </div>
                <div className="row">
                  <button
                    className={`btn ${status?.voice?.recording ? "btn-danger" : ""}`}
                    disabled={voiceBusy || !!status?.safety.stopped}
                    onClick={handleVoiceToggle}
                  >
                    {status?.voice?.recording ? "Stop & Send Voice" : "Push to Talk"}
                  </button>
                  {status?.voice?.recording && (
                    <button className="btn" onClick={async () => { await api.voiceCancel(); await refreshAll(); }}>
                      Cancel Mic
                    </button>
                  )}
                  {status?.voice?.speaking && (
                    <button className="btn btn-danger" onClick={async () => { await api.voiceStopSpeaking(); await refreshAll(); }}>
                      Stop Voice
                    </button>
                  )}
                  {activeTask?.status === "running" && (
                    <button className="btn btn-danger" onClick={() => api.cancelTask(activeTask.task_id)}>
                      Cancel Active
                    </button>
                  )}
                  <button
                    className="btn btn-primary"
                    disabled={submitting || !instruction.trim() || !!status?.safety.stopped}
                    onClick={handleExecute}
                  >
                    {submitting ? "Dispatching..." : "Execute"}
                  </button>
                </div>
              </div>
              {status?.voice && (
                <div style={{ marginTop: 10, fontSize: 12, color: "var(--muted)", display: "flex", justifyContent: "space-between", gap: 12 }}>
                  <span>
                    Voice: <strong style={{ color: status.voice.recording ? "var(--red)" : status.voice.speaking ? "var(--accent)" : "var(--text)" }}>{status.voice.state.toUpperCase()}</strong>
                    {status.voice.last_transcript ? <> · Last heard: “{status.voice.last_transcript}”</> : null}
                    {!status.voice.stt_available ? <> · Install Hex or add an OpenAI key for speech input (text &amp; OpenCode work without it)</> : null}
                  </span>
                  <span>TTS: {status.voice.tts_mode}</span>
                </div>
              )}
            </div>

            <div className="card">
              <div className="card-title">
                <span>Conversation & Recent Results</span>
                <span className="badge gray mono">{status?.default_session_id || "—"}</span>
              </div>
              {tasks.length === 0 ? (
                <div className="empty">No tasks executed in this session yet. Try the Notepad Demo above.</div>
              ) : (
                <div className="bubble-list">
                  {tasks.slice(0, 8).map((t) => (
                    <div key={t.task_id}>
                      <div className="bubble user">
                        <div className="bubble-meta">
                          <span><strong>You</strong> · {t.runtime_id}</span>
                          <span>{fmtMs(t.elapsed_ms)}</span>
                        </div>
                        {t.instruction}
                      </div>
                      <div className="bubble" style={{ marginTop: 6 }}>
                        <div className="bubble-meta">
                          <span>
                            <span className={`badge ${STATE_BADGE[t.status] || "gray"}`}>{t.status}</span>
                          </span>
                          <span>{t.steps} step(s) · {t.actions.length} action(s)</span>
                        </div>
                        {t.final_text || t.error || "Waiting for runtime output..."}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}

        {screen === "execution" && (
          <>
            <h1 className="page-title">Execution Monitor</h1>
            <p className="page-desc">Live step status, verification results, elapsed timings, and recovery state.</p>

            {!activeTask ? (
              <div className="card"><div className="empty">No execution recorded yet.</div></div>
            ) : (
              <>
                <div className="card">
                  <div className="card-title">
                    <span>Task <span className="mono">{activeTask.task_id}</span></span>
                    <span className={`badge ${STATE_BADGE[activeTask.status] || "gray"}`}>{activeTask.status}</span>
                  </div>
                  <div style={{ marginBottom: 10, fontSize: 14 }}><strong>Instruction:</strong> {activeTask.instruction}</div>
                  <div className="grid-3">
                    <div>
                      <div className="stat-label">Runtime</div>
                      <div style={{ marginTop: 4 }}>{activeTask.runtime_id}</div>
                    </div>
                    <div>
                      <div className="stat-label">Elapsed</div>
                      <div style={{ marginTop: 4 }}>{fmtMs(activeTask.elapsed_ms)}</div>
                    </div>
                    <div>
                      <div className="stat-label">Steps / Actions</div>
                      <div style={{ marginTop: 4 }}>{activeTask.steps} / {activeTask.actions.length}</div>
                    </div>
                  </div>
                  {activeTask.error && <div className="alert error" style={{ marginTop: 12, marginBottom: 0 }}>{activeTask.error}</div>}
                  {activeTask.final_text && <div className="alert info" style={{ marginTop: 12, marginBottom: 0 }}>{activeTask.final_text}</div>}
                </div>

                <div className="card">
                  <div className="card-title">Action & Verification Timeline</div>
                  {activeTask.actions.length === 0 ? (
                    <div className="empty">No tool actions dispatched for this task yet.</div>
                  ) : (
                    <table>
                      <thead>
                        <tr>
                          <th>#</th>
                          <th>Tool</th>
                          <th>Status</th>
                          <th>Verified</th>
                          <th>Elapsed</th>
                          <th>Details</th>
                        </tr>
                      </thead>
                      <tbody>
                        {activeTask.actions.map((a, i) => (
                          <tr key={i}>
                            <td>{i + 1}</td>
                            <td className="mono">{a.tool_name || a.tool || "—"}</td>
                            <td><span className={`badge ${a.ok === false ? "red" : "green"}`}>{a.ok === false ? "failed" : "ok"}</span></td>
                            <td>{a.verified === true ? <span className="badge green">UIA Verified</span> : a.verified === false ? <span className="badge red">Unverified</span> : "—"}</td>
                            <td>{fmtMs(a.elapsed_ms)}</td>
                            <td className="mono">{a.message || a.error_type || "—"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </>
            )}
          </>
        )}

        {screen === "providers" && (
          <>
            <h1 className="page-title">AI Providers & Secure BYOK</h1>
            <p className="page-desc">
              Keys are stored encrypted via <strong>{vaultBackend}</strong> and are never returned to the UI or written to logs or Git.
            </p>

            {(status?.runtimes || []).map((rt) => {
              const cred = status?.credentials.find((c) => c.provider === rt.runtime_id);
              const isCloud = rt.runtime_id !== "opencode";
              const tr = testResults[rt.runtime_id];
              return (
                <div key={rt.runtime_id} className="card">
                  <div className="card-title">
                    <span>{rt.runtime_id.toUpperCase()}</span>
                    <span className={`badge ${rt.configured && rt.available ? "green" : "amber"}`}>{rt.status}</span>
                  </div>
                  <div style={{ fontSize: 12.5, color: "var(--muted)", marginBottom: 10 }}>
                    Default model: <span className="mono">{rt.default_model}</span>
                    {cred?.configured ? <> · Stored key: <span className="mono">{cred.masked_hint}</span></> : null}
                  </div>
                  {isCloud ? (
                    <div className="row">
                      <input
                        type="password"
                        value={keyInputs[rt.runtime_id] || ""}
                        onChange={(e) => setKeyInputs((prev) => ({ ...prev, [rt.runtime_id]: e.target.value }))}
                        placeholder={`Enter ${rt.runtime_id} API key (encrypted at rest)`}
                        style={{ flex: 1 }}
                      />
                      <button className="btn btn-primary" onClick={() => handleSaveKey(rt.runtime_id)}>Save Key</button>
                      <button className="btn" disabled={!cred?.configured} onClick={() => handleTestProvider(rt.runtime_id)}>Test</button>
                      <button className="btn btn-danger" disabled={!cred?.configured} onClick={() => handleDeleteKey(rt.runtime_id)}>Delete</button>
                    </div>
                  ) : (
                    <div className="row">
                      <span style={{ fontSize: 12.5, color: "var(--muted)", flex: 1 }}>
                        {rt.status === "missing_binary"
                          ? "OpenCode CLI not found - install OpenCode or add opencode-cli to PATH."
                          : "Uses local isolated MCP workspace. Your global OpenCode config is never modified."}
                      </span>
                      <button className="btn" onClick={() => handleTestProvider(rt.runtime_id)}>Test OpenCode</button>
                    </div>
                  )}
                  {tr && (
                    <div className={`alert ${tr.ok ? "info" : "error"}`} style={{ marginTop: 10, marginBottom: 0 }}>
                      {tr.message}
                    </div>
                  )}
                </div>
              );
            })}

            <div className="card">
              <div className="card-title">Speech Recognition &amp; Voice Output</div>
              <div style={{ fontSize: 12.5, color: "var(--muted)" }}>
                <strong>Hex</strong> runs speech recognition locally on this PC and needs no API key:
                install Hex and keep <span className="mono">hex</span> on PATH. <strong>OpenAI</strong> speech
                recognition is the cloud alternative and reuses the OpenAI key above. Voice output uses free
                Windows SAPI by default, with OpenAI TTS as an optional cloud voice.
              </div>
            </div>
          </>
        )}

        {screen === "permissions" && (
          <>
            <h1 className="page-title">Permissions & Approvals</h1>
            <p className="page-desc">
              Every approval is cryptographically bound to the exact action, target app, and arguments. Any change requires fresh approval.
            </p>

            <div className="card">
              <div className="card-title">Pending Requests ({pendingApprovals.length})</div>
              {pendingApprovals.length === 0 ? (
                <div className="empty">No actions are currently awaiting approval.</div>
              ) : (
                pendingApprovals.map((item) => (
                  <div key={item.id} className="bubble" style={{ marginBottom: 10 }}>
                    <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                      <strong>{item.action} → {item.target_app}</strong>
                      <span className="mono" style={{ color: "var(--muted)" }}>{item.digest.slice(0, 12)}…</span>
                    </div>
                    <div style={{ fontSize: 12.5, color: "var(--muted)", marginBottom: 6 }}>{item.reason}</div>
                    <pre className="mono" style={{ margin: "0 0 8px", color: "#cbd5e1" }}>{JSON.stringify(item.arguments, null, 2)}</pre>
                    <div className="row">
                      <button className="btn btn-success" onClick={() => handleApproval(item, true)}>Approve</button>
                      <button className="btn btn-danger" onClick={() => handleApproval(item, false)}>Reject</button>
                    </div>
                  </div>
                ))
              )}
            </div>

            <div className="card">
              <div className="card-title">Action Policy Matrix</div>
              <table>
                <thead>
                  <tr><th>Action Category</th><th>Policy</th></tr>
                </thead>
                <tbody>
                  {(status?.policy_matrix || []).map((row, idx) => (
                    <tr key={idx}>
                      <td>{row.action}</td>
                      <td><span className={`badge ${STATE_BADGE[row.policy] || "gray"}`}>{row.policy.replace("_", " ")}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        {screen === "settings" && (
          <>
            <h1 className="page-title">Settings & Controller Lifecycle</h1>
            <p className="page-desc">Manage persistent NOCA controller lifecycle, automation gate, and global stop hotkey.</p>

            <div className="card">
              <div className="card-title">
                <span>NOCA Controller Supervision</span>
                <span className={`badge ${STATE_BADGE[lcState] || "gray"}`}>{lcState}</span>
              </div>
              <div className="row">
                <button className="btn btn-primary" onClick={async () => { await api.startController(); await refreshAll(); }}>Start Warm</button>
                <button className="btn" onClick={async () => { await api.checkControllerHealth(); await refreshAll(); }}>Check Health</button>
                <button className="btn" onClick={async () => { await api.recoverController(); await refreshAll(); }}>Recover</button>
                <button className="btn btn-danger" onClick={async () => { await api.stopController(); await refreshAll(); }}>Stop Controller</button>
              </div>
              {status?.lifecycle.last_error && (
                <div className="alert error" style={{ marginTop: 10, marginBottom: 0 }}>{status.lifecycle.last_error}</div>
              )}
            </div>

            <div className="grid-2">
              <div className="card">
                <div className="card-title">Safety Controls</div>
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
                  <span>Desktop Automation Gate</span>
                  <button
                    className={`btn ${status?.safety.enabled ? "btn-danger" : "btn-success"}`}
                    disabled={!!status?.safety.stopped}
                    onClick={async () => {
                      await api.setAutomation(!status?.safety.enabled);
                      await refreshAll();
                    }}
                  >
                    {status?.safety.enabled ? "Disable" : "Enable"}
                  </button>
                </div>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <span>Background Screen Monitoring</span>
                  <button
                    className="btn"
                    onClick={async () => {
                      await api.updateSettings({
                        allow_background_screen_monitoring: !status?.settings.allow_background_screen_monitoring,
                      });
                      await refreshAll();
                    }}
                  >
                    {status?.settings.allow_background_screen_monitoring ? "On" : "Off (Safe Default)"}
                  </button>
                </div>
              </div>

              <div className="card">
                <div className="card-title">Global Emergency Stop Hotkey</div>
                <div className="row">
                  <input type="text" value={hotkeyDraft} onChange={(e) => setHotkeyDraft(e.target.value)} />
                  <button
                    className="btn btn-primary"
                    onClick={async () => {
                      try {
                        await api.updateSettings({ hotkey: hotkeyDraft });
                        setNotice(`Updated global stop hotkey to ${hotkeyDraft}`);
                        await refreshAll();
                      } catch (err) {
                        setError(err instanceof Error ? err.message : String(err));
                      }
                    }}
                  >
                    Apply
                  </button>
                </div>
                <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 8 }}>
                  Status: {status?.hotkey.registered ? "Registered" : status?.hotkey.conflict ? "Conflict detected!" : status?.hotkey.error || "Inactive"}
                </div>
              </div>
            </div>

            {isTauri() && (
              <div className="card">
                <div className="card-title">
                  <span>Application Updates</span>
                  <span className={`badge ${updateInfo ? "amber" : "green"}`}>
                    {updateInfo ? `v${updateInfo.version} available` : "Up to date"}
                  </span>
                </div>
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <div style={{ fontSize: 12.5, color: "var(--muted)" }}>
                    Current version: <span className="mono">{currentVersion || "unknown"}</span> · Updates come from GitHub Releases and are signature-verified before install.
                  </div>
                  <button className="btn" onClick={handleCheckForUpdates}>Check Now</button>
                </div>
              </div>
            )}

            <div className="card">
              <div className="card-title">
                <span>Voice Input &amp; Speech Responses</span>
                <span className={`badge ${status?.voice?.devices.available ? "green" : "amber"}`}>
                  {status?.voice?.devices.available ? "Audio Ready" : "No Audio Device"}
                </span>
              </div>
              <div className="grid-2">
                <div>
                  <div className="stat-label" style={{ marginBottom: 6 }}>Speech Recognition (STT) Provider</div>
                  <select
                    value={status?.voice?.stt_mode || "auto"}
                    onChange={async (e) => {
                      try {
                        await api.voiceUpdateSettings({ stt_mode: e.target.value });
                        await refreshAll();
                      } catch (err) {
                        setError(String(err));
                      }
                    }}
                  >
                    <option value="auto">Auto (Hex Local → OpenAI Cloud)</option>
                    <option value="hex">Hex Local (No API Key)</option>
                    <option value="openai">OpenAI Cloud STT</option>
                  </select>
                </div>
                <div>
                  <div className="stat-label" style={{ marginBottom: 6 }}>Speech Output (TTS) Mode</div>
                  <select
                    value={status?.voice?.tts_mode || "auto"}
                    onChange={async (e) => {
                      try {
                        await api.voiceUpdateSettings({ tts_mode: e.target.value });
                        await refreshAll();
                      } catch (err) {
                        setError(String(err));
                      }
                    }}
                  >
                    <option value="auto">Auto (OpenAI Cloud → Windows SAPI Offline)</option>
                    <option value="windows_sapi">Windows SAPI Offline (No API Key)</option>
                    <option value="openai">OpenAI Cloud TTS</option>
                    <option value="off">Off (Text Only)</option>
                  </select>
                </div>
              </div>
              <div className="row" style={{ marginTop: 10, alignItems: "center", gap: 10 }}>
                <button
                  className={`btn ${status?.voice?.speak_responses ? "btn-success" : ""}`}
                  onClick={async () => {
                    await api.voiceUpdateSettings({ speak_responses: !status?.voice?.speak_responses });
                    await refreshAll();
                  }}
                >
                  Speak Replies: {status?.voice?.speak_responses ? "On" : "Off"}
                </button>
                <button
                  className="btn"
                  onClick={async () => {
                    const r = await api.voiceSpeak("Open Desktop AI voice output is working.");
                    if (!r.ok && r.error) setError(r.error);
                    else setNotice(`Spoke test message via ${r.provider}.`);
                  }}
                >
                  Test Voice
                </button>
              </div>
              <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 10 }}>
                Mic: {status?.voice?.devices.default_input || "—"} · Speaker: {status?.voice?.devices.default_output || "—"} ·
                STT: {status?.voice?.stt_provider || "—"} ({status?.voice?.stt_mode || "auto"}) ·
                Hex: {status?.voice?.hex_stt_available ? "Ready" : "Not installed"} ·
                OpenAI: {status?.voice?.openai_stt_available ? "Key set" : "No key"} ·
                Local TTS: {status?.voice?.local_tts_available ? "Windows SAPI Ready" : "Unavailable"}
                {!status?.voice?.hex_stt_available && (
                  <div style={{ marginTop: 4 }}>
                    Install Hex from https://anoma.ly/hex/ for free local speech recognition (no API key needed).
                  </div>
                )}
              </div>
            </div>
          </>
        )}

        {screen === "activity" && (
          <>
            <h1 className="page-title">Activity & Redacted Audit Log</h1>
            <p className="page-desc">All API keys, bearer tokens, and raw typed text are automatically redacted.</p>

            <div className="card">
              <div className="card-title">Live Event Stream ({events.length})</div>
              {events.length === 0 ? (
                <div className="empty">No events captured yet.</div>
              ) : (
                <table>
                  <thead>
                    <tr><th>Type</th><th>Message</th></tr>
                  </thead>
                  <tbody>
                    {events.slice(0, 40).map((evt, idx) => (
                      <tr key={idx}>
                        <td><span className="badge blue mono">{evt.kind}</span></td>
                        <td>{evt.message}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>

            <div className="card">
              <div className="card-title">SafetyGuard Audit Log ({audit.length})</div>
              {audit.length === 0 ? (
                <div className="empty">No SafetyGuard events yet.</div>
              ) : (
                <table>
                  <thead>
                    <tr><th>Action</th><th>Decision</th><th>Reason</th><th>Details</th></tr>
                  </thead>
                  <tbody>
                    {audit.slice(0, 40).map((a, idx) => (
                      <tr key={idx}>
                        <td className="mono">{a.action}</td>
                        <td><span className={`badge ${a.decision === "allowed" ? "green" : "amber"}`}>{a.decision}</span></td>
                        <td>{a.reason}</td>
                        <td className="mono">{JSON.stringify(a.details)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </>
        )}
      </main>
    </div>
  );
}
