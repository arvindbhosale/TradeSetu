// App updates on desktop.
//
// The app never updates on its own schedule: a check only finds something after a release is
// published (Actions > Desktop app > Run workflow). That release's workflow signs the installers and
// writes latest.json to the fixed `desktop-updates` release, which `plugins.updater.endpoints` in
// tauri.conf.json points at. The updater refuses any file whose signature does not match the public
// key in tauri.conf.json, and (requireSignedVersion) any file signed for another version.
//
// The bundled desk backend is part of the install, so it is stopped before the installer replaces
// it. Settings, keys, paper book and algos live in ~/.tradingagents/desk and the app config folder,
// outside the install, so updates keep them.

use std::{sync::Mutex, time::Duration};

use serde::Serialize;
use tauri::{async_runtime::JoinHandle, AppHandle, Emitter, Manager, Url};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind, MessageDialogResult};
use tauri_plugin_opener::OpenerExt;
use tauri_plugin_updater::{Error as UpdaterError, Update, UpdaterExt};

use crate::{app_start_url, read_config, stop_backend, write_config};

/// Wait after start before the automatic check, so it never slows the desk's own start.
const FIRST_CHECK_DELAY: Duration = Duration::from_secs(10);

const UPDATE_NOW: &str = "Update now";
const ON_CLOSE: &str = "When I close the app";
const LATER: &str = "Later";

#[derive(Default)]
pub struct UpdateState {
    /// The update the last check found, for "Update now" on the start screen.
    found: Mutex<Option<Update>>,
    /// Downloaded and checked, waiting to be installed when the app closes.
    on_close: Mutex<Option<(Update, Vec<u8>)>>,
    /// The download started by "Update now", so Cancel can stop it.
    download: Mutex<Option<JoinHandle<()>>>,
}

#[derive(Serialize, Clone)]
pub struct UpdateView {
    version: String,
    current: String,
    notes: String,
    date: String,
}

impl UpdateView {
    fn of(update: &Update) -> Self {
        UpdateView {
            version: update.version.clone(),
            current: update.current_version.clone(),
            notes: update.body.clone().unwrap_or_default().trim().to_string(),
            date: update.date.map(|d| d.date().to_string()).unwrap_or_default(),
        }
    }
}

#[derive(Serialize, Clone)]
struct Progress {
    done: u64,
    total: Option<u64>,
}

/// True when this build has an update source (`plugins.updater` in tauri.conf.json).
pub fn enabled(app: &AppHandle) -> bool {
    app.config().plugins.0.contains_key("updater")
}

/// The releases page that `plugins.updater.endpoints` points at, for installs that cannot update themselves.
pub fn releases_page(app: &AppHandle) -> Option<String> {
    let endpoint = app.config().plugins.0.get("updater")?.get("endpoints")?.get(0)?.as_str()?;
    let url = Url::parse(endpoint).ok()?;
    if url.host_str() != Some("github.com") {
        return None;
    }
    let mut parts = url.path_segments()?;
    let (owner, repo) = (parts.next()?, parts.next()?);
    Some(format!("https://github.com/{owner}/{repo}/releases"))
}

/// Weekday 09:00 to 15:40 in India: the window in which a restart would interrupt algos.
fn market_hours_now() -> bool {
    let Ok(now) = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH) else { return false };
    let ist = now.as_secs() + 5 * 3600 + 30 * 60;
    let weekday = (ist / 86_400 + 4) % 7; // 1970-01-01 was a Thursday; 0 = Sunday
    let minute = (ist % 86_400) / 60;
    (1..=5).contains(&weekday) && (9 * 60..15 * 60 + 40).contains(&minute)
}

fn readable(err: UpdaterError, app: &AppHandle) -> String {
    match err {
        UpdaterError::TargetNotFound(_) | UpdaterError::TargetsNotFound(_) => {
            let page = releases_page(app).unwrap_or_default();
            format!("This kind of install cannot update itself. Download the new version from {page}")
        }
        UpdaterError::ReleaseNotFound => "No update information has been published yet.".into(),
        other => format!("Could not check for updates: {other}"),
    }
}

/// `restart`: false when installing as the app closes, so Windows does not reopen it.
fn checker(app: &AppHandle, restart: bool) -> Result<tauri_plugin_updater::Updater, String> {
    let handle = app.clone();
    app.updater_builder()
        .restart_after_install(restart)
        // Windows leaves the app through process::exit right after starting the installer.
        .on_before_exit(move || stop_backend(&handle))
        .timeout(Duration::from_secs(30))
        .build()
        .map_err(|e| e.to_string())
}

async fn find(app: &AppHandle, restart: bool) -> Result<Option<Update>, String> {
    checker(app, restart)?.check().await.map_err(|e| readable(e, app))
}

#[tauri::command]
pub async fn check_update(app: AppHandle) -> Result<Option<UpdateView>, String> {
    if !enabled(&app) {
        return Err("Updates are not available in this build.".into());
    }
    let update = find(&app, true).await?;
    let view = update.as_ref().map(UpdateView::of);
    *app.state::<UpdateState>().found.lock().unwrap() = update;
    Ok(view)
}

/// Downloads, checks the signature, stops the desk and installs. Reopens the app when done.
#[tauri::command]
pub async fn install_update(app: AppHandle) -> Result<(), String> {
    if !enabled(&app) {
        return Err("Updates are not available in this build.".into());
    }
    let found = app.state::<UpdateState>().found.lock().unwrap().take();
    let update = match found {
        Some(update) => update,
        None => find(&app, true).await?.ok_or("You already have the latest version.")?,
    };

    let (tx, rx) = tokio::sync::oneshot::channel::<Result<Vec<u8>, String>>();
    let emitter = app.clone();
    let job = update.clone();
    let task = tauri::async_runtime::spawn(async move {
        let mut done: u64 = 0;
        let result = job
            .download(
                |chunk, total| {
                    done += chunk as u64;
                    let _ = emitter.emit_to("main", "update-progress", Progress { done, total });
                },
                || {},
            )
            .await
            .map_err(|e| format!("The download failed: {e}"));
        let _ = tx.send(result);
    });
    *app.state::<UpdateState>().download.lock().unwrap() = Some(task);
    let bytes = match rx.await {
        Ok(result) => result?,
        Err(_) => return Err("The update was cancelled.".into()),
    };
    app.state::<UpdateState>().download.lock().unwrap().take();

    // Checked before anything stops, so a bad file leaves the desk running.
    update.verify(&bytes).map_err(|e| format!("The downloaded file failed its signature check: {e}"))?;
    let _ = app.emit_to("main", "update-installing", ());
    stop_backend(&app);
    update.install(&bytes).map_err(|e| format!("Could not install the update: {e}"))?;
    app.restart();
}

#[tauri::command]
pub fn cancel_update(app: AppHandle) {
    if let Some(task) = app.state::<UpdateState>().download.lock().unwrap().take() {
        task.abort();
    }
}

#[tauri::command]
pub fn skip_update(app: AppHandle, version: String) -> Result<(), String> {
    let mut config = read_config(&app);
    config.skipped_version = version;
    write_config(&app, &config)
}

#[tauri::command]
pub fn open_releases(app: AppHandle) {
    if let Some(page) = releases_page(&app) {
        let _ = app.opener().open_url(page, None::<&str>);
    }
}

/// Downloads now and installs when the app closes (see `install_on_exit`).
fn prepare_on_close(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let Ok(Some(update)) = find(&app, false).await else { return };
        if update.version == read_config(&app).skipped_version {
            return;
        }
        let Ok(bytes) = update.download(|_, _| {}, || {}).await else { return };
        if update.verify(&bytes).is_ok() {
            *app.state::<UpdateState>().on_close.lock().unwrap() = Some((update, bytes));
        }
    });
}

/// Called as the app exits. The desk backend is already stopped.
pub fn install_on_exit(app: &AppHandle) {
    let ready = app.try_state::<UpdateState>().and_then(|s| s.on_close.lock().unwrap().take());
    if let Some((update, bytes)) = ready {
        let _ = update.install(&bytes);
    }
}

fn show_start_screen(app: &AppHandle, fragment: &str) {
    if let Some(window) = app.get_webview_window("main") {
        let mut url = app_start_url();
        url.set_fragment(Some(fragment));
        let _ = window.navigate(url);
        let _ = window.set_focus();
    }
}

fn ask(app: &AppHandle, view: UpdateView) {
    let mut text = format!(
        "You have {}. Your settings, API keys, paper book, algos and journal stay as they are.",
        view.current
    );
    if !view.notes.is_empty() {
        text.push_str(&format!("\n\nWhat is new:\n{}", view.notes));
    }
    if market_hours_now() {
        text.push_str(
            "\n\nThe market is open. Updating restarts the app for about 30 seconds. \
             Algos pause until it is back, and open positions stay with your broker.",
        );
    }
    let handle = app.clone();
    let mut dialog = app
        .dialog()
        .message(text)
        .title(format!("{} {} is available", app.package_info().name, view.version))
        .kind(MessageDialogKind::Info)
        .buttons(MessageDialogButtons::YesNoCancelCustom(UPDATE_NOW.into(), ON_CLOSE.into(), LATER.into()));
    if let Some(window) = app.get_webview_window("main") {
        dialog = dialog.parent(&window);
    }
    dialog.show_with_result(move |choice| match choice {
        MessageDialogResult::Custom(label) if label == UPDATE_NOW => show_start_screen(&handle, "update"),
        MessageDialogResult::Yes => show_start_screen(&handle, "update"),
        MessageDialogResult::Custom(label) if label == ON_CLOSE => prepare_on_close(handle),
        MessageDialogResult::No => prepare_on_close(handle),
        _ => {}
    });
}

/// Desk menu > Check for updates…: always answers, even when there is nothing new.
pub fn check_from_menu(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        match find(&app, true).await {
            Ok(Some(update)) => {
                let view = UpdateView::of(&update);
                *app.state::<UpdateState>().found.lock().unwrap() = Some(update);
                ask(&app, view);
            }
            Ok(None) => {
                let version = app.package_info().version.to_string();
                app.dialog()
                    .message(format!("You have the latest version ({version})."))
                    .title(format!("{} is up to date", app.package_info().name))
                    .show(|_| {});
            }
            Err(err) => {
                app.dialog().message(err).title("Updates").kind(MessageDialogKind::Warning).show(|_| {});
            }
        }
    });
}

/// The check at start, when Updates > "Check for updates when the app starts" is on.
pub fn check_at_start(app: &AppHandle) {
    if !enabled(app) || !read_config(app).update_check {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(FIRST_CHECK_DELAY).await;
        let config = read_config(&app);
        if config.update_install == "on_close" {
            prepare_on_close(app);
            return;
        }
        let Ok(Some(update)) = find(&app, true).await else { return };
        if update.version == config.skipped_version {
            return;
        }
        let view = UpdateView::of(&update);
        *app.state::<UpdateState>().found.lock().unwrap() = Some(update);
        ask(&app, view);
    });
}
