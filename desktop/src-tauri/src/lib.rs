use std::{
    io::{BufRead, BufReader, Read, Write},
    net::TcpStream,
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{mpsc, Mutex},
    time::{Duration, Instant},
};

use serde::Serialize;
use tauri::Manager;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Clone, Serialize)]
struct HostConfig {
    host_url: String,
    session_token: String,
}

struct HostState {
    config: HostConfig,
    child: Mutex<Option<Child>>,
    _job: job::KillOnCloseJob,
}

#[tauri::command]
fn get_host_config(state: tauri::State<'_, HostState>) -> HostConfig {
    // Provided exclusively by the trusted local supervisor process.
    // Never exposes unrestricted shell commands or arbitrary OS exec to the frontend.
    state.config.clone()
}

/// Validate the sidecar's readiness announcement and return its loopback URL.
fn parse_ready_line(line: &str) -> Result<String, String> {
    let value: serde_json::Value =
        serde_json::from_str(line).map_err(|err| format!("invalid sidecar ready line: {err}"))?;
    let event = value.get("event").and_then(|v| v.as_str()).unwrap_or("");
    if event != "ready" {
        return Err(format!("sidecar reported '{event}' instead of ready"));
    }
    let url = value.get("url").and_then(|v| v.as_str()).unwrap_or("");
    if !url.starts_with("http://127.0.0.1:") {
        return Err(format!("sidecar URL '{url}' is not loopback"));
    }
    Ok(url.to_string())
}

fn generate_token() -> String {
    let bytes: [u8; 32] = rand::random();
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn sidecar_path(app: &tauri::App) -> Result<PathBuf, String> {
    let relative = PathBuf::from("oda-host").join("oda-host.exe");
    if let Ok(dir) = app.path().resource_dir() {
        let candidate = dir.join(&relative);
        if candidate.is_file() {
            return Ok(candidate);
        }
    }
    // Development: the sidecar staged inside the crate by scripts/build_sidecar.py.
    let dev = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("resources").join(&relative);
    if dev.is_file() {
        return Ok(dev);
    }
    Err(format!(
        "Host sidecar not found. Build it with: python scripts/build_sidecar.py (looked in {} and the resource dir)",
        dev.display()
    ))
}

fn start_sidecar(app: &tauri::App) -> Result<HostState, String> {
    let exe = sidecar_path(app)?;
    let token = generate_token();

    let log_dir = app
        .path()
        .app_local_data_dir()
        .map_err(|err| format!("cannot resolve app data dir: {err}"))?;
    std::fs::create_dir_all(&log_dir).map_err(|err| format!("cannot create {}: {err}", log_dir.display()))?;
    let stderr = std::fs::File::create(log_dir.join("sidecar-stderr.log"))
        .map_err(|err| format!("cannot open sidecar log: {err}"))?;

    let mut command = Command::new(&exe);
    command
        .args(["serve", "--port", "0", "--token", &token, "--hotkey"])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(stderr);
    if std::env::args().any(|arg| arg == "--auto-start-noca") {
        command.arg("--auto-start-noca");
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = command
        .spawn()
        .map_err(|err| format!("failed to start host sidecar {}: {err}", exe.display()))?;

    let job = match job::KillOnCloseJob::create().and_then(|job| job.assign(&child).map(|_| job)) {
        Ok(job) => job,
        Err(err) => {
            let _ = child.kill();
            return Err(format!("cannot attach sidecar to a job object: {err}"));
        }
    };

    let stdout = child.stdout.take().ok_or_else(|| "sidecar stdout unavailable".to_string())?;
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let mut line = String::new();
        let _ = BufReader::new(stdout).read_line(&mut line);
        let _ = tx.send(line);
    });

    let line = match rx.recv_timeout(Duration::from_secs(30)) {
        Ok(line) => line,
        Err(_) => {
            let _ = child.kill();
            return Err("host sidecar did not become ready within 30s".to_string());
        }
    };
    let host_url = match parse_ready_line(line.trim()) {
        Ok(url) => url,
        Err(err) => {
            let _ = child.kill();
            return Err(err);
        }
    };

    Ok(HostState {
        config: HostConfig {
            host_url,
            session_token: token,
        },
        child: Mutex::new(Some(child)),
        _job: job,
    })
}

fn request_shutdown(config: &HostConfig) -> std::io::Result<()> {
    let addr = config.host_url.trim_start_matches("http://");
    let mut stream = TcpStream::connect(addr)?;
    stream.set_read_timeout(Some(Duration::from_secs(2)))?;
    stream.set_write_timeout(Some(Duration::from_secs(2)))?;
    let request = format!(
        "POST /api/shutdown HTTP/1.1\r\nHost: {addr}\r\nX-ODA-Session-Token: {}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        config.session_token
    );
    stream.write_all(request.as_bytes())?;
    let mut buf = [0u8; 128];
    let _ = stream.read(&mut buf)?;
    Ok(())
}

fn shutdown_sidecar(state: &HostState) {
    let _ = request_shutdown(&state.config);
    let Ok(mut guard) = state.child.lock() else { return };
    let Some(child) = guard.as_mut() else { return };
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return,
            _ if Instant::now() >= deadline => {
                let _ = child.kill();
                let _ = child.wait();
                return;
            }
            _ => std::thread::sleep(Duration::from_millis(100)),
        }
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .invoke_handler(tauri::generate_handler![get_host_config])
        .setup(|app| {
            match start_sidecar(app) {
                Ok(state) => {
                    app.manage(state);
                    Ok(())
                }
                Err(err) => {
                    use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
                    app.dialog()
                        .message(&err)
                        .title("Open Desktop AI failed to start")
                        .kind(MessageDialogKind::Error)
                        .blocking_show();
                    Err(err.into())
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building Open Desktop AI")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit) {
                if let Some(state) = app.try_state::<HostState>() {
                    shutdown_sidecar(&state);
                }
            }
        });
}

#[cfg(windows)]
mod job {
    use std::{
        ffi::c_void,
        mem::{size_of, zeroed},
        os::windows::io::AsRawHandle,
        process::Child,
    };

    use windows_sys::Win32::{
        Foundation::{CloseHandle, HANDLE},
        System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
            SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
    };

    /// Job object that kills every assigned process (and descendants) when the
    /// desktop app exits or crashes.
    pub struct KillOnCloseJob(HANDLE);

    // The handle is owned exclusively by the app state.
    unsafe impl Send for KillOnCloseJob {}
    unsafe impl Sync for KillOnCloseJob {}

    impl KillOnCloseJob {
        pub fn create() -> std::io::Result<Self> {
            let handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if handle.is_null() {
                return Err(std::io::Error::last_os_error());
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { zeroed() };
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = unsafe {
                SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const c_void,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                )
            };
            if ok == 0 {
                let err = std::io::Error::last_os_error();
                unsafe { CloseHandle(handle) };
                return Err(err);
            }
            Ok(Self(handle))
        }

        pub fn assign(&self, child: &Child) -> std::io::Result<()> {
            let ok = unsafe { AssignProcessToJobObject(self.0, child.as_raw_handle() as HANDLE) };
            if ok == 0 {
                Err(std::io::Error::last_os_error())
            } else {
                Ok(())
            }
        }
    }

    impl Drop for KillOnCloseJob {
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ready_line_parses_loopback_url() {
        let line = r#"{"event":"ready","url":"http://127.0.0.1:49785","pid":42}"#;
        assert_eq!(parse_ready_line(line).unwrap(), "http://127.0.0.1:49785");
    }

    #[test]
    fn ready_line_rejects_non_ready_and_non_loopback() {
        assert!(parse_ready_line(r#"{"event":"error","message":"boom"}"#).is_err());
        assert!(parse_ready_line(r#"{"event":"ready","url":"http://0.0.0.0:80"}"#).is_err());
        assert!(parse_ready_line("not json").is_err());
    }

    #[test]
    fn token_is_hex_and_unique() {
        let (a, b) = (generate_token(), generate_token());
        assert_eq!(a.len(), 64);
        assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a, b);
    }

    #[cfg(windows)]
    #[test]
    fn job_object_kills_child_when_dropped() {
        let mut child = std::process::Command::new("cmd")
            .args(["/c", "ping", "-n", "10", "127.0.0.1"])
            .stdout(std::process::Stdio::null())
            .spawn()
            .expect("spawn child");
        {
            let job = job::KillOnCloseJob::create().expect("create job");
            job.assign(&child).expect("assign child");
        }
        std::thread::sleep(Duration::from_millis(500));
        assert!(child.try_wait().expect("try_wait").is_some(), "job close must kill the child");
    }
}
