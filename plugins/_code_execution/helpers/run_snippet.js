// Run one `runtime=nodejs` snippet on a native Windows install: node run_snippet.js <file>
// The code arrives in a file (see run_snippet.py), which is deleted once read.
// require() resolves from the working folder and top-level await works.
const fs = require("fs");
const path = require("path");
const { createRequire } = require("module");

const file = process.argv[2];
const source = fs.readFileSync(file, "utf8").replace(/^\uFEFF/, "");
try { fs.unlinkSync(file); } catch {}

const base = path.join(process.cwd(), "snippet.js");
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const snippet = { exports: {} };
const fail = (error) => { console.error(error); process.exitCode = 1; };
try {
    new AsyncFunction("require", "module", "exports", "__filename", "__dirname", source)(
        createRequire(base), snippet, snippet.exports, base, process.cwd()
    ).catch(fail);
} catch (error) {
    fail(error);
}
