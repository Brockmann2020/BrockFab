import path from "node:path";

const identifier = /(?<![\w./-])[A-Z]{1,6}-\d+[a-z]?(?![\w/-]|\.\w)/g;
const protectedText = /`+[^`]+`+|!?\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])?|https?:\/\/\S+|<[^>]*>/g;

function slug(title) {
  return title.toLowerCase().trim().replace(/[^\p{L}\p{M}\p{N}_ -]/gu, "").replace(/ /g, "-");
}

// Index the full tree locally. The model chooses definitions and exceptions.
export function indexDocs(sources) {
  const candidates = [];
  const outline = {};
  const samples = {};
  const counts = {};
  for (const [file, body] of Object.entries(sources)) {
    const sections = outline[file] = {};
    let heading = "";
    let fence = "";
    let comment = false;
    for (const [i, line] of body.split("\n").entries()) {
      if (/^\s*(```|~~~)/.test(line)) {
        fence = fence ? "" : "yes";
        continue;
      }
      if (line.includes("<!--")) comment = true;
      if (comment) {
        if (line.includes("-->")) comment = false;
        continue;
      }
      if (fence || /^(?: {4}|\t)|^\s*\[[^\]]+\]:/.test(line)) continue;
      if (/^#{1,6} /.test(line)) {
        heading = slug(line.replace(/^#+ /, ""));
        sections[heading] = [];
        continue;
      }
      const masked = line.replace(protectedText, value => " ".repeat(value.length));
      for (const match of masked.matchAll(identifier)) {
        const id = match[0];
        const prefix = line.slice(0, match.index);
        if (/^\s*\|\s*[*_]*$/.test(prefix) || /^\s*(?:[-*]\s*)?\*\*$/.test(prefix)) {
          (sections[heading] ??= []).push(id);
        }
        candidates.push({file, i, heading, at: match.index, id});
        counts[id] = (counts[id] ?? 0) + 1;
        const family = id.split("-")[0];
        const examples = samples[family] ??= [];
        if (examples.length < 4) examples.push([file, i + 1, line.slice(Math.max(0, match.index - 50), match.index + 85)]);
      }
    }
  }
  return {candidates, outline, counts, samples};
}

export function linkEdits(index, sources, result) {
  const targets = new Map();
  for (const edit of result.edits) {
    const sections = index.outline[edit.path];
    const anchor = edit.new.replace(/^#/, "");
    if (!sections || (anchor && !Object.hasOwn(sections, anchor))) throw new Error("output");
    for (const id of edit.old.split(/[,\s]+/).filter(Boolean)) {
      if (targets.has(id)) throw new Error("output");
      targets.set(id, {file: edit.path, anchor});
    }
  }
  const lines = new Map();
  const unresolved = new Set();
  let total = 0;
  for (const {file, i, heading, at, id} of index.candidates.toReversed()) {
    const dest = targets.get(id);
    if (!dest) {
      unresolved.add(id);
      continue;
    }
    const original = sources[file].split("\n")[i];
    if (dest.file === file && (!dest.anchor || dest.anchor === heading ||
        /^\s*\|\s*[*_]*$/.test(original.slice(0, at)))) continue;
    if (!lines.has(file)) lines.set(file, sources[file].split("\n"));
    const rows = lines.get(file);
    const url = path.relative(path.dirname(file), dest.file) + (dest.anchor ? "#" + dest.anchor : "");
    rows[i] = rows[i].slice(0, at) + "[" + id + "](" + url + ")" + rows[i].slice(at + id.length);
    total++;
  }
  result.summary += "\n\nWorker scan: " + Object.keys(sources).length + " documents, " + total +
    " inserted links. Unmapped candidates: " + [...unresolved].sort().join(", ") +
    ". Skipped headings, code, existing links and same-section definitions.";
  return [...lines].map(([file, rows]) => ({path: file, old: sources[file], new: rows.join("\n")}));
}
