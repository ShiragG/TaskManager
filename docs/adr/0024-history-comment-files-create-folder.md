# A comment file creates the task folder

History download saves a comment picture and any other file attached to that comment, including when the task was created without a folder. The host downloads into a temporary directory first. If at least one file was saved, it creates the task folder without a template and moves the files into `files/`. A comment that is only text does not create a folder. An issue file that is not attached to a comment still waits for «Скачать файлы». A failure or cancel leaves the history snapshot in place and does not create the folder.

In the history record a picture stays a picture. Any other comment file is a link with the file name. Double-click opens that link. The source address is not stored.

**Status:** accepted

## Alternatives rejected

- Create the folder for every history snapshot — a text-only comment would leave an empty folder the operator did not ask for.
- Keep skipping the download until the operator creates a folder — the comment file would stay a name on screen with nothing on disk.
- Let the issue file create the same folder — that file is still behind «Скачать файлы».

## Consequences

- Import and «Обновить из источника» can set `has_folder` when a comment file is saved, even if creation asked for no folder.
- The history snapshot is already written before the download. A later failure does not remove it.
