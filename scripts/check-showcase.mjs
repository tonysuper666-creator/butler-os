// Run from the repository root. Without --stage this check is read-only.
import assert from "node:assert/strict";
import { lstatSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { Script } from "node:vm";

const stage = process.argv[2] === "--stage";
assert.equal(process.argv.length, stage ? 3 : 2, "Usage: node scripts/check-showcase.mjs [--stage]");
const source = "site/showcase";
const names = ["index.html", "icon.svg", "workspace.css", "demo.js", "workspace.js"];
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
const { "index.html": html, "workspace.js": app, "demo.js": demo } = files;
new Script(demo, { filename: "demo.js" });
new Script(app, { filename: "workspace.js" });

// Pin the generated policy before any resource and load the in-memory API first.
const policy = "default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'; " +
  "object-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; " +
  "frame-src 'none'; worker-src 'none'; font-src 'none'";
assert(html.startsWith('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">\n' +
  '<meta http-equiv="Content-Security-Policy" content="' + policy + '">'), "Unexpected showcase CSP");
assert.deepEqual(html.match(/<script\b[^>]*>/gi), [
  '<script defer="" src="demo.js">', '<script defer="" src="workspace.js">'
], "Expected the demo bootstrap followed by the workspace");
assert(/window\.fetch\s*=\s*async\s*\(path,/.test(demo), "Missing in-memory API");
assert(!/\b\w*fetch\s*\(/i.test(demo), "The demo API must never forward requests");

// The footer link is the only allowed external navigation. SVG namespaces are identifiers.
const repoLink = '<a href="https://github.com/tonysuper666-creator/butler-os" target="_blank" rel="noreferrer noopener">GitHub</a>';
const localHtml = html.replace(repoLink, "");
const url = /\b(?:https?|wss?|ftp|file|mailto|javascript):|(?<!\\)\/\/[\w.\[]/i;
const network = /@import\b|\b(?:sendBeacon|serviceWorker|window\.open|location\.(?:assign|replace|href)|new\s+(?:SharedWorker|Worker|WebSocket|XMLHttpRequest))\b/i;
for (const name of names) {
  const body = (name === "index.html" ? localHtml : files[name])
    .replace(/(?:xmlns=|createElementNS\()["']http:\/\/www\.w3\.org\/2000\/svg["']/g, "");
  assert(!url.test(body) && !network.test(body), "Unexpected URL or network API in " + name);
}
const embed = /<(?:iframe|object|embed|base)\b|http-equiv\s*=\s*["']?refresh|\b(?:ping|action|srcset|poster)\s*=/i;
const unknownResource = /\b(?:src|href)\s*=(?!"(?:#[\w-]+|index\.html\?lang=zh|icon\.svg|workspace\.css|demo\.js|workspace\.js)")/i;
assert(!embed.test(html) && !unknownResource.test(localHtml), "Unexpected page resource");
assert(!/url\(\s*(?!["']?data:image\/svg\+xml,)/i.test(files["workspace.css"]), "Unexpected CSS resource");
assert(!/<(?:script|foreignObject)\b|\bhref\s*=|\bon\w+\s*=/i.test(files["icon.svg"]), "Unexpected SVG content");

// Both the initial page and the localized footer must identify this as a fictional demo.
const en = "Daybook is a fictional product shown for illustration. Any resemblance to actual products is coincidental.";
const zh = "拾光为虚构产品，仅作演示。如有雷同，纯属巧合。";
assert(html.includes('<footer id="showcase">\n<strong id="showcase-mode">Offline demo</strong>\n' +
  '<span id="showcase-note">' + en + '</span>'), "Missing demo footer");
assert(app.includes('$("showcase-mode").textContent = tr("离线演示", "Offline demo")') &&
  app.includes('$("showcase-note").textContent = tr("' + zh + '", "' + en + '")'), "Missing localized disclosure");

if (stage) {
  // Never merge into an existing output directory or re-read unchecked bytes.
  mkdirSync("_site");
  for (const name of names) writeFileSync("_site/" + name, files[name], { flag: "wx" });
}
console.log(stage ? "Showcase verified and staged." : "Showcase verified.");
