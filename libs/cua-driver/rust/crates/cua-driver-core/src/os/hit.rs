// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Cua AI, Inc.

use super::{Refusal, RefusalCode};
use crate::desktop_state::Dispatch;

const MAX_HIT_DEPTH: usize = 16;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ElementHit {
    Target,
    Other,
    Unavailable,
}

impl ElementHit {
    pub fn of<T, E>(
        hit: T,
        mut parent: impl FnMut(&T) -> Result<Option<T>, E>,
        mut is_target: impl FnMut(&T) -> Result<bool, E>,
    ) -> Self {
        let mut current = hit;
        for depth in 0..=MAX_HIT_DEPTH {
            match is_target(&current) {
                Ok(true) => return Self::Target,
                Ok(false) if depth == MAX_HIT_DEPTH => break,
                Ok(false) => {}
                Err(_) => return Self::Unavailable,
            }
            match parent(&current) {
                Ok(Some(next)) => current = next,
                Ok(None) => break,
                Err(_) => return Self::Unavailable,
            }
        }
        Self::Other
    }

    pub fn admit(self, at: impl std::fmt::Debug) -> Result<(), Refusal> {
        let (code, detail) = match self {
            Self::Target => return Ok(()),
            Self::Other => (
                RefusalCode::HitMismatch,
                format!("the element on top at {at:?} is not the target element or inside it"),
            ),
            Self::Unavailable => {
                Dispatch::current().check()?;
                (
                    RefusalCode::HitCheckUnavailable,
                    format!("the hit test at {at:?} failed"),
                )
            }
        };
        Err(Refusal::new(code, detail))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn walk(start: u32, target: u32) -> ElementHit {
        ElementHit::of(
            start,
            |n| Ok::<_, ()>(n.checked_sub(1)),
            |n| Ok(*n == target),
        )
    }

    #[test]
    fn the_hit_element_itself_or_an_ancestor_within_the_depth_matches() {
        assert_eq!(walk(5, 5), ElementHit::Target);
        assert_eq!(walk(20, 4), ElementHit::Target);
    }

    #[test]
    fn an_ancestor_past_the_depth_or_past_the_root_does_not_match() {
        assert_eq!(walk(20, 3), ElementHit::Other);
        assert_eq!(walk(2, 7), ElementHit::Other);
    }

    #[test]
    fn a_failed_read_leaves_the_hit_unanswered() {
        let parent = ElementHit::of(3, |_| Err(()), |n| Ok(*n == 0));
        let same = ElementHit::of(3, |n| Ok(Some(n - 1)), |_| Err(()));
        assert_eq!([parent, same], [ElementHit::Unavailable; 2]);
    }

    #[test]
    fn only_a_hit_on_the_target_admits_the_click() {
        assert!(ElementHit::Target.admit((3, 4)).is_ok());
        for (hit, want) in [
            (ElementHit::Other, "hit_mismatch"),
            (ElementHit::Unavailable, "hit_check_unavailable"),
        ] {
            let refused = crate::protocol::ToolResult::from(hit.admit((3, 4)).unwrap_err());
            let refused = refused.structured_content.unwrap();
            assert_eq!(refused["code"], want);
            assert_eq!(refused["refusal"]["code"], want);
            assert_eq!(refused["effect"], "refused");
        }
    }

    #[tokio::test]
    async fn a_check_an_interruption_ended_names_the_interruption() {
        let refused = crate::desktop_state::request(async {
            Dispatch::current().interrupt("target opened a modal window");
            ElementHit::Unavailable.admit((3, 4)).unwrap_err()
        })
        .await
        .unwrap();
        assert!(
            refused.to_string().contains("target opened a modal window"),
            "{refused}"
        );
    }
}
