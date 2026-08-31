//! Tauri desktop entry point.
//! The existing FastAPI service remains the local automation engine and is
//! bundled as a sidecar, so end users do not need Python or Docker installed.

// Release builds are graphical Windows applications. Without this attribute,
// Windows creates a visible console host for the Tauri main process.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::{
    env, fs,
    io::{Read, Write},
    net::{SocketAddr, TcpStream},
    process::{Child, Command},
    sync::Mutex,
    thread,
    time::{Duration, Instant},
};
use tauri::Manager;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

struct BackendSidecar(Mutex<Option<Child>>);

/// Write a small startup trace outside the installation directory.  It makes
/// packaged-startup problems diagnosable without affecting the UI.
fn log_startup(message: &str) {
    if let Some(local_app_data) = env::var_os("LOCALAPPDATA") {
        let directory = std::path::PathBuf::from(local_app_data).join("AstraCoreControl");
        let _ = fs::create_dir_all(&directory);
        let log_file = directory.join("tauri-startup.log");
        if let Ok(mut file) = fs::OpenOptions::new().create(true).append(true).open(log_file) {
            let _ = writeln!(file, "{message}");
        }
    }
}

fn backend_is_healthy() -> bool {
    let address = SocketAddr::from(([127, 0, 0, 1], 32684));
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_millis(400)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(1)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(1)));
    if stream
        .write_all(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        .is_err()
    {
        return false;
    }

    let mut response = String::new();
    stream.read_to_string(&mut response).is_ok()
        && response.starts_with("HTTP/1.1 200")
}

fn wait_for_backend(child: &mut Child, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if backend_is_healthy() {
            return true;
        }
        if matches!(child.try_wait(), Ok(Some(_))) {
            return false;
        }
        thread::sleep(Duration::from_millis(350));
    }
    false
}

fn main() {
    tauri::Builder::default()
        .manage(BackendSidecar(Mutex::new(None)))
        .setup(|app| {
            log_startup("Tauri initialized; waiting for the local FastAPI sidecar.");
            let main_window = app
                .get_webview_window("main")
                .ok_or("main window is not configured")?;

            if backend_is_healthy() {
                log_startup("An existing local backend is healthy; showing the main window.");
                main_window.show()?;
                return Ok(());
            }

            let resource_directory = app.path().resource_dir()?;
            let backend_executable = resource_directory
                .join("backend")
                .join("AstraCoreBackend.exe");
            let runtime_directory = app.path().app_local_data_dir()?.join("runtime");
            fs::create_dir_all(&runtime_directory)?;

            let mut command = Command::new(&backend_executable);
            command.current_dir(&runtime_directory);
            #[cfg(windows)]
            command.creation_flags(0x08000000); // CREATE_NO_WINDOW

            match command.spawn() {
                Ok(mut child) => {
                    let healthy = wait_for_backend(&mut child, Duration::from_secs(90));
                    if healthy {
                        log_startup("Local backend health check passed; showing the main window.");
                    } else {
                        log_startup("Local backend health check failed or timed out; showing disconnected UI.");
                    }
                    *app
                        .state::<BackendSidecar>()
                        .0
                        .lock()
                        .expect("backend state poisoned") = Some(child);
                    main_window.show()?;
                }
                Err(error) => {
                    log_startup(&format!("Local backend sidecar failed to start: {error}"));
                    main_window.show()?;
                }
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if matches!(event, tauri::WindowEvent::CloseRequested { .. }) {
                if let Some(state) = window.try_state::<BackendSidecar>() {
                    if let Some(mut child) = state.0.lock().expect("backend state poisoned").take() {
                        let _ = child.kill();
                    }
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("failed to run 星枢智控");
}
