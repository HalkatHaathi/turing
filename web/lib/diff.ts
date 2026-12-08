export type Line = { kind: "add" | "del" | "ctx" | "hunk"; old?: number; next?: number; text: string };
export type FileDiff = { path: string; added: number; removed: number; lines: Line[] };

// A unified diff, as `git diff` prints it, split into files and numbered lines.
export function parse(patch: string): FileDiff[] {
  return patch.split(/^diff --git /m).slice(1).map((chunk) => {
    const lines: Line[] = [];
    let old = 0, next = 0, inHunk = false, added = 0, removed = 0;
    for (const raw of chunk.split("\n").slice(1)) {
      const hunk = raw.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)/);
      if (hunk) { old = +hunk[1]; next = +hunk[2]; inHunk = true; lines.push({ kind: "hunk", text: raw }); continue; }
      if (!inHunk || raw.startsWith("\\")) continue;
      if (raw.startsWith("+")) { lines.push({ kind: "add", next: next++, text: raw.slice(1) }); added++; }
      else if (raw.startsWith("-")) { lines.push({ kind: "del", old: old++, text: raw.slice(1) }); removed++; }
      else if (raw !== "" || lines.length) lines.push({ kind: "ctx", old: old++, next: next++, text: raw.slice(1) });
    }
    while (lines.length && lines[lines.length - 1].kind === "ctx" && lines[lines.length - 1].text === "") lines.pop();
    const path = chunk.split("\n")[0].match(/ b\/(.*)$/)?.[1] ?? chunk.split("\n")[0];
    return { path, added, removed, lines };
  });
}
