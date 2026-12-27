// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Cua AI, Inc.

//! The `click` `verify_hit` check: the element a hit test finds at a resolved
//! element's centre must be that element or one of its descendants before the
//! pixel click is posted.

use crate::desktop_state::Dispatch;
use crate::protocol::ToolResult;

const MAX_HIT_DEPTH: usize = 16;

/// A `verify_hit` click that posted nothing.
#[derive(Debug)]
pub struct HitRefused {
    code: &'static str,
    message: String,
}

impl HitRefused {
    pub fn not_in_front() -> Self {
        Self::new(
            "foreground_unavailable",
            "the element's window did not come to the front".to_owned(),
        )
    }

    pub fn no_centre() -> Self {
        Self::new(
            "hit_mismatch",
            "the element has no on-screen centre".to_owned(),
        )
    }

    /// `why` the check has no answer, or the interruption that ended it.
    pub fn unavailable(why: String) -> Self {
        match Dispatch::current().check() {
            Err(interrupted) => Self::new("input_interrupted", interrupted.to_string()),
            Ok(()) => Self::new("hit_check_unavailable", why),
        }
    }

    pub fn result(&self) -> ToolResult {
        ToolResult::error(self.to_string()).with_structured(serde_json::json!({
            "status": "refused",
            "code": self.code,
            "effect": "refused",
            "refusal": { "code": self.code, "message": self.to_string() },
        }))
    }

    fn new(code: &'static str, message: String) -> Self {
        Self { code, message }
    }
}

impl std::fmt::Display for HitRefused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "click.verify_hit: {}; no click was sent.", self.message)
    }
}

impl std::error::Error for HitRefused {}

/// What the hit test at the target's centre found.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hit {
    /// The target or an element inside it.
    Target,
    /// Another element.
    Other,
    /// No answer: the hit test or the walk up from it failed.
    Unavailable,
}

impl Hit {
    /// Walks up from the element `hit` to the first that `is_target` accepts.
    pub fn of<T, E>(
        hit: T,
        mut parent: impl FnMut(&T) -> Result<Option<T>, E>,
        mut is_target: impl FnMut(&T) -> Result<bool, E>,
    ) -> Self {
        let mut current = hit;
        for _ in 0..MAX_HIT_DEPTH {
            match is_target(&current) {
                Ok(true) => return Self::Target,
                Ok(false) => {}
                Err(_) => return Self::Unavailable,
            }
            match parent(&current) {
                Ok(Some(next)) => current = next,
                Ok(None) => return Self::Other,
                Err(_) => return Self::Unavailable,
            }
        }
        is_target(&current).map_or(Self::Unavailable, |found| {
            if found {
                Self::Target
            } else {
                Self::Other
            }
        })
    }

    pub fn admit(self, at: impl std::fmt::Debug) -> Result<(), HitRefused> {
        match self {
            Self::Target => Ok(()),
            Self::Other => Err(HitRefused::new(
                "hit_mismatch",
                format!("the element on top at {at:?} is not the target element or inside it"),
            )),
            Self::Unavailable => Err(HitRefused::unavailable(format!(
                "the hit test at {at:?} failed"
            ))),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn walk(start: u32, target: u32) -> Hit {
        Hit::of(
            start,
            |n| Ok::<_, ()>(n.checked_sub(1)),
            |n| Ok(*n == target),
        )
    }

    fn code(refused: &HitRefused) -> serde_json::Value {
        let v = serde_json::to_value(refused.result()).unwrap();
        assert_eq!(v["isError"], true, "{v}");
        let s = &v["structuredContent"];
        assert_eq!(s["effect"], "refused", "{v}");
        assert_eq!(s["code"], s["refusal"]["code"], "{v}");
        assert!(refused.to_string().ends_with("; no click was sent."));
        s["code"].clone()
    }

    #[test]
    fn the_hit_element_itself_or_an_ancestor_within_the_depth_matches() {
        assert_eq!(walk(5, 5), Hit::Target);
        assert_eq!(walk(20, 4), Hit::Target);
    }

    #[test]
    fn an_ancestor_past_the_depth_or_past_the_root_does_not_match() {
        assert_eq!(walk(20, 3), Hit::Other);
        assert_eq!(walk(2, 7), Hit::Other);
    }

    #[test]
    fn a_failed_read_leaves_the_hit_unanswered() {
        let parent = Hit::of(3, |_| Err(()), |n| Ok(*n == 0));
        let same = Hit::of(3, |n| Ok(Some(n - 1)), |_| Err(()));
        assert_eq!([parent, same], [Hit::Unavailable; 2]);
    }

    #[test]
    fn only_a_hit_on_the_target_admits_the_click() {
        assert!(Hit::Target.admit((3, 4)).is_ok());
        for (refused, want) in [
            (Hit::Other.admit((3, 4)).unwrap_err(), "hit_mismatch"),
            (
                Hit::Unavailable.admit((3, 4)).unwrap_err(),
                "hit_check_unavailable",
            ),
            (HitRefused::no_centre(), "hit_mismatch"),
            (HitRefused::not_in_front(), "foreground_unavailable"),
        ] {
            assert_eq!(code(&refused), want);
        }
    }

    #[tokio::test]
    async fn a_check_an_interruption_ended_names_the_interruption() {
        let refused = crate::desktop_state::request(async {
            Dispatch::current().interrupt("target opened a modal window");
            Hit::Unavailable.admit((3, 4)).unwrap_err()
        })
        .await
        .unwrap();
        assert_eq!(code(&refused), "input_interrupted");
        assert!(
            refused.to_string().contains("target opened a modal window"),
            "{refused}"
        );
    }
}
