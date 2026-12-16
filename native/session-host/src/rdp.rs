//! Narrow COM binding for the installed Windows RDP client. No caller-supplied
//! property names, connection strings, destinations, or credentials.
use serde::Serialize;
use std::{collections::BTreeMap, ffi::c_void, mem::ManuallyDrop};
use windows::Win32::Foundation::{DISP_E_EXCEPTION, VARIANT_BOOL, VARIANT_FALSE, VARIANT_TRUE};
use windows::Win32::System::Com::{
    DISPATCH_METHOD, DISPATCH_PROPERTYGET, DISPATCH_PROPERTYPUT, DISPPARAMS, EXCEPINFO, IDispatch,
};
use windows::Win32::System::Ole::DISPID_PROPERTYPUT;
use windows::Win32::System::Variant::{VARIANT, VT_BOOL, VT_BSTR, VT_I2, VT_UI4, VT_UINT};
use windows::core::{BSTR, GUID, HRESULT, IUnknown, IUnknown_Vtbl, Interface, PCWSTR, w};

use crate::{Check, stage};

#[derive(Clone)]
#[repr(transparent)]
struct Extended(IUnknown);
// SAFETY: IMsRdpExtendedSettings is IUnknown-based (mstscax type library).
unsafe impl Interface for Extended {
    type Vtable = ExtendedTable;
    const IID: GUID = GUID::from_u128(0x302d8188_0052_4807_806a_362b628f9ac5);
}
#[repr(C)]
struct ExtendedTable {
    base: IUnknown_Vtbl,
    put: unsafe extern "system" fn(*mut c_void, *const u16, *mut VARIANT) -> HRESULT,
    get: unsafe extern "system" fn(*mut c_void, *const u16, *mut VARIANT) -> HRESULT,
}

#[derive(Clone)]
#[repr(transparent)]
struct NonScriptable5(IUnknown);

// SAFETY: mstscax.dll's IMsRdpClientNonScriptable5 derives from IUnknown.
// Only expose AllowPromptingForCredentials, put/get slots 63/64 (504/512
// byte offsets on x64). No methods for supplying or storing credentials.
unsafe impl Interface for NonScriptable5 {
    type Vtable = PromptTable;
    const IID: GUID = GUID::from_u128(0x4f6996d5_d7b1_412c_b0ff_063718566907);
}

#[repr(C)]
struct PromptTable {
    base: IUnknown_Vtbl,
    _unused: [*const c_void; 60],
    put_allow: unsafe extern "system" fn(*mut c_void, VARIANT_BOOL) -> HRESULT,
    get_allow: unsafe extern "system" fn(*mut c_void, *mut VARIANT_BOOL) -> HRESULT,
}

impl NonScriptable5 {
    fn suppress(control: &IDispatch) -> Check<Self> {
        let client: Self = stage("IMsRdpClientNonScriptable5", control.cast())?;
        // SAFETY: the interface pointer is owned by client on the host STA.
        stage("disable credential prompts", unsafe {
            (client.vtable().put_allow)(client.as_raw(), VARIANT_FALSE).ok()
        })?;
        Ok(client)
    }

    fn verify_suppressed(&self) -> Check<bool> {
        confirm_prompts_disabled(|actual| unsafe {
            (self.vtable().get_allow)(self.as_raw(), actual).ok()
        })
    }
}

fn confirm_prompts_disabled(
    read: impl FnOnce(&mut VARIANT_BOOL) -> windows::core::Result<()>,
) -> Check<bool> {
    // A getter that leaves the output untouched must never authorize Connect.
    let mut actual = VARIANT_TRUE;
    stage("read credential prompt policy", read(&mut actual))?;
    if actual != VARIANT_FALSE {
        return Err("credential prompts not confirmed disabled".into());
    }
    Ok(actual.as_bool())
}

fn matches_bool(v: &VARIANT, expected: bool) -> bool {
    // Do not coerce strings, integers, or missing properties to a safety decision.
    unsafe {
        let value = &v.Anonymous.Anonymous;
        value.vt == VT_BOOL && value.Anonymous.boolVal.0 == if expected { -1 } else { 0 }
    }
}

fn child_mode(control: &IDispatch) -> Check<bool> {
    let ext: Extended = stage("IMsRdpExtendedSettings", control.cast())?;
    let key = BSTR::from("ConnectToChildSession");
    let mut value = VARIANT::from(true);
    let mut actual = VARIANT::default();
    // SAFETY: both BSTR and VARIANTs remain owned by this stack frame.
    unsafe {
        stage(
            "set child mode",
            (ext.vtable().put)(ext.as_raw(), key.as_ptr(), &mut value).ok(),
        )?;
        stage(
            "get child mode",
            (ext.vtable().get)(ext.as_raw(), key.as_ptr(), &mut actual).ok(),
        )?;
    }
    let enabled = matches_bool(&actual, true);
    if !enabled {
        return Err("child mode not confirmed".into());
    }
    Ok(enabled)
}

fn member(object: &IDispatch, name: PCWSTR) -> Check<i32> {
    let mut id = 0;
    stage("lookup member", unsafe {
        object.GetIDsOfNames(&GUID::zeroed(), &name, 1, 0, &mut id)
    })?;
    Ok(id)
}

fn get(object: &IDispatch, name: PCWSTR) -> Check<VARIANT> {
    let id = member(object, name)?;
    let mut out = VARIANT::default();
    stage("read property", unsafe {
        object.Invoke(
            id,
            &GUID::zeroed(),
            0,
            DISPATCH_PROPERTYGET,
            &DISPPARAMS::default(),
            Some(&mut out),
            None,
            None,
        )
    })?;
    Ok(out)
}

fn put(object: &IDispatch, name: PCWSTR, mut value: VARIANT) -> Check<()> {
    let id = member(object, name)?;
    let mut named = DISPID_PROPERTYPUT;
    let params = DISPPARAMS {
        rgvarg: &mut value,
        rgdispidNamedArgs: &mut named,
        cArgs: 1,
        cNamedArgs: 1,
    };
    stage("write property", unsafe {
        object.Invoke(
            id,
            &GUID::zeroed(),
            0,
            DISPATCH_PROPERTYPUT,
            &params,
            None,
            None,
            None,
        )
    })
}

pub fn connected(control: &IDispatch) -> Check<i16> {
    let value = get(control, w!("Connected"))?;
    unsafe {
        let inner = &value.Anonymous.Anonymous;
        if inner.vt == VT_I2 && matches!(inner.Anonymous.iVal, 0..=2) {
            return Ok(inner.Anonymous.iVal);
        }
    }
    Err("unrecognized Connected state".into())
}

fn invoke(control: &IDispatch, name: PCWSTR) -> Check<()> {
    let id = member(control, name)?;
    let mut info = EXCEPINFO::default();
    let result = unsafe {
        control.Invoke(
            id,
            &GUID::zeroed(),
            0,
            DISPATCH_METHOD,
            &DISPPARAMS::default(),
            None,
            Some(&mut info),
            None,
        )
    };
    // IDispatch wraps the control's own HRESULT in DISP_E_EXCEPTION. Log
    // numeric codes only; provider strings can contain machine/user details.
    let exception = result.as_ref().is_err_and(|e| e.code() == DISP_E_EXCEPTION);
    let deferred = if exception {
        info.pfnDeferredFillIn
            .map(|fill| unsafe { fill(&mut info) })
    } else {
        None
    };
    // SAFETY: the caller owns the three nullable BSTRs returned by Invoke.
    unsafe {
        ManuallyDrop::drop(&mut info.bstrSource);
        ManuallyDrop::drop(&mut info.bstrDescription);
        ManuallyDrop::drop(&mut info.bstrHelpFile);
    }
    stage("invoke", result).map_err(|mut error| {
        if exception {
            error.push_str(&format!(
                " (scode=0x{:08X}, wCode={})",
                info.scode, info.wCode
            ));
            if let Some(hr) = deferred.filter(|hr| hr.is_err()) {
                error.push_str(&format!(" deferred=0x{:08X}", hr.0));
            }
        }
        error
    })
}

pub fn connect(control: &IDispatch) -> Check<()> {
    invoke(control, w!("Connect")).map_err(|e| format!("Connect: {e}"))
}

pub fn disconnect(control: &IDispatch) -> Check<()> {
    invoke(control, w!("Disconnect")).map_err(|e| format!("Disconnect: {e}"))
}

const DISABLE: &[PCWSTR] = &[
    w!("GrabFocusOnConnect"),
    w!("EnableAutoReconnect"),
    w!("RedirectClipboard"),
    w!("RedirectDrives"),
    w!("RedirectPrinters"),
    w!("RedirectPorts"),
    w!("RedirectSmartCards"),
    w!("RedirectDevices"),
    w!("RedirectPOSDevices"),
    w!("AudioCaptureRedirectionMode"),
];

#[derive(Serialize)]
pub struct Settings {
    server: String,
    cred_ssp: bool,
    allow_credential_prompts: Option<bool>,
    child_mode: bool,
    connected_before: i16,
    connected_after_setup: i16,
    audio_mode: u32,
    policies: BTreeMap<String, bool>,
}

pub fn configure(control: &IDispatch, suppress_prompts: bool) -> Check<Settings> {
    let connected_before = connected(control)?;
    if connected_before != 0 {
        return Err("RDP client is busy".into());
    }
    let server = BSTR::from("127.0.0.1");
    put(control, w!("Server"), VARIANT::from(server.clone()))?;
    let advanced = stage(
        "AdvancedSettings9",
        IDispatch::try_from(&get(control, w!("AdvancedSettings9"))?),
    )?;
    put(&advanced, w!("EnableCredSspSupport"), VARIANT::from(true))?;
    put(&advanced, w!("AudioRedirectionMode"), VARIANT::from(2_u32))?;
    for &name in DISABLE {
        // SAFETY: all names above are static UTF-16 literals.
        let label = unsafe { name.to_string() }.map_err(|_| "invalid property name")?;
        put(&advanced, name, VARIANT::from(false)).map_err(|e| format!("{label}: {e}"))?;
    }
    let silent = suppress_prompts
        .then(|| NonScriptable5::suppress(control))
        .transpose()?;
    // Read all policies after the last write: a mode switch could reset defaults.
    let child_mode = child_mode(control)?;
    let allow_credential_prompts = silent
        .as_ref()
        .map(NonScriptable5::verify_suppressed)
        .transpose()?;
    let cred_ssp = matches_bool(&get(&advanced, w!("EnableCredSspSupport"))?, true);
    if !cred_ssp {
        return Err("CredSSP not confirmed".into());
    }
    let mode = get(&advanced, w!("AudioRedirectionMode"))?;
    if !matches!(unsafe { mode.Anonymous.Anonymous.vt }, VT_UI4 | VT_UINT) {
        return Err("unknown audio mode type".into());
    }
    let audio_mode = stage("read audio mode", u32::try_from(&mode))?;
    if audio_mode != 2 {
        return Err("audio not disabled".into());
    }
    let mut policies = BTreeMap::new();
    for &name in DISABLE {
        let label = unsafe { name.to_string() }.map_err(|_| "invalid property name")?;
        let actual = get(&advanced, name).map_err(|e| format!("{label}: {e}"))?;
        if !matches_bool(&actual, false) {
            return Err(format!("{label} still enabled or unknown"));
        }
        policies.insert(label, matches_bool(&actual, true));
    }
    let actual = get(control, w!("Server"))?;
    let local = unsafe {
        let field = &actual.Anonymous.Anonymous;
        field.vt == VT_BSTR && *field.Anonymous.bstrVal == server
    };
    let connected_after_setup = connected(control)?;
    if !local || connected_after_setup != 0 {
        return Err("local, disconnected client not confirmed".into());
    }
    Ok(Settings {
        server: server.to_string(),
        cred_ssp,
        allow_credential_prompts,
        child_mode,
        connected_before,
        connected_after_setup,
        audio_mode,
        policies,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn silent_mode_requires_an_explicit_false_from_the_control() {
        assert!(confirm_prompts_disabled(|_| Ok(())).is_err());
        for value in [VARIANT_TRUE, VARIANT_BOOL(1), VARIANT_FALSE] {
            let result = confirm_prompts_disabled(|out| {
                *out = value;
                Ok(())
            });
            if value == VARIANT_FALSE {
                assert_eq!(result, Ok(false));
            } else {
                assert!(result.is_err());
            }
        }
        assert!(
            confirm_prompts_disabled(|out| {
                *out = VARIANT_FALSE;
                Err(windows::core::Error::from_hresult(HRESULT(-1)))
            })
            .is_err()
        );
    }

    #[test]
    fn reject_coercion_or_ignored_settings() {
        for value in [
            VARIANT::default(),
            VARIANT::from(-1_i16),
            VARIANT::from(BSTR::from("true")),
        ] {
            assert!(!matches_bool(&value, true));
            assert!(!matches_bool(&value, false));
        }
        for expected in [true, false] {
            assert!(matches_bool(&VARIANT::from(expected), expected));
            assert!(!matches_bool(&VARIANT::from(!expected), expected));
        }
    }
}
