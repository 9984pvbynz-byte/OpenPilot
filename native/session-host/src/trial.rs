//! Opt-in, fixed loopback experiment. A visible frame is not proof of a
//! working desktop, and an observed child ID is not authority to log it off.
use serde::Serialize;
use std::thread::sleep;
use std::time::{Duration, Instant};

use crate::{
    Check,
    environment::{self, Environment},
    host::Host,
    phase, rdp,
};

const START: Duration = Duration::from_secs(25);
const PREVIEW: Duration = Duration::from_secs(30);
const STOP: Duration = Duration::from_secs(5);
const POLL: Duration = Duration::from_millis(50);

#[derive(Default, Serialize)]
pub struct Trial {
    pub connect_attempted: bool,
    pub observed_child: Option<u32>,
    pub preview_shown: bool,
    pub disconnected: bool,
    pub disconnect_error: Option<String>,
}

#[derive(Debug, PartialEq)]
enum Action {
    Wait,
    Show(u32),
    Keep,
}

fn observe(
    candidate: &mut Option<u32>,
    shown: bool,
    connected: i16,
    child: Option<u32>,
) -> Check<Action> {
    // WTS may publish a child while the RDP client is still connecting.
    if candidate.is_some() && *candidate != child {
        return Err("child session changed or disappeared".into());
    }
    *candidate = child;
    match (shown, connected, child) {
        (false, 1, Some(id)) => Ok(Action::Show(id)),
        (false, 1, None) | (false, 2, _) => Ok(Action::Wait),
        (true, 1, Some(_)) => Ok(Action::Keep),
        (false, 0, _) => Err("connection ended without a confirmed child".into()),
        _ => Err("lost child session or connection".into()),
    }
}

impl Trial {
    pub fn run(&mut self, host: &Host, initial: &Environment) -> Check<()> {
        // The trial mutex protects only our own instances. Re-sample after COM
        // setup, without reusing any prior process's probe or session ID.
        phase("pre-connect WTS check");
        let before = environment::inspect();
        if !initial.allows_trial() || !before.allows_trial() || !initial.same_console(&before) {
            return Err("local child trial blocked by session state".into());
        }
        self.connect_attempted = true;
        phase("Connect");
        let result = rdp::connect(&host.control).and_then(|()| {
            eprintln!("Connect returned; awaiting client and WTS confirmation");
            self.monitor(host, &before)
        });
        // Even a failed Connect can have changed client state.
        let cleanup = self.disconnect(
            || {
                phase("disconnect state");
                rdp::connected(&host.control)
            },
            || {
                phase("Disconnect");
                rdp::disconnect(&host.control)
            },
            || {
                phase("disconnect message pump");
                host.pump();
            },
            STOP,
        );
        result.and(cleanup)
    }

    fn monitor(&mut self, host: &Host, before: &Environment) -> Check<()> {
        let start = Instant::now();
        let mut deadline = start + START;
        let mut candidate = None;
        let mut previous = None;
        loop {
            phase("monitor message pump");
            if !host.pump() || Instant::now() >= deadline {
                return if self.preview_shown {
                    Ok(())
                } else {
                    Err("closed or timed out before child confirmation".into())
                };
            }
            phase("Connected");
            let status = rdp::connected(&host.control)?;
            phase("monitor WTS check");
            let current = environment::inspect();
            if !before.same_console(&current) {
                return Err("parent console changed".into());
            }
            let child = current.child_id();
            if previous != Some((status, child)) {
                eprintln!(
                    "{} ms: Connected={status}, child={child:?}",
                    start.elapsed().as_millis()
                );
                previous = Some((status, child));
            }
            match observe(&mut candidate, self.preview_shown, status, child)? {
                Action::Show(id) => {
                    self.observed_child = Some(id);
                    phase("show preview");
                    host.preview()?;
                    self.preview_shown = true;
                    deadline = Instant::now() + PREVIEW;
                }
                Action::Wait | Action::Keep => {}
            }
            phase("monitor wait");
            sleep(POLL);
        }
    }
    fn disconnect(
        &mut self,
        mut read: impl FnMut() -> Check<i16>,
        request: impl FnOnce() -> Check<()>,
        mut pump: impl FnMut(),
        limit: Duration,
    ) -> Check<()> {
        let deadline = Instant::now() + limit;
        let first = read();
        if first == Ok(0) {
            self.disconnected = true;
            return Ok(());
        }
        // Reading state or requesting shutdown can fail independently. Still
        // close our client, and record actual confirmation separately.
        let mut errors = Vec::new();
        errors.extend(first.err());
        errors.extend(request().err());
        while Instant::now() < deadline {
            pump();
            match read() {
                Ok(0) => {
                    self.disconnected = true;
                    break;
                }
                Err(e) if !errors.contains(&e) => errors.push(e),
                _ => {}
            }
            sleep(POLL);
        }
        if !self.disconnected {
            errors.push("disconnect timed out; session state unknown".into());
        }
        if errors.is_empty() {
            Ok(())
        } else {
            let message = errors.join("; ");
            self.disconnect_error = Some(message.clone());
            Err(message)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn neither_wts_nor_connected_alone_opens_preview() {
        assert_eq!(observe(&mut None, false, 2, Some(8)), Ok(Action::Wait));
        assert_eq!(observe(&mut None, false, 1, None), Ok(Action::Wait));
        assert!(observe(&mut None, false, 0, Some(8)).is_err());
        assert_eq!(observe(&mut None, false, 1, Some(8)), Ok(Action::Show(8)));
    }

    #[test]
    fn pin_first_child_even_while_connecting() {
        let mut candidate = None;
        assert_eq!(observe(&mut candidate, false, 2, Some(8)), Ok(Action::Wait));
        assert!(observe(&mut candidate, false, 1, Some(9)).is_err());
        assert!(observe(&mut candidate, false, 1, None).is_err());
        assert_eq!(
            observe(&mut candidate, false, 1, Some(8)),
            Ok(Action::Show(8))
        );
    }

    #[test]
    fn never_switch_sessions_or_reconnect_after_preview() {
        assert_eq!(observe(&mut Some(8), true, 1, Some(8)), Ok(Action::Keep));
        for (status, id) in [(0, Some(8)), (2, Some(8)), (1, Some(9)), (1, None)] {
            assert!(observe(&mut Some(8), true, status, id).is_err());
        }
    }

    #[test]
    fn read_error_does_not_skip_disconnect_or_hide_later_confirmation() {
        let mut trial = Trial::default();
        let mut states = [Err("query failed".into()), Ok(0)].into_iter();
        let mut attempted = false;
        let result = trial.disconnect(
            || states.next().unwrap(),
            || {
                attempted = true;
                Err("disconnect failed".into())
            },
            || {},
            STOP,
        );
        assert!(attempted && trial.disconnected);
        assert_eq!(result.unwrap_err(), "query failed; disconnect failed");
    }

    #[test]
    fn timeout_never_reports_disconnected_on_request_alone() {
        let mut trial = Trial::default();
        assert!(
            trial
                .disconnect(|| Ok(2), || Ok(()), || {}, Duration::ZERO)
                .is_err()
        );
        assert!(!trial.disconnected);
    }
}
