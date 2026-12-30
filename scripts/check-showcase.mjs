// Run from the repository root. Without --stage this check is read-only.
import assert from "node:assert/strict";
import { lstatSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { Script } from "node:vm";

const stage = process.argv[2] === "--stage";
assert.equal(process.argv.length, stage ? 3 : 2, "Usage: node scripts/check-showcase.mjs [--stage]");
const source = "site/showcase";
const names = ["index.html", "icon.svg", "workspace.css", "demo.js", "workspace.js",
  "logic.html", "logic.css", "logic-data.js", "logic.js"];
for (const dir of ["site", source]) {
  assert(lstatSync(dir).isDirectory(), "Expected an unlinked directory: " + dir);
}
assert.deepEqual(readdirSync(source).sort(), [...names].sort(), "Unexpected showcase inventory");

const decode = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
const files = {};
for (const name of names) {
  const path = source + "/" + name;
  const stat = lstatSync(path);
  assert(stat.isFile() && stat.nlink === 1 && stat.size > 0, "Expected one regular file: " + path);
  files[name] = decode.decode(readFileSync(path));
}
const { "index.html": html, "logic.html": logic, "workspace.js": app, "demo.js": demo } = files;
for (const name of names.filter((n) => n.endsWith(".js"))) new Script(files[name], { filename: name });

// Pin the generated policy before any resource and load the in-memory API first.
const policy = "default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'; " +
  "object-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; " +
  "frame-src 'none'; worker-src 'none'; font-src 'none'";
for (const page of [html, logic]) {
  assert(page.startsWith('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">\n' +
    '<meta http-equiv="Content-Security-Policy" content="' + policy + '">'), "Unexpected showcase CSP");
}
assert.deepEqual(html.match(/<script\b[^>]*>/gi), [
  '<script defer="" src="demo.js">', '<script defer="" src="workspace.js">'
], "Expected the demo bootstrap followed by the workspace");
assert.deepEqual(logic.match(/<script\b[^>]*>/gi), [
  '<script defer="" src="logic-data.js">', '<script defer="" src="logic.js">'
], "Expected the computed scenes followed by the logic page");
assert(/window\.fetch\s*=\s*async\s*\(path,/.test(demo), "Missing in-memory API");
assert(!/\b\w*fetch\s*\(/i.test(demo), "The demo API must never forward requests");

// This repository is the only allowed external destination. SVG namespaces are identifiers.
const repo = "https://github.com/tonysuper666-creator/butler-os";
const repoLink = '<a href="' + repo + '" target="_blank" rel="noreferrer noopener">GitHub</a>';
const sourcesLink = '<a id="sources" href="' + repo + '/blob/main/docs/COMPARISON.md" target="_blank" rel="noreferrer noopener">Sources</a>';
const gapsLink = '<a id="gaps" href="' + repo + '/blob/main/docs/ROADMAP.md#gaps" target="_blank" rel="noreferrer noopener">See the gaps</a>';
const startsLink = '<a id="starts" href="' + repo + '/blob/main/docs/UPDATES.md#starts" target="_blank" rel="noreferrer noopener">Task start times</a>';
const local = { ...files, "index.html": html.replace(repoLink, "") };
for (const link of [repoLink, sourcesLink, gapsLink, startsLink]) {
  assert(local["logic.html"].includes(link), "Missing destination " + link);
  local["logic.html"] = local["logic.html"].replace(link, "");
}
const url = /\b(?:https?|wss?|ftp|file|mailto|javascript):|(?<!\\)\/\/[\w.\[]/i;
const network = /@import\b|\b(?:sendBeacon|serviceWorker|window\.open|location\.(?:assign|replace|href)|new\s+(?:SharedWorker|Worker|WebSocket|XMLHttpRequest))\b/i;
for (const name of names) {
  const body = local[name].replace(/(?:xmlns=|createElementNS\()["']http:\/\/www\.w3\.org\/2000\/svg["']/g, "");
  assert(!url.test(body) && !network.test(body), "Unexpected URL or network API in " + name);
}
// The logic page only reads the scenes shipped beside it. The demo needs its own window.fetch stub.
const logicNetwork = /\bfetch\b|\bimport\s*\(|\bnew\s+(?:Image|Audio|EventSource)\b|\blocation\s*=(?!=)|\.src\s*=/i;
for (const name of ["logic.html", "logic.js", "logic-data.js"]) {
  assert(!logicNetwork.test(files[name]), "Unexpected request in " + name);
}
const embed = /<(?:iframe|object|embed|base)\b|http-equiv\s*=\s*["']?refresh|\b(?:ping|action|srcset|poster)\s*=/i;
const unknownResource = /\b(?:src|href)\s*=(?!"(?:#[\w-]+|index\.html(?:\?lang=zh)?|logic\.html|icon\.svg|(?:workspace|logic)\.css|(?:demo|workspace|logic|logic-data)\.js)")/i;
for (const name of ["index.html", "logic.html"]) {
  assert(!embed.test(files[name]) && !unknownResource.test(local[name]), "Unexpected page resource in " + name);
}
for (const name of ["workspace.css", "logic.css"]) {
  assert(!/url\(\s*(?!["']?data:image\/svg\+xml,)/i.test(files[name]), "Unexpected CSS resource in " + name);
}
assert(!/<(?:script|foreignObject)\b|\bhref\s*=|\bon\w+\s*=/i.test(files["icon.svg"]), "Unexpected SVG content");

// Both the initial page and the localized footer must identify this as a fictional demo.
const en = "Daybook is a fictional product shown for illustration. Any resemblance to actual products is coincidental.";
const zh = "拾光为虚构产品，仅作演示。如有雷同，纯属巧合。";
assert(html.includes('<footer id="showcase">\n<strong id="showcase-mode">Offline demo</strong>\n' +
  '<span id="showcase-note">' + en + '</span>'), "Missing demo footer");
assert(app.includes('$("showcase-mode").textContent = tr("离线演示", "Offline demo")') &&
  app.includes('$("showcase-note").textContent = tr("' + zh + '", "' + en + '")'), "Missing localized disclosure");

assert(files["logic.js"].includes("The seats and jobs in the scenes are fictional.") &&
  files["logic.js"].includes("场景中的工位和任务均为虚构。"), "Missing disclosure on the logic page");

// Read the public verdicts without executing any page code.
const proof = JSON.parse(files["logic.js"].match(/const PROOF = (\{[^}]+\});/)?.[1] ?? "null");
const items = (prefix, n) => Array.from({ length: n }, (_, i) => prefix + String(i + 1).padStart(2, "0"));
const ids = [...items("R", 12), ...items("S", 15)];
const read = path => decode.decode(readFileSync(path)).replaceAll("**", "");
// Reconcile each observation with the original registration-hour chart.
const windows = JSON.parse(files["logic.js"].match(/const WINDOWS = (\{[^\n]+\});/)?.[1] ?? "null");
const chart = read("docs/images/task-starts.svg");
assert.deepEqual(windows.hours, [4, 8, 12, 16, 20, 24]);
for (const [group, mark] of [[windows.verified, "started"], [windows.unknown, "unconfirmed"]]) {
  assert.equal(group.size, chart.split('<use href="#' + mark + '"').length - 1);
  assert.equal(group.rows.length, windows.hours.length);
  for (const [i, pair] of group.rows.entries()) {
    if (i) assert(pair.every((n, j) => n >= group.rows[i - 1][j]), "Cumulative counts cannot decrease");
    const [closed, withdrawn, numbered, started] = pair;
    assert(pair.length === 4 && pair.every(n => Number.isInteger(n) && n >= 0));
    assert(closed + withdrawn <= group.size && started <= numbered && numbered <= group.size);
    if (!i) assert.equal(started, mark === "started" ? group.size : 0);
  }
}
const loopLabels = path => Array.from(read(path).matchAll(/<text [^>]*>([^<]+)<\/text>/g), m => m[1]).filter(t => !/^\d+$/.test(t));
const verdicts = new Map();
for (const zh of [false, true]) {
  const suffix = zh ? ".zh-CN.md" : ".md";
  const updates = "docs/UPDATES" + suffix;
  const lang = zh ? "zh" : "en";
  const desktop = "docs/images/loop-" + lang + ".svg", phone = "docs/images/loop-mobile-" + lang + ".svg";
  const cover = read("README" + suffix);
  assert(cover.includes('srcset="./' + phone + '"') && cover.includes('src="./' + desktop + '"'), "Missing loop image");
  assert.deepEqual(loopLabels(phone), loopLabels(desktop), "The two loop sizes must show the same steps, owners and outcomes");
  assert.equal(read(updates).split('<a id="starts"></a>').length, 2, "Expected one task start section in " + updates);
  const intro = cover.split("](./" + updates + "#starts)")[0].split("[").at(-1);
  const report = "https://tonysuper666-creator.github.io/butler-os/logic.html?lang=" + lang + "#timing";
  for (const doc of [updates, "README" + suffix]) assert(read(doc).includes("](" + report + ")"), "Missing comparison in " + doc);
  // Each row in both update logs must match the interactive chart, including the original groups.
  const section = read(updates).split('<a id="starts"></a>')[1].split(/^## /m)[0];
  const records = [...section.matchAll(/^\| ([^|]*) \| (\d+) h \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \|$/gm)];
  const groups = [windows.verified, windows.unknown];
  const views = [groups, [groups[0]], [groups[1]]];
  assert.equal(records.length, views.length * windows.hours.length, "Missing follow-up in " + updates);
  for (const [index, match] of records.entries()) {
    const i = index % windows.hours.length, view = Math.floor(index / windows.hours.length);
    const sum = fn => views[view].reduce((n, group) => n + fn(group), 0);
    const size = sum(g => g.size), closed = sum(g => g.rows[i][0]), dropped = sum(g => g.rows[i][1]);
    if (!view && i === windows.hours.length - 1) {
      assert.deepEqual(intro.match(/\d+/g)?.map(Number),
        [size, windows.hours[i], sum(g => g.rows[i][2]), sum(g => g.rows[i][3]), closed], "Check the latest counts in README" + suffix);
    }
    const group = ["", "&group=verified", "&group=unknown"][view];
    if (!i) assert(match[1].endsWith(" " + size + "](" + report.replace("#", group + "#") + ")"), updates);
    else assert.equal(match[1], "");
    assert.deepEqual(match.slice(2).map(Number), [windows.hours[i], sum(g => g.rows[i][2]), sum(g => g.rows[i][3]), closed, size - closed - dropped, dropped], updates);
  }
  const roadmap = read("docs/ROADMAP" + suffix);
  const labels = zh ? ["通过", "通过，仅隔离或回放", "没过", "缺证据"]
    : ["Passed", "Passed in isolation or replay only", "Failed", "No proof yet"];
  const rows = [...roadmap.matchAll(/^\| ([RS]\d+) \|.*\| ([^|]+) \|$/gm)];
  assert.deepEqual(rows.map(m => m[1]).sort(), ids, "Missing or duplicate acceptance item in ROADMAP" + suffix);
  for (const [, id, label] of rows) {
    const result = labels.indexOf(label);
    assert(result >= 0, "Unknown verdict for " + id);
    if (zh) assert.equal(result, verdicts.get(id), "Translation mismatch for " + id);
    else verdicts.set(id, result);
  }
  const withVerdict = code => ids.filter(id => verdicts.get(id) === code);
  const explained = anchor => {
    const section = roadmap.split(`<a id="${anchor}"></a>`)[1]?.split('<a id="')[0];
    assert(section, "Missing section #" + anchor + " in ROADMAP" + suffix);
    return [...section.matchAll(/^([RS]\d+) · /gm)].map(m => m[1]);
  };
  const failed = withVerdict(2);
  assert.deepEqual(explained("gaps").sort(), failed, "Failure explanations do not match the table");
  for (const id of explained("rechecked")) {
    assert.equal(verdicts.get(id), 1, "Recheck needs replay evidence for " + id);
  }
  const replay = withVerdict(1).length;
  const ok = withVerdict(0).length + replay, no = failed.length, open = withVerdict(3).length;
  assert.deepEqual(proof, { ok, no, open, replay }, "Logic page and ROADMAP disagree");
  const summary = zh ? `${ok} 项通过，${no} 项没过，${open} 项缺证据。通过的 ${ok} 项中，${replay} 项`
    : `${ok} passed, ${no} failed, ${open} lack evidence. ${replay} of the ${ok}`;
  for (const name of ["README", "docs/LOGIC", "docs/ROADMAP"]) {
    assert(read(name + suffix).includes(summary), "Incorrect acceptance summary in " + name + suffix);
  }
}

if (stage) {
  // Never merge into an existing output directory or re-read unchecked bytes.
  mkdirSync("_site");
  for (const name of names) writeFileSync("_site/" + name, files[name], { flag: "wx" });
}
console.log(stage ? "Showcase verified and staged." : "Showcase verified.");
