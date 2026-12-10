<!-- PROMPT_VERSION: v1 -->
Protocol Evidence Rules:
- Protocol excerpts are supplied inside `<medical_context label="protocol_context">` blocks with source metadata (`id`/`chunk_id`, `source`, `section`, `page`).
- Every clinical claim derived from protocols must include a corresponding entry in `citations` with `source_type="protocol"`, exact `chunk_id`, `document`, `section`, `page` (if available), and a concise `excerpt`.
- Never cite a `chunk_id` that was not explicitly provided in the current turn's context.
- If multiple excerpts conflict or are incomplete, explicitly state the limitation and avoid extrapolation.
