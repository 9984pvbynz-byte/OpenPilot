//! A deterministic decision kernel. No task data, I/O, thread or grant ownership.
//! The host checks the task version and exact grant again before committing effects.

use serde::Deserialize;
use std::ffi::{CStr, c_char};

#[derive(Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
enum Status {
    Created,
    Understanding,
    Analyzing,
    Planning,
    AwaitingConfirmation,
    Executing,
    Verifying,
    Completed,
    Failed,
    Unknown,
    Paused,
    Cancelled,
}

#[derive(Deserialize)]
#[serde(rename_all = "UPPERCASE")]
enum Step {
    Prepared,
    Executing,
    Succeeded,
    Failed,
    Unknown,
    Cancelled,
}

#[derive(Deserialize)]
#[serde(rename_all = "UPPERCASE")]
enum Grant {
    Granted,
    Pending,
    Consumed,
    Revoked,
    Expired,
    Denied,
}

#[derive(Deserialize)]
#[serde(rename_all = "UPPERCASE")]
enum Readback {
    Verified,
    Failed,
    Unknown,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Action {
    Pause,
    Cancel,
    Resume,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Turn {
        auto: bool,
        status: Status,
        active: bool,
        recovery_required: bool,
        step: Option<Step>,
        grant: Option<Grant>,
        condition: bool,
        checkpoint: bool,
    },
    Control {
        action: Action,
        status: Status,
        auto: bool,
        recovery_required: bool,
        executing: bool,
        verifying: bool,
        reading: bool,
        step: Option<Step>,
        granted: bool,
        verified: bool,
    },
    Verify {
        state: Readback,
        continuing: bool,
        recovering: bool,
        pause: bool,
        cancel: bool,
    },
}

impl Request {
    fn decide(self) -> &'static CStr {
        use Status::*;
        match self {
            Self::Turn {
                auto,
                status,
                active,
                recovery_required,
                step,
                grant,
                condition,
                checkpoint,
            } => {
                if !auto
                    || active
                    || recovery_required
                    || !matches!(status, Planning | AwaitingConfirmation | Verifying)
                {
                    return c"WAIT";
                }
                match step {
                    Some(Step::Prepared) => match grant {
                        Some(Grant::Granted) if !matches!(status, Verifying) => c"EXECUTE",
                        Some(Grant::Pending) => c"WAIT",
                        _ => c"FAIL",
                    },
                    _ if matches!(status, AwaitingConfirmation) => c"FAIL",
                    Some(_) if condition && matches!(status, Verifying) => c"VERIFY",
                    None | Some(Step::Succeeded) => c"PLAN",
                    Some(Step::Unknown) if checkpoint => c"PLAN",
                    _ => c"FAIL",
                }
            }
            Self::Control {
                action,
                status,
                auto,
                recovery_required,
                executing,
                verifying,
                reading,
                step,
                granted,
                verified,
            } => {
                if matches!(status, Completed | Failed | Cancelled) {
                    return c"TASK_TERMINAL";
                }
                match action {
                    Action::Resume => {
                        if !matches!(status, Paused) || recovery_required || executing || verifying
                        {
                            return c"RECOVERY_REQUIRED";
                        }
                        match step {
                            Some(Step::Prepared) if !granted => c"AWAITING_CONFIRMATION",
                            Some(Step::Prepared) | None => c"PLANNING",
                            Some(Step::Succeeded) => c"VERIFYING",
                            Some(_) if verified => c"VERIFYING",
                            _ => c"PLANNING",
                        }
                    }
                    Action::Pause if matches!(status, Unknown) || recovery_required => {
                        c"RECOVERY_REQUIRED"
                    }
                    Action::Pause if auto && verifying => c"DEFER_PAUSE",
                    // Only an automatic read may safely finish while the task is paused.
                    _ if executing && !(auto && reading) => c"UNKNOWN",
                    Action::Pause => c"PAUSED",
                    Action::Cancel => c"CANCELLED",
                }
            }
            Self::Verify {
                state,
                continuing,
                recovering,
                pause,
                cancel,
            } => match state {
                Readback::Failed => c"FAILED",
                Readback::Unknown => c"UNKNOWN",
                Readback::Verified if cancel => c"CANCELLED",
                Readback::Verified if pause || (continuing && recovering) => c"PAUSED",
                Readback::Verified if continuing => c"PLANNING",
                Readback::Verified => c"COMPLETED",
            },
        }
    }
}

fn decode(input: &[u8]) -> &'static CStr {
    serde_json::from_slice::<Request>(input)
        .map(Request::decide)
        .unwrap_or(c"INVALID")
}

/// No ownership transfer: the result is a static string, including on errors.
///
/// # Safety
/// The caller must keep `len` readable, immutable bytes alive at `data` for this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn openpilot_decide_v1(data: *const u8, len: usize) -> *const c_char {
    if data.is_null() || len == 0 || len > 1024 {
        return c"INVALID".as_ptr();
    }
    // SAFETY: the only caller binds a Python bytes object and passes its exact length.
    let bytes = unsafe { std::slice::from_raw_parts(data, len) };
    std::panic::catch_unwind(|| decode(bytes))
        .unwrap_or(c"INVALID")
        .as_ptr()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    fn call(request: &Value) -> &'static CStr {
        let bytes = serde_json::to_vec(request).unwrap();
        // SAFETY: the input is live through the call; the result is static.
        unsafe { CStr::from_ptr(openpilot_decide_v1(bytes.as_ptr(), bytes.len())) }
    }

    #[test]
    fn ffi_rejects_invalid_buffers_and_requests() {
        let bytes = [b' '; 1025];
        for (ptr, len) in [
            (std::ptr::null(), 1),
            (bytes.as_ptr(), 0),
            (bytes.as_ptr(), bytes.len()),
        ] {
            // SAFETY: null is a rejected sentinel; other inputs point into bytes.
            let reply = unsafe { CStr::from_ptr(openpilot_decide_v1(ptr, len)) };
            assert_eq!(reply, c"INVALID");
        }
        for input in [
            b"{".as_slice(),
            br#"{"op":"execute"}"#,
            br#"{"op":"turn"}"#,
            &[0xff],
        ] {
            assert_eq!(decode(input), c"INVALID");
        }
    }

    #[test]
    fn prepared_steps_need_a_live_grant_and_an_idle_task() {
        let mut req = json!({"op":"turn","auto":true,"status":"PLANNING","active":false,
            "recovery_required":false,"step":"PREPARED","grant":"PENDING","condition":true,"checkpoint":false});
        assert_eq!(call(&req), c"WAIT");
        req["grant"] = json!("CONSUMED");
        assert_eq!(call(&req), c"FAIL");
        req["grant"] = json!("GRANTED");
        assert_eq!(call(&req), c"EXECUTE");
        req["active"] = json!(true);
        assert_eq!(call(&req), c"WAIT");
        req["extra"] = json!("unexpected");
        assert_eq!(call(&req), c"INVALID");
    }

    #[test]
    fn uncertain_write_cannot_replay() {
        let mut req = json!({"op":"turn","auto":true,"status":"PLANNING","active":false,
            "recovery_required":true,"step":"UNKNOWN","grant":"GRANTED","condition":true,"checkpoint":false});
        assert_eq!(call(&req), c"WAIT");
        req["recovery_required"] = json!(false);
        assert_eq!(call(&req), c"FAIL");
        req["checkpoint"] = json!(true);
        assert_eq!(call(&req), c"PLAN");
    }

    #[test]
    fn interrupting_a_write_or_read_has_different_consequences() {
        let mut req = json!({"op":"control","auto":true,"action":"pause","status":"EXECUTING",
            "executing":true,"verifying":false,"reading":false,"step":"EXECUTING",
            "granted":false,"verified":false,"recovery_required":false});
        assert_eq!(call(&req), c"UNKNOWN");
        req["reading"] = json!(true);
        assert_eq!(call(&req), c"PAUSED");
        req["action"] = json!("resume");
        req["status"] = json!("PAUSED");
        assert_eq!(call(&req), c"RECOVERY_REQUIRED");
    }

    #[test]
    fn recovery_never_starts_another_write_or_hides_a_mismatch() {
        let mut req = json!({"op":"verify","state":"VERIFIED","continuing":true,
            "recovering":true,"pause":false,"cancel":false});
        assert_eq!(call(&req), c"PAUSED");
        req["pause"] = json!(true);
        req["state"] = json!("FAILED");
        assert_eq!(call(&req), c"FAILED");
        req["state"] = json!("UNKNOWN");
        assert_eq!(call(&req), c"UNKNOWN");
    }
}
