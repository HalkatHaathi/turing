# Our own editor and terminal, drawn by the app

The editor and terminal used to be code-server in a frame. It could not be split into separate **Panes** or made to look like the rest of the app, so the app now draws its own file tree, editor and terminal, and the **Sandbox** supplies only file contents and the terminal's data stream. code-server stays, opened in its own browser tab.

## Considered Options

Restyling code-server was cheaper, but its terminal and file tree cannot be placed as independent Panes.

## Consequences

The Host gains routes that read and write Sandbox files, limited to the **Task**'s creator. The terminal needs no server or port in the Sandbox: the Host speaks the WebSocket itself and runs the shell through `docker exec`, so nothing the Sandbox serves runs on the app's own address for it.
