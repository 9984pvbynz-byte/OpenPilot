fn main() {
    // Minimal 1x1 BGRA icon required by the Windows resource compiler.
    let mut icon = vec![
        0, 0, 1, 0, 1, 0, 1, 1, 0, 0, 1, 0, 32, 0, 48, 0, 0, 0, 22, 0, 0, 0,
    ];
    icon.extend([40, 0, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0, 1, 0, 32, 0]);
    icon.resize(70, 0);
    std::fs::create_dir_all("target").unwrap();
    std::fs::write("target/probe.ico", icon).unwrap();
    tauri_build::build()
}
