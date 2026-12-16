//! Read-only snapshot. Never enable child sessions or take over a running one.

use serde::Serialize;
use windows::Win32::Foundation::{ERROR_NOT_FOUND, ERROR_SUCCESS, GetLastError, SetLastError};
use windows::Win32::System::RemoteDesktop::{
    ProcessIdToSessionId, WTS_SESSION_INFOW, WTSActive, WTSEnumerateSessionsW, WTSFreeMemory,
    WTSGetActiveConsoleSessionId, WTSGetChildSessionId, WTSIsChildSessionsEnabled, WTSListen,
};
use windows::Win32::System::Threading::GetCurrentProcessId;
use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_REMOTESESSION};
use windows::core::BOOL;

#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
enum Child {
    Absent,
    Present { session_id: u32 },
    InvalidId { session_id: u32 },
    NotFound { win32_error: u32 },
    QueryFailed { win32_error: u32 },
}

#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
enum CrossCheck {
    NotAttempted,
    NoOtherVisibleUnconfirmed,
    OtherSession,
    ConsoleUnconfirmed,
    Failed { hresult: i32 },
}

fn classify_sessions(console: u32, rows: &[WTS_SESSION_INFOW]) -> CrossCheck {
    let mut seen = false;
    for row in rows {
        if row.SessionId == console {
            if seen || row.State != WTSActive {
                return CrossCheck::ConsoleUnconfirmed;
            }
            seen = true;
        } else if row.SessionId != 0 && row.State != WTSListen {
            // Disconnected sessions can still own applications. Never attach to them.
            return CrossCheck::OtherSession;
        }
    }
    if seen {
        CrossCheck::NoOtherVisibleUnconfirmed
    } else {
        CrossCheck::ConsoleUnconfirmed
    }
}

fn visible_sessions(console: u32) -> CrossCheck {
    let mut rows = std::ptr::null_mut();
    let mut count = 0;
    // SAFETY: WTS owns a successful result of count entries. Only inspect IDs and
    // states in that buffer and free it before returning the aggregate result.
    unsafe {
        if let Err(error) = WTSEnumerateSessionsW(None, 0, 1, &mut rows, &mut count) {
            return CrossCheck::Failed {
                hresult: error.code().0,
            };
        }
        if rows.is_null() {
            return CrossCheck::ConsoleUnconfirmed;
        }
        let result = classify_sessions(console, std::slice::from_raw_parts(rows, count as usize));
        WTSFreeMemory(rows.cast());
        result
    }
}

#[derive(Debug, Serialize)]
pub struct Environment {
    child_sessions_enabled: Option<bool>,
    enablement_error: Option<u32>,
    process_session_id: Option<u32>,
    process_session_hresult: Option<i32>,
    console_session_id: u32,
    remote_session: bool,
    local_console: bool,
    child: Child,
    cross_check: CrossCheck,
}

impl Environment {
    fn from_queries(
        enabled: Result<bool, u32>,
        process: Result<u32, i32>,
        console: u32,
        remote: bool,
        child: Result<u32, u32>,
    ) -> Self {
        let local_console =
            !remote && console != 0 && console != u32::MAX && process == Ok(console);
        let child = match child {
            // The documented "no child" sentinel is meaningful only on success.
            Ok(u32::MAX) => Child::Absent,
            Ok(id) if id == 0 || process == Ok(id) || console == id => {
                Child::InvalidId { session_id: id }
            }
            Ok(session_id) => Child::Present { session_id },
            Err(win32_error) if win32_error == ERROR_NOT_FOUND.0 => Child::NotFound { win32_error },
            Err(win32_error) => Child::QueryFailed { win32_error },
        };
        Self {
            child_sessions_enabled: enabled.ok(),
            enablement_error: enabled.err(),
            process_session_id: process.ok(),
            process_session_hresult: process.err(),
            console_session_id: console,
            remote_session: remote,
            local_console,
            child,
            cross_check: CrossCheck::NotAttempted,
        }
    }

    fn cross_check(mut self, output: u32, enumerate: impl FnOnce(u32) -> CrossCheck) -> Self {
        // Observed on Windows 11: FALSE + ERROR_NOT_FOUND plus a written -1.
        // This is NOT documented success. Only an independent local enumeration
        // can permit an explicit trial, and only among sessions visible to us.
        if self.local_enabled()
            && matches!(self.child, Child::NotFound { .. })
            && output == u32::MAX
        {
            self.cross_check = enumerate(self.console_session_id);
        }
        self
    }

    pub fn local_enabled(&self) -> bool {
        self.local_console && self.child_sessions_enabled == Some(true)
    }

    pub fn same_console(&self, other: &Self) -> bool {
        self.local_enabled()
            && other.local_enabled()
            && self.console_session_id == other.console_session_id
    }

    pub fn child_id(&self) -> Option<u32> {
        match self.child {
            Child::Present { session_id } => Some(session_id),
            _ => None,
        }
    }

    pub fn allows_trial(&self) -> bool {
        self.local_enabled()
            && (self.child == Child::Absent
                || (matches!(self.child, Child::NotFound { .. })
                    && self.cross_check == CrossCheck::NoOtherVisibleUnconfirmed))
    }
}

pub fn inspect() -> Environment {
    // SAFETY: all output pointers reference local, writable values for the duration
    // of the call. A failed WTS output is never used as a session ID. These APIs
    // do not promise to set LastError, so clear stale thread errors first.
    unsafe {
        let mut enabled = BOOL::default();
        SetLastError(ERROR_SUCCESS);
        let enabled = if WTSIsChildSessionsEnabled(&mut enabled).as_bool() {
            Ok(enabled.as_bool())
        } else {
            Err(GetLastError().0)
        };
        let mut process = 0;
        let process = ProcessIdToSessionId(GetCurrentProcessId(), &mut process)
            .map(|()| process)
            .map_err(|error| error.code().0);
        let console = WTSGetActiveConsoleSessionId();
        let remote = GetSystemMetrics(SM_REMOTESESSION) != 0;
        let mut output = 0;
        SetLastError(ERROR_SUCCESS);
        let child = if WTSGetChildSessionId(&mut output).as_bool() {
            Ok(output)
        } else {
            Err(GetLastError().0)
        };
        Environment::from_queries(enabled, process, console, remote, child)
            .cross_check(output, visible_sessions)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_successful_absence_is_clear_without_cross_check() {
        let probe = |child| Environment::from_queries(Ok(true), Ok(1), 1, false, child);
        assert!(probe(Ok(u32::MAX)).allows_trial());
        assert_eq!(probe(Ok(2)).child, Child::Present { session_id: 2 });
        assert_eq!(probe(Ok(2)).child_id(), Some(2));
        assert_eq!(probe(Ok(0)).child, Child::InvalidId { session_id: 0 });
        assert_eq!(probe(Ok(1)).child, Child::InvalidId { session_id: 1 });
        assert_eq!(
            probe(Err(1168)).child,
            Child::NotFound { win32_error: 1168 }
        );
        for result in [Ok(2), Ok(0), Ok(1), Err(1168), Err(5), Err(0)] {
            assert!(!probe(result).allows_trial());
        }
    }

    #[test]
    fn only_local_enabled_1168_with_written_sentinel_can_request_enumeration() {
        for (enabled, remote, child, output) in [
            (Ok(false), false, Err(1168), u32::MAX),
            (Err(5), false, Err(1168), u32::MAX),
            (Ok(true), true, Err(1168), u32::MAX),
            (Ok(true), false, Err(1168), 0),
            (Ok(true), false, Err(1168), 2),
            (Ok(true), false, Err(5), u32::MAX),
            (Ok(true), false, Err(0), u32::MAX),
            (Ok(true), false, Ok(2), u32::MAX),
        ] {
            let snapshot = Environment::from_queries(enabled, Ok(1), 1, remote, child)
                .cross_check(output, |_| panic!("unexpected enumeration"));
            assert!(!snapshot.allows_trial());
        }
    }

    #[test]
    fn independent_check_does_not_turn_failed_lookup_into_success() {
        let lookup = || Environment::from_queries(Ok(true), Ok(1), 1, false, Err(1168));
        let snapshot = lookup().cross_check(u32::MAX, |console| {
            assert_eq!(console, 1);
            CrossCheck::NoOtherVisibleUnconfirmed
        });
        assert!(snapshot.allows_trial());
        assert_eq!(snapshot.child_id(), None);
        assert_eq!(snapshot.child, Child::NotFound { win32_error: 1168 });
        for result in [
            CrossCheck::OtherSession,
            CrossCheck::ConsoleUnconfirmed,
            CrossCheck::Failed { hresult: -1 },
        ] {
            assert!(!lookup().cross_check(u32::MAX, |_| result).allows_trial());
        }
    }

    #[test]
    fn other_sessions_even_disconnected_or_missing_console_block_the_trial() {
        use windows::Win32::System::RemoteDesktop::WTSDisconnected;
        let row = |id, state| WTS_SESSION_INFOW {
            SessionId: id,
            State: state,
            ..Default::default()
        };
        let local = row(1, WTSActive);
        assert_eq!(
            classify_sessions(1, &[row(0, WTSDisconnected), local, row(18, WTSListen)]),
            CrossCheck::NoOtherVisibleUnconfirmed
        );
        for state in [WTSActive, WTSDisconnected] {
            assert_eq!(
                classify_sessions(1, &[local, row(9, state)]),
                CrossCheck::OtherSession
            );
        }
        assert_eq!(classify_sessions(1, &[]), CrossCheck::ConsoleUnconfirmed);
        assert_eq!(
            classify_sessions(1, &[row(1, WTSDisconnected)]),
            CrossCheck::ConsoleUnconfirmed
        );
    }

    #[test]
    fn disabled_or_unknown_enablement_blocks_trial() {
        for enabled in [Ok(false), Err(5)] {
            let snapshot = Environment::from_queries(enabled, Ok(1), 1, false, Ok(u32::MAX));
            assert!(!snapshot.allows_trial());
            assert_eq!(snapshot.enablement_error, enabled.err());
        }
    }

    #[test]
    fn requires_a_nonzero_local_active_console() {
        for (process, console, remote) in [
            (Ok(1), 1, true),
            (Ok(1), 2, false),
            (Err(-1), 1, false),
            (Ok(0), 0, false),
            (Ok(u32::MAX), u32::MAX, false),
        ] {
            let snapshot =
                Environment::from_queries(Ok(true), process, console, remote, Ok(u32::MAX));
            assert!(!snapshot.local_console);
            assert!(!snapshot.allows_trial());
        }
    }

    #[test]
    fn switching_console_or_losing_enablement_invalidates_observation() {
        let before = Environment::from_queries(Ok(true), Ok(1), 1, false, Ok(u32::MAX));
        for (session, enabled, remote, valid) in [
            (1, true, false, true),
            (2, true, false, false),
            (1, false, false, false),
            (1, true, true, false),
        ] {
            let after = Environment::from_queries(Ok(enabled), Ok(session), session, remote, Ok(3));
            assert_eq!(before.same_console(&after), valid);
        }
    }
}
