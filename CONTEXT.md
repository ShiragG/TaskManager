# TaskManager

Desktop application for organizing work requests with metadata in SQLite, optionally backed by folders on disk, grouped into projects.

## Language

**Командная строка (CLI)**:
Запуск TaskManager из терминала с аргументами; текст (таблицы или JSON) печатается в консоль, и процесс завершается, не открывая окно. Запуск без аргументов (в том числе двойным кликом по иконке) открывает окно без консоли.
_Avoid_: консоль, терминал (как название интерфейса)

**Task** (заявка):
A work request represented by a SQLite record; an on-disk folder is optional (`has_folder` plus presence under the work directory).
_Avoid_: ticket, issue, case, job

**Project** (проект):
A named grouping of tasks, chosen in the main window either by a dropdown list (the default **Режим выпадающего списка**) or as a top-level tab (**Режим вкладок**); may map to a folder under the work directory when foldered tasks need one.
_Avoid_: directory, folder (for the grouping), workspace, category

**Режим выпадающего списка**:
Project display mode where projects are selected in a dropdown (`project_combo`) and the first permanent tab «Заявки» lists the current project's tasks; each task opens in its own closable **Вкладка заявки**. This is the default mode.
_Avoid_: список заявок (as the mode name), dropdown tab

**Режим вкладок**:
Project display mode where each project is a top-level tab in the main window; there is no task-detail tab.
_Avoid_: tab mode (as a loose phrase), список заявок

**Вкладка «Заявки»**:
The permanent first tab in **Режим выпадающего списка**, showing the table of tasks for the project selected in the dropdown. It is never closable.
_Avoid_: список заявок (as a tab label context is fine), таблица проекта

**Вкладка заявки**:
A closable detail tab in **Режим выпадающего списка** showing one task's pages (Описание / Комментарий / История / Ссылки / Файлы / События). The tab title is `№{number}` plus ` · {project name}` when that task's project differs from the one selected in the dropdown. The tab menu item «Закрыть все» closes every such tab and leaves «Заявки»; a tab with unsaved edits asks before it closes, and «Отмена» stops the rest. The item is absent in **Режим вкладок**.
_Avoid_: карточка заявки, страница заявки (as the entity), диалог заявки

**Текущая заявка**:
In **Режим выпадающего списка**, the task whose **Вкладка заявки** is focused; toolbar and context actions (Изменить, Удалить, Скрыть, Обновить и т. д.) act on it. When the «Заявки» tab is focused, the current task is the table selection instead.
_Avoid_: выделенная заявка (only when a tab is focused), активная заявка

**Несохранённые изменения**:
Edits to Описание or Комментарий on a **Вкладка заявки** that are not yet written. Opening the tab is not an edit: the baseline is the text the editor produced after loading, so the tab is not marked ` *` just by being opened, and nothing is written then. Описание of a Task with a source link is not part of these edits. Marked with an asterisk ` *` in the tab title (`№123 *`), a «Сохранить»/«Отменить изменения» button state, and a Сохранить / Не сохранять / Отмена prompt on tab or window close. Saved with Ctrl+S. The stored markdown is written on that save, on Import, and on Refresh from source.
_Avoid_: грязная вкладка, модификация, черновик

**Archive**:
The inactive state of a task: status `archived`, with a physical folder move under the archive root as `{YYYY_MM}/{archive_project_folder}/{folder_name}` only when the task has a folder (`archive_project_folder` is the sanitized project name snapshotted at archive time; renaming the project later does not move archived folders). Archive can be browsed and a task **Restored** (returned to active). In **Режим выпадающего списка**, a double-click opens a read-only **Вкладка заявки**: text, links, and files can be viewed, with no edit or save controls and no «сначала верните» warning. In **Режим вкладок**, a double-click opens neither an editor nor a dialog. Events are removed when the task is archived, so that page is empty.
_Avoid_: delete, trash, close

**Template**:
A project-local folder whose contents are copied when creating a foldered task from a template.
_Avoid_: skeleton, scaffold, boilerplate

**Link**:
A named URL or filesystem path attached to a task and stored in SQLite. On the task tab, a double-click opens the target; a single click only selects the row. An active task can add, rename, and delete a link, and that change is stored at once.
_Avoid_: shortcut, bookmark, reference

**Связанная заявка**:
Заявка, на которую ссылается текст Описания или Комментария по номеру. Выделив текст и выбрав «Открыть заявку» (Ctrl+O), TaskManager ищет номер сначала локально (в текущем проекте, затем во всех проектах). Если локально номера нет и включён один модуль, ищет в нём через `get_item`. Если модулей несколько, спрашивает «Где искать заявку?» и ищет только в выбранном; отмена списка ничего не запрашивает. Нет заявки в выбранном модуле или модуль ответил ошибкой — сообщение «не найдена», следующий модуль сам не опрашивается. Найденное в источнике показывается превью Описания с кнопкой «Добавить» (предзаполненный диалог импорта, без скачивания файлов).
_Avoid_: Link (именованная ссылка), упоминание, кросс-ссылка

**Work directory**:
The root filesystem path under which project folders, templates, and the archive live when used.
_Avoid_: workspace root, project root, home

**Number** (номер):
The Task identifier unique within a Project (text; also the folder name). Autofill proposes the next whole number after the Project high-water mark; the mark advances only when a Task is created with that proposed number.
_Avoid_: id, title

**Folder name**:
The on-disk name of a task folder when one exists, equal to the task **Number** (sanitized). When the number changes and a folder is present, the folder is renamed and `folder_name` is updated in SQLite. Description is metadata only and is not part of the folder name.
_Avoid_: path, title, display name

**Срок**:
An optional date on a Task (no time of day) when the work should be done. Distinct from an Event.
_Avoid_: reminder, event, deadline (as a separate entity)

**Event** (событие):
A calendar record (text, local date/time, repeat rule, optional Event color, optional sound file) that may be linked to a Task. The text is markdown without images, not HTML. Not Срок and not a notification toast; the Calendar window is where occurrences are browsed. The UI never says «серия» — delete is «Удалить событие»; snooze («Напомнить через») delays a ping and is not a second entity. On the task tab the same question confirms deletion; with no row selected the page asks to choose an event. An archived task has no events and no buttons on that page. If the Event has no sound file, the ping uses the melody from settings.
_Avoid_: reminder, серия, срок, toast, notification (the UI chrome), HTML

**Сегодня**:
The calendar date of the system clock; the month grid fills that cell with a light theme-accent wash.
_Avoid_: текущий день, Выбранный день

**Выбранный день**:
The calendar cell the user clicked; the day pane shows that date and may differ from Сегодня.
_Avoid_: текущий день, Сегодня

**Event color** (цвет события):
An optional color on the Event itself, drawn from the same palette as **Цвет заявки**. Not Priority and not **Цвет заявки**.
_Avoid_: Priority, Цвет заявки, inherited color

**Hidden** (скрытая):
A task flag: in the default view the task is omitted; in «Скрытые» mode only hidden active tasks are listed. Mutually exclusive with archive browsing mode.
_Avoid_: archived (different concept), deleted, inactive

**Notes file** (файл заметок):
An optional `Notes.txt` in the task folder with a dated header, created only on explicit request (setting or checkbox), not merely because a folder was created; paired with a Link named «Заметки» pointing at the absolute path. Unavailable when the task has no folder. Existing `Notes.txt` is never overwritten.
_Avoid_: memo, comment, description (task metadata)

**Source file** (файл источника):
A file of a Source item that, after download, lives in a dedicated folder inside the Task folder. On the task tab, a double-click opens that file with the default program; if there is none, the operator picks a program once for that file and the choice is not stored. «Открыть папку» opens the source-files folder. Distinct from Link, Notes file, and inline images.
_Avoid_: attachment (as a Task field), Link, Notes file

**Priority** (приоритет):
An integer urgency score on a task from 0 (critical) to 10 (calm). Distinct from **Цвет заявки**.
_Avoid_: severity, importance, rank, color

**Цвет заявки**:
Цвет, который оператор ставит на заявку; рисуется фоном строки.
_Avoid_: приоритет, цвет статуса, подсветка срока, Task Color

**Description** (описание):
The Task's markdown body. On Import or Refresh from source it may be wholly replaced from a Source item. On a **Вкладка заявки**, Описание of a Task with a source link uses the same viewer as the editor and stays read-only: pictures, links, and opening a related task work, the text can be selected and copied in either view, and the text is not edited (a task checkbox does not flip). The operator's notes stay in Comment. A Task without a source link still edits Описание there. The stored markdown changes on an explicit save, on Import, and on Refresh from source — not when the tab opens. An archived task's Описание and Comment use that same read-only viewer.
_Avoid_: comment, HTML

**Comment** (комментарий):
Personal markdown notes on a Task. Never filled from a Source item and never overwritten by Refresh from source. Distinct from the optional Notes file on disk.
_Avoid_: notes, description, memo, HTML

**Image** (картинка):
A picture file in `.images` referenced by Description and Comment. Not a Source file. On-screen size is not part of the image.
_Avoid_: Source file

**Source module** (модуль источника):
An optional in-process plugin that reads external work items while TaskManager runs. Without installed/enabled modules, locally created Tasks work as usual; Import / Refresh from source are unavailable.
_Avoid_: integration, connector, ticket API

**Source item** (элемент источника):
A record in an external system before it becomes a Task.
_Avoid_: заявка, Task, ticket (for the external object)

**Workflow status** (статус работы):
Closed local set on a Task without a source link: Новая, В работе, Ждёт, Готово, Отменена. Independent of Archive; not shown or edited when the Task has a source link.
_Avoid_: Source status, archive, Task status

**Source status** (статус источника):
A Source module catalog entry (`id` + label; `default_selected` for Import filters). On a linked Task, also the read-only snapshot of that id/label written on Import and Refresh from source (not background sync).
_Avoid_: Workflow status, archive

**Цвет статуса**:
Необязательный цвет id статуса источника; задаётся отдельно для каждого модуля и рисуется меткой у подписи, когда подсветка этого модуля включена.
_Avoid_: статус работы, Workflow status, Цвет статуса работы, цвет заявки, Priority

**Цвет статуса работы**:
Необязательный цвет одного из пяти статусов работы; задаётся в настройках и рисуется кружком у подписи, когда подсветка включена. Только у заявки без источника.
_Avoid_: цвет статуса, Цвет статуса, цвет заявки, Priority

**Source priority** (приоритет источника):
A catalog entry from a Source module whose `mapped_priority` is already on the Task **Priority** scale (0..10). Used when mapping a Source item into a Task; not a separate Task field.
_Avoid_: severity, Razr-native priority id as Task priority

**Module registry** (реестр модулей):
SQLite rows for installed Source modules (id, GitHub repo, display name, enabled, version, update descriptor). Credentials stay in `source_credentials`; the registry is not `settings.json`.
_Avoid_: settings list, plugin folder alone as source of truth

**Import**:
Bringing a Source item into the current Project as a Task. The single path snapshots the item into the create-Task dialog; the bulk path creates Tasks from snapshots without that dialog (settings defaults for folder/notes; honors «Скачать файлы…»). Several source ids in «По номеру» take the bulk path; one id still opens the create-Task dialog. That option writes Source files into the dedicated folder inside the Task folder and creates the Task folder if it is missing. A Source item is already imported when the Project has a Task with the same `(source_module_id, external_id)` (any status/hidden). Status/priority catalogs are session-cached by the host; on catalog failure Import shows an error and does not call `list_items`.
_Avoid_: sync, clone

**Refresh from source**:
A manual overwrite of the mapped Task fields from the Source item. Comment is never overwritten. Priority is overwritten from Source priority unless the operator chose to keep Priority on the Task. Source files are downloaded when the «Скачать файлы источника» checkbox is enabled in the confirmation dialog (enabled by default).
_Avoid_: sync, pull all

**История**:
Последовательность событий элемента источника (дата, имя пользователя, статус, комментарий), снимаемая при Импорте и «Обновить из источника». По умолчанию новые сверху; кнопка на странице переключает на старые сверху и не переписывает снимок. Картинка в записи — это файл источника, на экране он ведёт себя как картинка в тексте заявки. Файл комментария, который не картинка, — это тоже файл источника в той же папке; в записи он ссылка, двойной щелчок её открывает. Страница только для просмотра и только у заявки с источником.
_Avoid_: журнал, лог, изменения, аудит, комментарий

**Заметки версии**:
Текст для пользователя о том, что появилось или исправлено в версии.
_Avoid_: описание для разработчика, changelog
