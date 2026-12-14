# Opening a related task by number

A Task referenced from Description or Comment text is opened by number: select the text and choose «Открыть заявку» (Ctrl+O). The host extracts the number from the selection and looks it up locally — the current project first, then all projects. When the number is not local and one Source module is enabled, the host asks that module via `get_item`. When several are enabled, the user picks one in «Где искать заявку?» (the module's display name, otherwise its id); cancelling that list sends no request. A miss or an error from the chosen module shows «не найдена» and does not query the next module.

A local hit reveals the Task in its table (or in a detail tab in dropdown project mode); several hits open a picker. A module hit shows a read-only preview of the item's description with a «Добавить» button that opens the pre-filled Import dialog; that path does not download Source files.

**Status:** accepted

## Alternatives rejected

- A hyperlink with a custom scheme stored in markdown — numbers are already the stable identifier, and links would break when a Task is renumbered or a Source item is imported.
- Auto-linking every number as the user types — noisy and ambiguous with ordinary numbers in prose.

## Consequences

- The number is parsed from the first whitespace token of the selection, with `№`/`#` and surrounding punctuation stripped.
- The module-preview import path does not download Source files, unlike the full Import flow.
- After a local miss with several modules enabled, the user chooses which module to search. A number that exists in more than one source opens the source the user named.
