# Database decisions

`docs/DB.md` is the single source of truth for database and schema decisions. That includes the Chop DB (`data/chopper.db`) and the personal-info vault (`data/vault.db`).

- Read `docs/DB.md` before any change that touches persistence, schema, migrations, stored Chop data, or the vault.
- Any DB or schema decision made in conversation, or any schema change made in code, must update `docs/DB.md` in the same change: add or modify a decision log entry (with date and status), and keep the schema section in sync with the code.
- Record rejected options and the reason, not only accepted ones.
- Resolve items under "Open questions" by moving them into the decision log.
- Workflow step prompts that touch persistence must tell the agent to read and update `docs/DB.md`.
