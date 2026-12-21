use serde::Serialize;

#[derive(Serialize)]
struct HostConfig {
    host_url: String,
    session_token: String,
}

#[tauri::command]
fn get_host_config() -> HostConfig {
    // Provided exclusively by the trusted local launcher process.
    // Never exposes unrestricted shell commands or arbitrary OS exec to the frontend.
    HostConfig {
        host_url: std::env::var("ODA_HOST_URL").unwrap_or_default(),
        session_token: std::env::var("ODA_SESSION_TOKEN").unwrap_or_default(),
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![get_host_config])
        .run(tauri::generate_context!())
        .expect("error while running Open Desktop AI");
}
