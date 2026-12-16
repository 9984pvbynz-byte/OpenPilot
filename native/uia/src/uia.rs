use crate::Request;
use crate::tree::{self, Bounds, Node, Tree, Walker};
use windows::Win32::{
    Foundation::{HWND, RECT},
    System::{
        Com::{
            CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx,
            CoUninitialize, SAFEARRAY,
        },
        Ole::{
            SafeArrayDestroy, SafeArrayGetDim, SafeArrayGetElement, SafeArrayGetElemsize,
            SafeArrayGetLBound, SafeArrayGetUBound, SafeArrayGetVartype,
        },
        Variant::VT_I4,
    },
    UI::{
        Accessibility::{
            CUIAutomation, IUIAutomation, IUIAutomationElement, IUIAutomationTreeWalker,
        },
        HiDpi::{
            DPI_AWARENESS_CONTEXT, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
            SetThreadDpiAwarenessContext,
        },
        WindowsAndMessaging::GetWindowThreadProcessId,
    },
};
use windows::core::{Error, Interface, Result};

struct PreviousDpi(DPI_AWARENESS_CONTEXT);
impl Drop for PreviousDpi {
    fn drop(&mut self) {
        unsafe {
            SetThreadDpiAwarenessContext(self.0);
        }
    }
}

struct Apartment;
impl Drop for Apartment {
    fn drop(&mut self) {
        unsafe {
            CoUninitialize();
        }
    }
}

// Fields drop in declaration order: release both COM interfaces before the MTA.
pub struct Client {
    walker: IUIAutomationTreeWalker,
    automation: IUIAutomation,
    _apartment: Apartment,
    _dpi: PreviousDpi,
}

impl Client {
    pub fn new() -> Result<Self> {
        // This process serves requests on one thread for its entire lifetime.
        unsafe {
            let previous = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            if previous.0.is_null() {
                return Err(Error::from_thread());
            }
            let dpi = PreviousDpi(previous);
            CoInitializeEx(None, COINIT_MULTITHREADED).ok()?;
            let apartment = Apartment;
            let automation: IUIAutomation =
                CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)?;
            let walker = automation.RawViewWalker()?;
            Ok(Self {
                walker,
                automation,
                _apartment: apartment,
                _dpi: dpi,
            })
        }
    }

    pub fn inspect(&self, request: &Request) -> Option<Tree> {
        let hwnd = HWND(request.hwnd as _);
        let mut pid = 0;
        let root = unsafe {
            if GetWindowThreadProcessId(hwnd, Some(&mut pid)) == 0 || pid != request.pid {
                return None;
            }
            let root = self.automation.ElementFromHandle(hwnd).ok()?;
            if root.CurrentProcessId().ok()? as u32 != pid {
                return None;
            }
            root
        };
        tree::read(self, &root, request.max_depth, request.max_nodes)
    }

    fn navigate(
        &self,
        element: &IUIAutomationElement,
        child: bool,
    ) -> Result<Option<IUIAutomationElement>> {
        // UIA returns S_OK with a null pointer at the end of a branch. The generated
        // non-null wrapper would turn that into the same error as an actual E_POINTER.
        let table = self.walker.vtable();
        let call = if child {
            table.GetFirstChildElement
        } else {
            table.GetNextSiblingElement
        };
        let mut raw = std::ptr::null_mut();
        unsafe {
            call(self.walker.as_raw(), element.as_raw(), &mut raw).ok()?;
            // A non-null out parameter hands us one owned reference.
            Ok((!raw.is_null()).then(|| IUIAutomationElement::from_raw(raw)))
        }
    }
}

impl Walker for Client {
    type Element = IUIAutomationElement;
    type Error = Error;

    fn metadata(&self, element: &Self::Element) -> Result<Node> {
        unsafe {
            Ok(Node {
                control_type: control_type(element.CurrentControlType()?.0),
                name: display(&element.CurrentName()?),
                automation_id: display(&element.CurrentAutomationId()?),
                class_name: display(&element.CurrentClassName()?),
                bounds: element.CurrentBoundingRectangle()?.into(),
                runtime_id: element
                    .GetRuntimeId()
                    .ok()
                    .and_then(|id| RuntimeId(id).read()),
                children: vec![],
            })
        }
    }

    fn first_child(&self, element: &Self::Element) -> Result<Option<Self::Element>> {
        self.navigate(element, true)
    }

    fn next_sibling(&self, element: &Self::Element) -> Result<Option<Self::Element>> {
        self.navigate(element, false)
    }
}

struct RuntimeId(*mut SAFEARRAY);
impl Drop for RuntimeId {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                let _ = SafeArrayDestroy(self.0);
            }
        }
    }
}

impl RuntimeId {
    fn read(&self) -> Option<Vec<i32>> {
        let array = self.0;
        unsafe {
            if array.is_null()
                || SafeArrayGetDim(array) != 1
                || SafeArrayGetVartype(array).ok()? != VT_I4
                || SafeArrayGetElemsize(array) != 4
            {
                return None;
            }
            let lower = SafeArrayGetLBound(array, 1).ok()?;
            let upper = SafeArrayGetUBound(array, 1).ok()?;
            if !(1..=32).contains(&(i64::from(upper) - i64::from(lower) + 1)) {
                return None;
            }
            let mut id = Vec::new();
            for index in lower..=upper {
                let mut value = 0_i32;
                SafeArrayGetElement(array, &index, (&raw mut value).cast()).ok()?;
                id.push(value);
            }
            Some(id)
        }
    }
}

impl From<RECT> for Bounds {
    fn from(rect: RECT) -> Self {
        let RECT {
            left,
            top,
            right,
            bottom,
        } = rect;
        Self {
            left,
            top,
            right,
            bottom,
            width: (i64::from(right) - i64::from(left)).max(0),
            height: (i64::from(bottom) - i64::from(top)).max(0),
        }
    }
}

fn display(value: &[u16]) -> String {
    char::decode_utf16(value.iter().copied())
        .take(256)
        .map(|c| c.unwrap_or('?'))
        .collect()
}

fn control_type(kind: i32) -> String {
    // Standard UI Automation IDs 50000..=50040, named like uiautomation.ControlTypeNames.
    const TYPES: [&str; 41] = [
        "Button",
        "Calendar",
        "CheckBox",
        "ComboBox",
        "Edit",
        "Hyperlink",
        "Image",
        "ListItem",
        "List",
        "Menu",
        "MenuBar",
        "MenuItem",
        "ProgressBar",
        "RadioButton",
        "ScrollBar",
        "Slider",
        "Spinner",
        "StatusBar",
        "Tab",
        "TabItem",
        "Text",
        "ToolBar",
        "ToolTip",
        "Tree",
        "TreeItem",
        "Custom",
        "Group",
        "Thumb",
        "DataGrid",
        "DataItem",
        "Document",
        "SplitButton",
        "Window",
        "Pane",
        "Header",
        "HeaderItem",
        "Table",
        "TitleBar",
        "Separator",
        "SemanticZoom",
        "AppBar",
    ];
    match kind {
        50000..=50040 => format!("{}Control", TYPES[(kind - 50000) as usize]),
        _ => format!("UnknownControl({kind})"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows::Win32::System::Ole::{SafeArrayCreateVector, SafeArrayPutElement};
    use windows::Win32::System::Variant::VT_R8;

    #[test]
    fn runtime_ids_preserve_signed_values_and_respect_array_bounds() {
        unsafe {
            let array = RuntimeId(SafeArrayCreateVector(VT_I4, -1, 2));
            assert!(!array.0.is_null());
            for (index, value) in [(-1, i32::MIN), (0, i32::MAX)] {
                SafeArrayPutElement(array.0, &index, (&raw const value).cast()).unwrap();
            }
            assert_eq!(array.read(), Some(vec![i32::MIN, i32::MAX]));
            assert!(
                RuntimeId(SafeArrayCreateVector(VT_I4, 0, 33))
                    .read()
                    .is_none()
            );
            assert!(
                RuntimeId(SafeArrayCreateVector(VT_R8, 0, 3))
                    .read()
                    .is_none()
            );
            assert!(RuntimeId(std::ptr::null_mut()).read().is_none());
        }
    }

    #[test]
    fn labels_use_code_points_not_utf16_code_units() {
        let prefix = "名".repeat(255);
        let units: Vec<_> = format!("{prefix}😀x").encode_utf16().collect();
        assert_eq!(display(&units), format!("{prefix}😀"));
        assert_eq!(display(&[0xd800, 65, 0xdc00]), "?A?");
        assert_eq!(control_type(50004), "EditControl");
        assert_eq!(control_type(50030), "DocumentControl");
        assert_eq!(control_type(-1), "UnknownControl(-1)");
    }

    #[test]
    fn bounds_handle_negative_coordinates_and_inverted_rectangles() {
        let bounds = Bounds::from(RECT {
            left: i32::MIN,
            top: 12,
            right: i32::MAX,
            bottom: -1,
        });
        assert_eq!(bounds.width, i64::from(u32::MAX));
        assert_eq!(bounds.height, 0);
    }
}
