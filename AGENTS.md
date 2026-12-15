# Engineering rules for this repository

1. CRITICAL THINKING FIRST: no yes-man behaviour. Before changing code or architecture, name flawed assumptions, edge cases, silent failure modes and over-engineering. Show trade-offs before edits.
2. VERIFY REALITY: nothing counts as working until it has been run (`pytest`, `docpipe demo`).
3. DETERMINISTIC CORE + BOUNDED AI: math, schema validation, ID checks, duplicates and routing are plain Python. The LLM only extracts messy fields, never decides pass/fail, and its output is re-validated by the deterministic core.
4. WORKSPACE SAFETY: only touch files inside this project. Ask before destructive commands. Never modify or delete files in `inbox/` (GoBD: originals stay unchanged).
5. MODULAR: ingest -> extract -> validate -> review_queue / export stay separate. Keep imports acyclic and explicit.
