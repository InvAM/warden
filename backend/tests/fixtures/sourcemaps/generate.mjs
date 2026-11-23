// Regenerates the committed source map fixtures (dist/ + stacks.json).
//
//   cd backend/scripts/.tools && npm install esbuild@0.25.10 terser@5.44.0
//   (cd backend/scripts/.sentry-cli/v3 && npm install @sentry/cli@3.8.0)   # for the debug-id fixture
//   node backend/tests/fixtures/sourcemaps/generate.mjs
//
// Every bundle is executed in a V8 context with a fake URL so `stacks.json` holds real minified frames.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const here = path.dirname(fileURLToPath(import.meta.url));
const backend = path.resolve(here, "../../..");
const require = createRequire(path.join(backend, "scripts/.tools/package.json"));
const esbuild = require("esbuild");
const { minify } = require("terser");

const dist = path.join(here, "dist");
fs.rmSync(dist, { recursive: true, force: true });
fs.mkdirSync(dist, { recursive: true });

// The vendored package must live under node_modules/ (the repo ignores node_modules, so copy it in).
const nm = path.join(here, "src/node_modules/tiny-format");
fs.mkdirSync(nm, { recursive: true });
fs.writeFileSync(path.join(nm, "package.json"), JSON.stringify({ name: "tiny-format", main: "index.js", type: "module" }));
fs.copyFileSync(path.join(here, "vendor/tiny-format.js"), path.join(nm, "index.js"));

const write = (rel, content) => {
  const file = path.join(dist, rel);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, content);
  return file;
};

async function bundle(outfile, sourcemap) {
  await esbuild.build({
    entryPoints: [path.join(here, "src/index.js")],
    bundle: true,
    minify: true,
    format: "iife",
    globalName: "App",
    sourcemap,
    sourcesContent: true,
    outfile: path.join(dist, outfile),
    absWorkingDir: here,
    logLevel: "warning",
  });
}

// 1. esbuild bundle with an external map.
await bundle("esbuild/app.min.js", "linked");
// 2. esbuild bundle with an inline (data URL) map.
await bundle("inline/app.inline.min.js", "inline");
// 3. the same bundle with debug ids injected by sentry-cli.
await bundle("debugid/app.min.js", "linked");
const cli = path.join(backend, "scripts/.sentry-cli/v3/node_modules/.bin", process.platform === "win32" ? "sentry-cli.cmd" : "sentry-cli");
execFileSync(cli, ["sourcemaps", "inject", path.join(dist, "debugid")], { stdio: "inherit", shell: process.platform === "win32" });

// 4. terser on a plain script (names in the map).
const standaloneSrc = fs.readFileSync(path.join(here, "src/standalone.js"), "utf8");
const terserOut = await minify(
  { "src/standalone.js": standaloneSrc },
  { sourceMap: { filename: "standalone.min.js", url: "standalone.min.js.map", includeSources: true }, mangle: { toplevel: true } },
);
write("terser/standalone.min.js", terserOut.code);
write("terser/standalone.min.js.map", terserOut.map);

// 5. index map: two generated sections (esbuild output + terser output on line 2).
{
  const a = fs.readFileSync(path.join(dist, "esbuild/app.min.js"), "utf8").replace(/\n\/\/# sourceMappingURL=.*\n?$/, "").trimEnd();
  const aMap = JSON.parse(fs.readFileSync(path.join(dist, "esbuild/app.min.js.map"), "utf8"));
  const b = terserOut.code.replace(/\n?\/\/# sourceMappingURL=.*$/, "");
  const bMap = JSON.parse(terserOut.map);
  const lines = a.split("\n").length;
  const indexMap = { version: 3, file: "combined.min.js", sections: [
    { offset: { line: 0, column: 0 }, map: aMap },
    { offset: { line: lines, column: 0 }, map: bMap },
  ] };
  write("index/combined.min.js", `${a}\n${b}\n//# sourceMappingURL=combined.min.js.map\n`);
  write("index/combined.min.js.map", JSON.stringify(indexMap));
}
fs.rmSync(path.join(here, "src/node_modules"), { recursive: true, force: true });

// Execute the bundles and record their stack traces in Sentry order (oldest frame first).
function framesOf(error) {
  const frames = [];
  for (const line of String(error.stack).split("\n").slice(1)) {
    const m = line.match(/^\s*at (?:(.+?) \()?(.+?):(\d+):(\d+)\)?$/);
    if (!m || !m[2].startsWith("http")) continue;
    frames.push({ function: m[1] || null, abs_path: m[2], lineno: Number(m[3]), colno: Number(m[4]) });
  }
  return frames.reverse();
}

function capture(files, call) {
  const context = vm.createContext({ globalThis: undefined, console });
  context.globalThis = context;
  for (const [file, url] of files) vm.runInContext(fs.readFileSync(path.join(dist, file), "utf8"), context, { filename: url });
  try {
    vm.runInContext(call, context);
  } catch (error) {
    return { type: error.name, value: error.message, frames: framesOf(error) };
  }
  throw new Error(`${call} did not throw`);
}

const base = "http://localhost:5173/assets";
const stacks = {
  esbuild_run: capture([["esbuild/app.min.js", `${base}/app.min.js`]], "App.run()"),
  esbuild_vendor: capture([["esbuild/app.min.js", `${base}/app.min.js`]], "App.runVendor()"),
  inline_run: capture([["inline/app.inline.min.js", `${base}/app.inline.min.js`]], "App.run()"),
  debugid_run: capture([["debugid/app.min.js", `${base}/app.min.js`]], "App.run()"),
  terser_checkout: capture([["terser/standalone.min.js", `${base}/standalone.min.js`]], "Standalone.checkout()"),
  index_run: capture([["index/combined.min.js", `${base}/combined.min.js`]], "App.run()"),
  index_checkout: capture([["index/combined.min.js", `${base}/combined.min.js`]], "Standalone.checkout()"),
};
const debugId = fs.readFileSync(path.join(dist, "debugid/app.min.js"), "utf8").match(/\/\/# debugId=([0-9a-f-]+)/)[1];
fs.writeFileSync(path.join(here, "stacks.json"), JSON.stringify({ debugId, stacks }, null, 2) + "\n");
console.log("fixtures written, debug id", debugId);
