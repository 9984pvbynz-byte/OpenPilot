//! One ATL container in a dedicated, single-use STA process. No HTML or script site.
use std::ffi::c_void;
use std::ptr::null_mut;
use windows::Win32::Foundation::{
    CloseHandle, ERROR_ALREADY_EXISTS, GetLastError, HANDLE, HWND, LPARAM, LRESULT, RECT, WPARAM,
};
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance, IDispatch};
use windows::Win32::System::LibraryLoader::{
    GetModuleHandleW, GetProcAddress, LOAD_LIBRARY_SEARCH_SYSTEM32, LoadLibraryExW,
};
use windows::Win32::System::Ole::{OleInitialize, OleUninitialize};
use windows::Win32::System::Threading::CreateMutexW;
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::{GUID, HRESULT, IUnknown, Interface, s, w};

use crate::{Check, stage};

// MsRdpClient10NotSafeForScripting. Only our native client can access it.
const CLIENT: GUID = GUID::from_u128(0xa0c63c30_f08d_4ab4_907c_34905d770c7d);
type Attach = unsafe extern "system" fn(*mut c_void, HWND, *mut *mut c_void) -> HRESULT;

pub struct TrialLock(HANDLE);
impl TrialLock {
    pub fn acquire() -> Check<Self> {
        // Local namespace: at most one OpenPilot trial per parent session.
        unsafe {
            let handle = CreateMutexW(None, false, w!("Local\\OpenPilot.SessionHost.Trial.v1"));
            let exists = GetLastError() == ERROR_ALREADY_EXISTS;
            let lock = Self(stage("trial lock", handle)?);
            if exists {
                return Err("another trial is running".into());
            }
            Ok(lock)
        }
    }
}
impl Drop for TrialLock {
    fn drop(&mut self) {
        unsafe {
            let _ = CloseHandle(self.0);
        }
    }
}

unsafe extern "system" fn frame_proc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    // Keep the site alive until the owner has requested disconnect.
    if msg == WM_CLOSE {
        unsafe { PostQuitMessage(0) };
        return LRESULT(0);
    }
    unsafe { DefWindowProcW(hwnd, msg, wp, lp) }
}

struct Apartment;
impl Apartment {
    pub fn enter() -> Check<Self> {
        stage("OleInitialize", unsafe { OleInitialize(None) })?;
        Ok(Self)
    }
}
impl Drop for Apartment {
    fn drop(&mut self) {
        unsafe { OleUninitialize() }
    }
}

struct Frame(HWND);
impl Drop for Frame {
    fn drop(&mut self) {
        // Also tears down the dedicated child HWND subclassed by ATL.
        unsafe {
            if IsWindow(Some(self.0)).as_bool() {
                let _ = DestroyWindow(self.0);
            }
        }
    }
}

pub struct Host {
    pub control: IDispatch,
    _site: IUnknown,
    child: HWND,
    frame: Frame,
    // Drop the apartment only after releasing COM references and the frame.
    _sta: Apartment,
}

impl Host {
    pub fn hidden() -> Check<Self> {
        let sta = Apartment::enter()?;
        // Keep system ATL loaded until process exit: it registers window procedures.
        unsafe {
            let dll = stage(
                "atl.dll",
                LoadLibraryExW(w!("atl.dll"), None, LOAD_LIBRARY_SEARCH_SYSTEM32),
            )?;
            let address = GetProcAddress(dll, s!("AtlAxAttachControl"))
                .ok_or("AtlAxAttachControl missing")?;
            // SAFETY: AtlAxAttachControl(IUnknown*, HWND, IUnknown**) in system ATL.
            let attach =
                std::mem::transmute::<unsafe extern "system" fn() -> isize, Attach>(address);
            let class = WNDCLASSW {
                lpszClassName: w!("OpenPilot.SessionPreview"),
                hInstance: stage("module handle", GetModuleHandleW(None))?.into(),
                lpfnWndProc: Some(frame_proc),
                hCursor: stage("cursor", LoadCursorW(None, IDC_ARROW))?,
                ..Default::default()
            };
            if RegisterClassW(&class) == 0 {
                return Err("cannot register preview frame".into());
            }
            let frame = Frame(stage(
                "create frame",
                CreateWindowExW(
                    WS_EX_NOACTIVATE,
                    class.lpszClassName,
                    w!("OpenPilot · 子会话预览（只读，30 秒后断开）"),
                    (WS_OVERLAPPEDWINDOW & !(WS_MAXIMIZEBOX | WS_THICKFRAME)) | WS_CLIPCHILDREN,
                    CW_USEDEFAULT,
                    CW_USEDEFAULT,
                    1024,
                    768,
                    None,
                    None,
                    Some(class.hInstance),
                    None,
                ),
            )?);
            let mut rect = RECT::default();
            stage("frame bounds", GetClientRect(frame.0, &mut rect))?;
            let child = stage(
                "create site",
                CreateWindowExW(
                    WINDOW_EX_STYLE::default(),
                    w!("STATIC"),
                    w!(""),
                    WS_CHILD | WS_VISIBLE | WS_DISABLED,
                    0,
                    0,
                    rect.right,
                    rect.bottom,
                    Some(frame.0),
                    None,
                    None,
                    None,
                ),
            )?;
            let control: IDispatch = stage(
                "MsRdpClient10",
                CoCreateInstance(&CLIENT, None, CLSCTX_INPROC_SERVER),
            )?;
            let mut site = null_mut();
            stage(
                "attach RDP",
                attach(control.as_raw(), child, &mut site).ok(),
            )?;
            if site.is_null() {
                return Err("ATL returned no container".into());
            }
            let host = Self {
                control,
                _site: IUnknown::from_raw(site),
                child,
                frame,
                _sta: sta,
            };
            host.check_hidden()?;
            Ok(host)
        }
    }

    pub fn check_hidden(&self) -> Check<()> {
        unsafe {
            if IsWindowVisible(self.frame.0).as_bool() || IsWindowVisible(self.child).as_bool() {
                return Err("unexpected visible host".into());
            }
            if GetWindowLongW(self.child, GWL_STYLE) as u32 & WS_DISABLED.0 == 0 {
                return Err("preview input not disabled".into());
            }
        }
        Ok(())
    }

    pub fn preview(&self) -> Check<()> {
        self.check_hidden()?;
        unsafe {
            let _ = ShowWindow(self.frame.0, SW_SHOWNOACTIVATE);
            if !IsWindowVisible(self.frame.0).as_bool() {
                return Err("preview not visible".into());
            }
        }
        Ok(())
    }

    pub fn pump(&self) -> bool {
        let mut message = MSG::default();
        // Even a busy queue must return to the deadline and identity checks.
        unsafe {
            for _ in 0..64 {
                if !PeekMessageW(&mut message, None, 0, 0, PM_REMOVE).as_bool() {
                    break;
                }
                if message.message == WM_QUIT {
                    return false;
                }
                let _ = TranslateMessage(&message);
                DispatchMessageW(&message);
            }
            IsWindow(Some(self.frame.0)).as_bool()
        }
    }
}
