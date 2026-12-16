mod environment;
mod host;
mod rdp;
mod trial;

use serde_json::json;
use std::{ffi::OsString, process::ExitCode, sync::Mutex, time::Duration};

type Check<T> = Result<T, String>;

// Keep the watchdog independent of the STA. Never hold a guard across a
// Windows call or put provider text, window titles or user input here.
static PHASE: Mutex<&'static str> = Mutex::new("startup");

fn phase(label: &'static str) {
    if let Ok(mut current) = PHASE.lock() {
        *current = label;
    }
}

fn stage<T>(label: &str, result: windows::core::Result<T>) -> Check<T> {
    result.map_err(|e| format!("{label}: 0x{:08X}", e.code().0))
}

#[derive(Debug, Clone, Copy, PartialEq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
enum Mode {
    Probe,
    ProbeSilent,
    Trial,
    TrialSilent,
}

impl Mode {
    fn is_trial(self) -> bool {
        matches!(self, Self::Trial | Self::TrialSilent)
    }

    fn suppress_prompts(self) -> bool {
        matches!(self, Self::ProbeSilent | Self::TrialSilent)
    }
}

fn parse(args: &[OsString]) -> Check<Mode> {
    match args {
        [] => Ok(Mode::Probe),
        [arg] if arg == "--probe" => Ok(Mode::Probe),
        [arg] if arg == "--probe-silent" => Ok(Mode::ProbeSilent),
        [arg] if arg == "--trial" => Ok(Mode::Trial),
        [arg] if arg == "--trial-silent" => Ok(Mode::TrialSilent),
        _ => Err(
            "usage: openpilot-session-host [--probe | --probe-silent | --trial | --trial-silent]"
                .into(),
        ),
    }
}

fn main() -> ExitCode {
    let mode = match parse(&std::env::args_os().skip(1).collect::<Vec<_>>()) {
        Ok(mode) => mode,
        Err(error) => {
            eprintln!("{error}");
            return ExitCode::from(2);
        }
    };
    // A blocking in-process COM call may never return to the STA message
    // pump. Limit the lifetime of this utility, never terminate a WTS session.
    let limit = if mode.is_trial() { 75 } else { 15 };
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(limit));
        let last = PHASE.try_lock().map(|p| *p).unwrap_or("unknown");
        eprintln!("host deadline exceeded at {last}; disconnect and child state unconfirmed");
        std::process::exit(124);
    });

    phase("initial WTS check");
    let env = environment::inspect();
    let mut control = None;
    let mut trial = mode.is_trial().then(trial::Trial::default);
    let mut lock = None;
    let result: Check<()> = (|| {
        if trial.is_some() {
            lock = Some(host::TrialLock::acquire()?);
            eprintln!("trial host pid={}", std::process::id());
            if !env.allows_trial() {
                return Err("existing session or unsupported local environment".into());
            }
        }
        phase("create host");
        let host = host::Host::hidden()?;
        phase("configure control");
        let settings = rdp::configure(&host.control, mode.suppress_prompts())?;
        host.check_hidden()?;
        control = Some(settings);
        let outcome = match trial.as_mut() {
            Some(attempt) => attempt.run(&host, &env),
            None => Ok(()),
        };
        phase("release host");
        outcome
    })();
    phase("final WTS check");
    let after = trial
        .as_ref()
        .filter(|t| t.connect_attempted)
        .map(|_| environment::inspect());
    println!(
        "{}",
        json!({
            "mode": mode,
            "environment": env,
            "control": control,
            "eligible_for_manual_trial": (!mode.is_trial()).then_some(env.allows_trial() && result.is_ok()),
            "trial": trial, "after": after, "error": result.as_ref().err(),
        })
    );
    drop(lock);
    if result.is_ok() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn trial_requires_one_exact_flag_and_no_destinations() {
        assert_eq!(parse(&[]), Ok(Mode::Probe));
        assert_eq!(parse(&["--probe".into()]), Ok(Mode::Probe));
        assert_eq!(parse(&["--trial".into()]), Ok(Mode::Trial));
        for arg in ["--connect", "--trial=1", "--server", "localhost"] {
            assert!(parse(&[arg.into()]).is_err());
            assert!(parse(&["--trial".into(), arg.into()]).is_err());
        }
    }

    #[test]
    fn concurrent_trial_is_rejected_until_owner_drops() {
        let owner = host::TrialLock::acquire().unwrap();
        assert!(host::TrialLock::acquire().is_err());
        drop(owner);
        assert!(host::TrialLock::acquire().is_ok());
    }

    #[test]
    fn silent_modes_are_distinct_and_reject_additional_arguments() {
        let probe = parse(&["--probe-silent".into()]).unwrap();
        let trial = parse(&["--trial-silent".into()]).unwrap();
        assert!(probe.suppress_prompts() && !probe.is_trial());
        assert!(trial.suppress_prompts() && trial.is_trial());
        assert!(!Mode::Probe.suppress_prompts() && !Mode::Trial.suppress_prompts());
        for flag in [
            "--trial",
            "--probe",
            "--trial-silent",
            "--server",
            "--password",
        ] {
            assert!(parse(&["--trial-silent".into(), flag.into()]).is_err());
        }
    }
}
