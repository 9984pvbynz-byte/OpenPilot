#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

use std::path::PathBuf;
use tauri::{WebviewUrl, WebviewWindowBuilder};

fn main() {
    let profile = PathBuf::from(std::env::args_os().nth(1).expect("isolated profile"));
    tauri::Builder::default()
        .setup(move |app| {
            WebviewWindowBuilder::new(app, "probe", WebviewUrl::App("index.html".into()))
                .inner_size(1100.0, 760.0)
                .visible(false)
                .focused(false)
                .focusable(false)
                .data_directory(profile)
                .initialization_script(include_str!("../ready.js"))
                .on_document_title_changed(|_, title| {
                    if title == "OpenPilot:ready" {
                        println!("READY");
                    }
                })
                .build()?;
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                let _ = std::io::stdin().read_line(&mut String::new());
                handle.exit(0);
            });
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("shell benchmark failed");
}
