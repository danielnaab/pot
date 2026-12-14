//! policy.json/1, read by pot-backend's strict reader (`pot_backend::policy`), shared with pot's other Rust backends.
//! Only this backend's name is its own.

pub use pot_backend::policy::*;

/// This backend's name in `backend.name`.
pub const BACKEND: &str = "container";

/// Rule 1 (this backend's name) and rule 2's first half (every proved guarantee is one this contract knows).
pub fn check_backend(p: &Policy) -> Result<(), Refusal> {
    pot_backend::policy::check_backend(p, BACKEND)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    /// policy-1's schema names this backend in `backend.name` (a new value within version 1).
    #[test]
    fn the_schema_names_this_backend() {
        let schema: Value =
            serde_json::from_str(include_str!("../../../contracts/policy-1.schema.json")).unwrap();
        let names = &schema["properties"]["backend"]["properties"]["name"]["enum"];
        assert!(names.as_array().unwrap().iter().any(|n| n == BACKEND), "{names}");
    }
}
