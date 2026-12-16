//! pot-backend: what pot's Rust backends share, so each reads pot's inputs the same strict way.
//!
//! - [`policy`]: policy.json/1, read strictly (contracts/policy-1.md)
//! - [`launch`]: launch.json's models, read leniently as pot writes them
//! - [`files`]: the run folder's files, never through a link
//! - [`helpers`]: the host helpers (proxy, broker, nix relay): their commands, starting and stopping them
//! - [`sessions`]: the record of the helpers a run started, and their teardown, confirmed from it
//! - [`visible`]: run-chosen text made safe for a terminal

pub mod files;
pub mod helpers;
pub mod launch;
pub mod policy;
pub mod sessions;

use std::fmt::Write as _;

/// Run-chosen text, safe for a terminal: controls as \xNN, the bidi and zero-width format characters as \uNNNN
/// (pot.py's and bwrap.py's `visible`, for the characters a message can hold).
#[must_use]
pub fn visible(s: &str) -> String {
    let mut out = String::new();
    for c in s.chars() {
        let o = u32::from(c);
        let format_char = matches!(o, 0xad | 0x61c | 0x180e | 0x200b..=0x200f | 0x202a..=0x202e | 0x2060..=0x2064 | 0x2066..=0x206f | 0xfeff);
        if c.is_control() {
            let _ = write!(out, "\\x{o:02x}");
        } else if format_char {
            let _ = write!(out, "\\u{o:04x}");
        } else {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn visible_escapes_controls_and_bidi() {
        assert_eq!(visible("a\nb\u{1b}[31m\u{202e}c"), "a\\x0ab\\x1b[31m\\u202ec");
    }
}
