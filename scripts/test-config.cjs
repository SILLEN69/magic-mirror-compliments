const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const {spawnSync} = require("node:child_process");
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "jarvis-config-"));
const file = path.join(dir, "config.js");
const output = path.join(dir, "result.js");
const run = () => spawnSync(process.execPath, [path.join(__dirname, "config.cjs"), file, output]);
try {
  const sample = 'let config = { // modules: []\r\n  modules: [{module:"clock", config:{modules: []}},],\r\n};\r\nthrow Error("must not execute");';
  fs.writeFileSync(file, sample);
  const check = run();
  assert.equal(check.status, 0, check.stderr.toString());
  const patched = fs.readFileSync(output, "utf8");
  assert.equal(patched.replace(/\r\n    \{"module":"MMM-.*?,(?=\r\n|\[|\{)/g, ""), sample);
  assert.equal((patched.match(/"module":"MMM-/g) || []).length, 2);
  assert.equal(fs.readFileSync(file, "utf8"), sample);
  fs.unlinkSync(output);
  for (const invalid of [patched, "const config={modules: load()}", "let config={modules:[...a]}", "let config={modules:[],modules:[]}", "let config={modules:["]) {
    fs.writeFileSync(file, invalid);
    assert.notEqual(run().status, 0);
    assert.equal(fs.existsSync(output), false);
    assert.equal(fs.readFileSync(file, "utf8"), invalid);
  }
  console.log("Config checks passed.");
} finally {
  fs.rmSync(dir, {recursive: true, force: true});
}
