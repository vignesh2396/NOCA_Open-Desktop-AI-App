export type LifecycleSnapshot = {
  state: "stopped" | "starting" | "ready" | "busy" | "stopping" | "failed";
  pid: number | null;
  base_url: string | null;
  startup_ms: number | null;
  last_health_ok: boolean | null;
  last_health_ms: number | null;
  restart_count: number;
  observation_epoch: number;
  last_error: string | null;
  owned_by_host: boolean;
};

export type RuntimeHealth = {
  runtime_id: string;
  available: boolean;
  configured: boolean;
  status: string;
  default_model: string;
  details: Record<string, unknown>;
};

export type CredentialMeta = {
  provider: string;
  configured: boolean;
  masked_hint: string | null;
  backend: string;
  updated_at: number | null;
};

export type ApprovalItem = {
  id: string;
  action: string;
  target_app: string;
  arguments: Record<string, unknown>;
  reason: string;
  digest: string;
  status: string;
  created_at: number;
  resolved_at: number | null;
};

export type TaskAction = {
  ok?: boolean;
  tool_name?: string;
  tool?: string;
  verified?: boolean | null;
  error_type?: string | null;
  message?: string | null;
  elapsed_ms?: number;
  data?: Record<string, unknown>;
};

export type TaskItem = {
  task_id: string;
  session_id: string;
  runtime_id: string;
  model: string | null;
  instruction: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  final_text: string;
  error: string | null;
  steps: number;
  actions: TaskAction[];
  started_at: number;
  finished_at: number | null;
  elapsed_ms: number;
};

export type HostEventItem = {
  seq?: number;
  kind: string;
  message: string;
  data?: Record<string, unknown>;
  timestamp_s: number;
};

export type AuditItem = {
  timestamp_ns: number;
  action: string;
  decision: string;
  reason: string;
  details: Record<string, unknown>;
};

export type VoiceStatus = {
  state: "idle" | "listening" | "transcribing" | "executing" | "speaking" | "interrupted" | "error";
  recording: boolean;
  speaking: boolean;
  last_transcript: string;
  last_error: string | null;
  last_latency_ms: number | null;
  tts_mode: "auto" | "openai" | "windows_sapi" | "off";
  speak_responses: boolean;
  stt_mode: "auto" | "hex" | "openai";
  stt_available: boolean;
  stt_provider: string;
  hex_stt_available: boolean;
  openai_stt_available: boolean;
  cloud_tts_available: boolean;
  local_tts_available: boolean;
  devices: {
    available: boolean;
    default_input: string | null;
    default_output: string | null;
    input_count: number;
    output_count: number;
    error: string | null;
  };
};

export type StatusPayload = {
  app: string;
  version: string;
  lifecycle: LifecycleSnapshot;
  safety: {
    enabled: boolean;
    stopped: boolean;
    stop_reason: string | null;
    stop_triggered_at_ns: number | null;
  };
  hotkey: {
    hotkey: string;
    registered: boolean;
    conflict: boolean;
    error: string | null;
    last_triggered_at: number | null;
  };
  voice?: VoiceStatus;
  runtimes: RuntimeHealth[];
  credentials: CredentialMeta[];
  pending_approvals: number;
  default_session_id: string;
  settings: {
    default_runtime: string;
    allow_background_screen_monitoring: boolean;
    hotkey: string;
  };
  app_allowlist: string[];
  policy_matrix: { action: string; policy: string }[];
};

const AUTH_HEADER = "X-ODA-Session-Token";

let baseUrl = "";
let sessionToken = "";

export async function initHostConnection(): Promise<{ baseUrl: string; token: string }> {
  // 1. Check URL fragment (used by standalone Edge/WebView2 launcher).
  const hash = window.location.hash;
  if (hash.includes("token=")) {
    const params = new URLSearchParams(hash.slice(1));
    const tok = params.get("token");
    if (tok) {
      sessionToken = tok;
      baseUrl = window.location.origin;
      window.history.replaceState(null, "", window.location.pathname);
      return { baseUrl, token: sessionToken };
    }
  }

  // 2. Check Tauri IPC bridge if running inside native Tauri 2 shell.
  const win = window as unknown as {
    __TAURI_INTERNALS__?: { invoke: (cmd: string) => Promise<{ host_url: string; session_token: string }> };
  };
  if (win.__TAURI_INTERNALS__?.invoke) {
    const cfg = await win.__TAURI_INTERNALS__.invoke("get_host_config");
    if (cfg.host_url && cfg.session_token) {
      baseUrl = cfg.host_url.replace(/\/$/, "");
      sessionToken = cfg.session_token;
      return { baseUrl, token: sessionToken };
    }
  }

  return { baseUrl, token: sessionToken };
}

async function req<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    [AUTH_HEADER]: sessionToken,
    ...((init.headers as Record<string, string>) || {}),
  };
  const resp = await fetch(`${baseUrl}${path}`, { ...init, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error((data as { detail?: string; error?: string }).detail || (data as { error?: string }).error || `HTTP ${resp.status}`);
  }
  return data as T;
}

export const api = {
  getStatus: () => req<StatusPayload>("/api/status"),
  startController: () => req<{ ok: boolean; error?: string }>("/api/controller/start", { method: "POST" }),
  checkControllerHealth: () => req<{ ok: boolean; latency_ms?: number; error?: string }>("/api/controller/health", { method: "POST" }),
  recoverController: () => req<{ ok: boolean; error?: string }>("/api/controller/recover", { method: "POST" }),
  stopController: () => req<{ ok: boolean }>("/api/controller/stop", { method: "POST" }),
  setupController: () => req<{ ok: boolean; path?: string; error?: string }>("/api/controller/setup", { method: "POST" }),
  execute: (instruction: string, runtime_id: string, session_id: string, model?: string) =>
    req<{ ok: boolean; task: TaskItem }>("/api/execute", {
      method: "POST",
      body: JSON.stringify({ instruction, runtime_id, session_id, model: model || null }),
    }),
  cancelTask: (taskId: string) => req<{ ok: boolean }>(`/api/tasks/${taskId}/cancel`, { method: "POST" }),
  listTasks: () => req<{ tasks: TaskItem[] }>("/api/tasks"),
  emergencyStop: () => req<{ stopped: boolean }>("/api/safety/stop", { method: "POST" }),
  resetStop: () =>
    req<{ ok: boolean }>("/api/safety/reset", {
      method: "POST",
      body: JSON.stringify({ confirmed_by_operator: true }),
    }),
  setAutomation: (enabled: boolean) =>
    req<{ ok: boolean; enabled: boolean }>("/api/safety/automation", {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  listApprovals: () =>
    req<{ approvals: ApprovalItem[]; policy_matrix: { action: string; policy: string }[] }>("/api/approvals"),
  decideApproval: (id: string, approved: boolean, digest: string) =>
    req<{ ok: boolean }>(`/api/approvals/${id}`, {
      method: "POST",
      body: JSON.stringify({ approved, digest }),
    }),
  listProviders: () =>
    req<{ runtimes: RuntimeHealth[]; credentials: CredentialMeta[]; vault_backend: string }>("/api/providers"),
  saveKey: (provider: string, api_key: string) =>
    req<{ ok: boolean; credential: CredentialMeta }>(`/api/providers/${provider}/key`, {
      method: "PUT",
      body: JSON.stringify({ api_key }),
    }),
  deleteKey: (provider: string) =>
    req<{ ok: boolean; removed: boolean }>(`/api/providers/${provider}/key`, { method: "DELETE" }),
  testProvider: (provider: string) =>
    req<{ ok: boolean; message: string; latency_ms?: number; error_type?: string }>(`/api/providers/${provider}/test`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
  listModels: (provider: string) =>
    req<{ provider: string; models: string[]; default_model: string }>(`/api/providers/${provider}/models`),
  getActivity: () => req<{ events: HostEventItem[]; audit: AuditItem[]; tasks: TaskItem[] }>("/api/activity"),
  updateSettings: (payload: { allow_background_screen_monitoring?: boolean; default_runtime?: string; hotkey?: string }) =>
    req<{ ok: boolean }>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  voiceStart: () => req<{ ok: boolean; voice: VoiceStatus }>("/api/voice/start", { method: "POST" }),
  voiceStopAndRun: (runtime_id: string, session_id: string, model?: string) =>
    req<{ ok: boolean; transcription: { ok: boolean; text: string; error?: string }; task?: TaskItem }>("/api/voice/stop-and-run", {
      method: "POST",
      body: JSON.stringify({ runtime_id, session_id, model }),
    }),
  voiceCancel: () => req<{ ok: boolean; voice: VoiceStatus }>("/api/voice/cancel", { method: "POST" }),
  voiceStopSpeaking: () => req<{ ok: boolean; voice: VoiceStatus }>("/api/voice/stop-speaking", { method: "POST" }),
  voiceSpeak: (text: string) =>
    req<{ ok: boolean; spoke: boolean; provider: string; error?: string }>("/api/voice/speak", {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  voiceUpdateSettings: (payload: { stt_mode?: string; tts_mode?: string; speak_responses?: boolean }) =>
    req<{ ok: boolean; voice: VoiceStatus }>("/api/voice/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  subscribeEvents: (onEvent: (evt: HostEventItem) => void): (() => void) => {
    const url = `${baseUrl}/api/events?token=${encodeURIComponent(sessionToken)}`;
    const es = new EventSource(url);
    es.onmessage = (msg) => {
      try {
        onEvent(JSON.parse(msg.data) as HostEventItem);
      } catch {
        // Ignore malformed event payloads.
      }
    };
    return () => es.close();
  },
};
