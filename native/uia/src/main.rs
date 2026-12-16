mod tree;
mod uia;

use serde::{Deserialize, Serialize};
use std::io::{self, BufRead, Read, Write};
use tree::Tree;

const MAX_LINE_BYTES: usize = 4096;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    op: String,
    hwnd: usize,
    pid: u32,
    max_nodes: usize,
    max_depth: usize,
}

impl Request {
    fn parse(line: &[u8]) -> Option<Self> {
        // Struct deserializers can also accept a positional array; only allow objects.
        if line.trim_ascii_start().first() != Some(&b'{') {
            return None;
        }
        let request: Self = serde_json::from_slice(line).ok()?;
        (request.op == "inspect"
            && (1..=9_007_199_254_740_991).contains(&(request.hwnd as u64))
            && request.pid != 0
            && (1..=500).contains(&request.max_nodes)
            && request.max_depth <= 12)
            .then_some(request)
    }
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum Response {
    Data(Tree),
    Error(&'static str),
}

fn serve(
    mut input: impl BufRead,
    mut output: impl Write,
    mut inspect: impl FnMut(&Request) -> Response,
) -> io::Result<()> {
    let mut line = Vec::new();
    loop {
        line.clear();
        let size = input
            .by_ref()
            .take((MAX_LINE_BYTES + 1) as u64)
            .read_until(b'\n', &mut line)?;
        if size == 0 {
            return Ok(());
        }
        let request = if line.last() != Some(&b'\n') {
            // Discard the rest of this frame, never reinterpret a suffix as a new request.
            input.skip_until(b'\n')?;
            None
        } else {
            Request::parse(&line)
        };
        let response = request
            .as_ref()
            .map_or(Response::Error("INVALID_REQUEST"), &mut inspect);
        serde_json::to_writer(&mut output, &response)?;
        output.write_all(b"\n")?;
        output.flush()?;
    }
}

fn main() -> io::Result<()> {
    let mut client = None;
    serve(io::stdin().lock(), io::stdout().lock(), |request| {
        if client.is_none() {
            client = uia::Client::new().ok();
        }
        match &client {
            None => Response::Error("UIA_UNAVAILABLE"),
            Some(client) => match client.inspect(request) {
                Some(tree) => Response::Data(tree),
                None => Response::Error("CONTROL_UNAVAILABLE"),
            },
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const VALID: &str = r#"{"op":"inspect","hwnd":9007199254740991,"pid":4294967295,"max_nodes":500,"max_depth":12}"#;

    #[test]
    fn accepts_only_fixed_inspection_requests() {
        assert!(Request::parse(VALID.as_bytes()).is_some());
        assert!(Request::parse(VALID.replace(":12", ":0").as_bytes()).is_some());
        for (from, to) in [
            ("inspect", "click"),
            ("9007199254740991", "9007199254740992"),
            ("9007199254740991", "0"),
            ("4294967295", "4294967296"),
            ("4294967295", "0"),
            (":500", ":0"),
            (":500", ":501"),
            (":12", ":13"),
            (":12", ":-1"),
            (":12", ":0.0"),
            (":12", ":true"),
            ("}", r#","hwnd":1}"#),
            ("}", r#","extra":1}"#),
        ] {
            assert!(
                Request::parse(VALID.replace(from, to).as_bytes()).is_none(),
                "{to}"
            );
        }
        assert!(Request::parse(br#"["inspect",1,2,3,4]"#).is_none());
    }

    #[test]
    fn long_and_malformed_frames_do_not_desynchronize_the_stream() {
        let mut input = vec![0xff, b'\n'];
        input.extend(vec![b' '; MAX_LINE_BYTES + 1]);
        input.extend(format!("{VALID}\n{VALID}\r\n").as_bytes());
        let mut bytes = vec![];
        serve(input.as_slice(), &mut bytes, |_| {
            Response::Error("CONTROL_UNAVAILABLE")
        })
        .unwrap();
        assert_eq!(
            String::from_utf8(bytes).unwrap(),
            concat!(
                "{\"error\":\"INVALID_REQUEST\"}\n",
                "{\"error\":\"INVALID_REQUEST\"}\n",
                "{\"error\":\"CONTROL_UNAVAILABLE\"}\n",
            )
        );
    }
}
