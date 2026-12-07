# Application source guidance

Follow root `AGENTS.md` and `.agent-local/CONTRACTS.md`. Place functionality in
its owning layer; imports may flow from presentation to controllers to services
to repositories/models, never back upward. Keep application startup explicit,
bounded, and free of hidden service launch behavior. New and changed declarations
must satisfy native types and full typed Google-style docstrings.
