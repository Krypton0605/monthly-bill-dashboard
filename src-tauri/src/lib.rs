use std::fs;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::webview::DownloadEvent;
use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent};

const HOST: &str = "127.0.0.1";
const DB_FILENAME: &str = "workbench.sqlite";

struct SidecarState {
    child: Mutex<Option<Child>>,
    shutting_down: AtomicBool,
    ready: AtomicBool,
}

impl SidecarState {
    fn new() -> Self {
        Self {
            child: Mutex::new(None),
            shutting_down: AtomicBool::new(false),
            ready: AtomicBool::new(false),
        }
    }

    fn stop(&self) {
        self.shutting_down.store(true, Ordering::SeqCst);
        let maybe_child = self.child.lock().ok().and_then(|mut guard| guard.take());
        let Some(mut child) = maybe_child else {
            return;
        };
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        let pid = child.id() as libc::pid_t;
        unsafe {
            libc::kill(pid, libc::SIGTERM);
        }
        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline {
            if matches!(child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        unsafe {
            libc::kill(-pid, libc::SIGKILL);
        }
        let _ = child.kill();
        let _ = child.wait();
    }
}

fn pick_free_port() -> Result<u16, String> {
    let listener = TcpListener::bind((HOST, 0))
        .map_err(|err| format!("无法分配本机空闲端口：{err}"))?;
    let port = listener
        .local_addr()
        .map_err(|err| format!("无法读取分配的端口：{err}"))?
        .port();
    drop(listener);
    Ok(port)
}

fn resolve_sidecar_path(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    if let Ok(resource_dir) = app.path().resource_dir() {
        let bundled = resource_dir.join("sidecar").join("workbench-backend");
        if bundled.is_file() {
            return Ok(bundled);
        }
    }

    let exe = std::env::current_exe().map_err(|err| format!("无法定位当前程序路径：{err}"))?;
    let exe_dir = exe
        .parent()
        .ok_or_else(|| "无法定位程序所在目录".to_string())?;

    for ancestor in exe_dir.ancestors().take(5) {
        let candidate = ancestor.join("resources").join("sidecar").join("workbench-backend");
        if candidate.is_file() {
            return Ok(candidate);
        }
        let candidate_src = ancestor
            .join("src-tauri")
            .join("resources")
            .join("sidecar")
            .join("workbench-backend");
        if candidate_src.is_file() {
            return Ok(candidate_src);
        }
    }

    Err("找不到后端 sidecar 可执行文件（Resources/sidecar/workbench-backend）。".to_string())
}

fn resolve_db_path(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    if let Some(override_path) = std::env::var_os("WORKBENCH_DB") {
        if !override_path.is_empty() {
            let path = PathBuf::from(override_path);
            if let Some(parent) = path.parent() {
                fs::create_dir_all(parent)
                    .map_err(|err| format!("无法创建数据库目录：{} ({err})", parent.display()))?;
            }
            return Ok(path);
        }
    }

    let data_dir = app
        .path()
        .app_data_dir()
        .map_err(|err| format!("无法获取应用数据目录：{err}"))?;
    fs::create_dir_all(&data_dir)
        .map_err(|err| format!("无法创建应用数据目录：{} ({err})", data_dir.display()))?;

    let target_db = data_dir.join(DB_FILENAME);
    if !target_db.exists() {
        migrate_legacy_data(&target_db);
    }
    Ok(target_db)
}

fn legacy_db_candidates() -> Vec<PathBuf> {
    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        // Inside .../ProjectDir/月末账单工作台.app/Contents/MacOS/bill-workbench-desktop
        if let Some(bundle_parent) = exe
            .parent()
            .and_then(|p| p.parent())
            .and_then(|p| p.parent())
            .and_then(|p| p.parent())
        {
            candidates.push(bundle_parent.join("data").join(DB_FILENAME));
        }
    }
    if let Some(home) = std::env::var_os("HOME") {
        let home_dir = PathBuf::from(home);
        candidates.push(
            home_dir
                .join("Desktop")
                .join("月末账单工作台")
                .join("data")
                .join(DB_FILENAME),
        );
    }
    candidates
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dst)?;
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let src_path = entry.path();
        let dst_path = dst.join(entry.file_name());
        if src_path.is_dir() {
            copy_dir_recursive(&src_path, &dst_path)?;
        } else if src_path.is_file() {
            fs::copy(&src_path, &dst_path)?;
        }
    }
    Ok(())
}

fn migrate_legacy_data(target_db: &Path) {
    let Some(target_dir) = target_db.parent() else {
        return;
    };
    for legacy_db in legacy_db_candidates() {
        if !legacy_db.is_file() || legacy_db == target_db {
            continue;
        }
        let Some(legacy_dir) = legacy_db.parent() else {
            continue;
        };
        if fs::copy(&legacy_db, target_db).is_err() {
            continue;
        }
        for suffix in ["-wal", "-shm"] {
            let src_side = legacy_dir.join(format!("{DB_FILENAME}{suffix}"));
            if src_side.is_file() {
                let dst_side = target_dir.join(format!("{DB_FILENAME}{suffix}"));
                let _ = fs::copy(&src_side, &dst_side);
            }
        }
        let src_secret = legacy_dir.join("mailbox-secret");
        if src_secret.is_file() {
            let dst_secret = target_dir.join("mailbox-secret");
            if fs::copy(&src_secret, &dst_secret).is_ok() {
                let _ = fs::set_permissions(&dst_secret, fs::Permissions::from_mode(0o600));
            }
        }
        let src_mail = legacy_dir.join("mail");
        if src_mail.is_dir() {
            let _ = copy_dir_recursive(&src_mail, &target_dir.join("mail"));
        }
        break;
    }
}

fn is_server_healthy(port: u16) -> bool {
    let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(150)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(200)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(200)));
    let req = format!(
        "GET /api/health HTTP/1.1\r\nHost: {HOST}:{port}\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut text = String::new();
    if stream.read_to_string(&mut text).is_err() {
        return false;
    }
    text.starts_with("HTTP/1.1 200") && text.contains("\"ok\"")
}

fn infer_export_filename(url: &tauri::Url, destination: &Path) -> String {
    if let Some(name) = destination.file_name().and_then(|n| n.to_str()) {
        if !name.trim().is_empty() {
            return name.to_string();
        }
    }
    let path = url.path();
    let ext = if path.contains("excel") { "xlsx" } else { "md" };
    format!("bill-export.{ext}")
}

fn default_downloads_dir() -> Option<PathBuf> {
    std::env::var_os("HOME").map(|h| PathBuf::from(h).join("Downloads"))
}

fn show_error_dialog(title: &str, message: &str) {
    rfd::MessageDialog::new()
        .set_level(rfd::MessageLevel::Error)
        .set_title(title)
        .set_description(message)
        .set_buttons(rfd::MessageButtons::Ok)
        .show();
}

pub fn run() {
    let sidecar_state = Arc::new(SidecarState::new());
    let state_for_setup = Arc::clone(&sidecar_state);
    let state_for_events = Arc::clone(&sidecar_state);

    let app = tauri::Builder::default()
        .setup(move |app| {
            let app_handle = app.handle().clone();
            let window = WebviewWindowBuilder::new(
                app,
                "main",
                WebviewUrl::App("index.html".into()),
            )
            .title("月末官方账单整理工作台")
            .inner_size(1240.0, 840.0)
            .min_inner_size(920.0, 640.0)
            .center()
            .on_download(|_webview, event| match event {
                DownloadEvent::Requested { url, destination } => {
                    let filename = infer_export_filename(&url, destination);
                    let mut dialog = rfd::FileDialog::new().set_file_name(&filename);
                    if let Some(downloads) = default_downloads_dir() {
                        if downloads.is_dir() {
                            dialog = dialog.set_directory(downloads);
                        }
                    }
                    if let Some(chosen) = dialog.save_file() {
                        *destination = chosen;
                        true
                    } else {
                        false
                    }
                }
                DownloadEvent::Finished { .. } => true,
                _ => true,
            })
            .build()?;

            let state_for_close = Arc::clone(&state_for_setup);
            let app_for_close = app_handle.clone();
            window.on_window_event(move |event| {
                if let WindowEvent::CloseRequested { .. } = event {
                    state_for_close.stop();
                    app_for_close.exit(0);
                }
            });

            let port = match pick_free_port() {
                Ok(p) => p,
                Err(err) => {
                    show_error_dialog("月末账单工作台启动失败", &err);
                    app_handle.exit(1);
                    return Ok(());
                }
            };
            let db_path = match resolve_db_path(&app_handle) {
                Ok(p) => p,
                Err(err) => {
                    show_error_dialog("月末账单工作台启动失败", &err);
                    app_handle.exit(1);
                    return Ok(());
                }
            };
            let sidecar_bin = match resolve_sidecar_path(&app_handle) {
                Ok(p) => p,
                Err(err) => {
                    show_error_dialog("月末账单工作台启动失败", &err);
                    app_handle.exit(1);
                    return Ok(());
                }
            };

            let child = match Command::new(&sidecar_bin)
                .args(["--host", HOST, "--port", &port.to_string()])
                .env("WORKBENCH_DB", &db_path)
                .env("PYTHONUNBUFFERED", "1")
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .process_group(0)
                .spawn()
            {
                Ok(c) => c,
                Err(err) => {
                    show_error_dialog(
                        "月末账单工作台启动失败",
                        &format!("无法启动后端服务：{err}"),
                    );
                    app_handle.exit(1);
                    return Ok(());
                }
            };

            if let Ok(mut guard) = state_for_setup.child.lock() {
                *guard = Some(child);
            }

            let state_for_thread = Arc::clone(&state_for_setup);
            let window_for_thread = window.clone();
            let app_for_thread = app_handle.clone();
            std::thread::spawn(move || {
                let deadline = Instant::now() + Duration::from_secs(20);
                while Instant::now() < deadline {
                    if state_for_thread.shutting_down.load(Ordering::SeqCst) {
                        return;
                    }
                    let exited_early = state_for_thread
                        .child
                        .lock()
                        .ok()
                        .and_then(|mut g| g.as_mut().and_then(|c| c.try_wait().ok().flatten()));
                    if let Some(status) = exited_early {
                        if !state_for_thread.shutting_down.load(Ordering::SeqCst) {
                            show_error_dialog(
                                "月末账单工作台启动失败",
                                &format!("后端服务提前退出（状态：{status}）。"),
                            );
                            app_for_thread.exit(1);
                        }
                        return;
                    }
                    if is_server_healthy(port) {
                        state_for_thread.ready.store(true, Ordering::SeqCst);
                        if let Ok(url) = format!("http://{HOST}:{port}/").parse() {
                            let _ = window_for_thread.navigate(url);
                        }
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(25));
                }

                if !state_for_thread.ready.load(Ordering::SeqCst) {
                    if !state_for_thread.shutting_down.load(Ordering::SeqCst) {
                        state_for_thread.stop();
                        show_error_dialog(
                            "月末账单工作台启动超时",
                            &format!("20 秒内未能连上本机服务 http://{HOST}:{port}。"),
                        );
                        app_for_thread.exit(1);
                    }
                    return;
                }

                // Watch sidecar: if the backend exits on its own, close the Mac app cleanly.
                loop {
                    if state_for_thread.shutting_down.load(Ordering::SeqCst) {
                        return;
                    }
                    let exited = state_for_thread
                        .child
                        .lock()
                        .ok()
                        .and_then(|mut g| g.as_mut().and_then(|c| c.try_wait().ok().flatten()));
                    if exited.is_some() {
                        if !state_for_thread.shutting_down.load(Ordering::SeqCst) {
                            let app_for_main = app_for_thread.clone();
                            let _ = app_for_thread.run_on_main_thread(move || {
                                app_for_main.exit(0);
                            });
                            std::thread::sleep(Duration::from_millis(800));
                            std::process::exit(0);
                        }
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(250));
                }
            });

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(move |_app_handle, event| match event {
        RunEvent::ExitRequested { .. } | RunEvent::Exit => {
            state_for_events.stop();
        }
        _ => {}
    });
}
