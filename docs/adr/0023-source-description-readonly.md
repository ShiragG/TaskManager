# Source-linked Description is read-only on the task tab

Description of a Task with a source link is replaced wholesale by Import and Refresh from source. Editing it on the **Вкладка заявки** would be discarded on the next refresh, so that page is read-only: the text can be selected and copied, and it is not part of **Несохранённые изменения**. The operator's own notes stay in Comment, which Refresh from source never overwrites. A Task without a source link still edits Description on the tab. An archived Task stays uneditable; the service still rejects changes to it.

**Status:** accepted

## Alternatives rejected

- Keep Description editable and warn before Refresh from source — the warning already exists for Comment, but Description has no local meaning once a source link owns it.
- Store operator notes inside Description, below the source text — the next refresh would have to merge them, and Comment is already the field that refresh leaves alone.

## Consequences

- Opening the tab does not write Description or Comment. The editor's own serialization after load is the baseline, so a tab is not marked unsaved until the operator changes it. The stored markdown is written on explicit save, Import, and Refresh from source.
- An archived Task opened from **Режим выпадающего списка** is a read-only tab. In **Режим вкладок** a double-click on an archived row opens nothing.
