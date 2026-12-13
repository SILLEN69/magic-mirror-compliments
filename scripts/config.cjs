// Parse the user's file without running it. Only insert into config.modules.
const fs = require("node:fs");
const path = require("node:path");
const [file, output] = process.argv.slice(2);
const acorn = require(require.resolve("acorn", {paths: [path.dirname(file), __dirname]}));
const options = {ecmaVersion: 2020};
const text = fs.readFileSync(file, "utf8");
const fields = (obj, key) => {
  if (obj?.type !== "ObjectExpression" || obj.properties.some(p => p.type !== "Property" || p.computed))
    throw Error("Kan inte ändra en dynamisk konfiguration automatiskt.");
  const found = obj.properties.filter(p => (p.key.name ?? p.key.value) === key);
  if (found.length !== 1 || found[0].kind !== "init") throw Error("Kontrollera fältet " + key);
  return found[0].value;
};
const targets = require("../examples/modules.js").filter(item => item.module.startsWith("MMM-"));
const names = targets.map(m => m.module);

function read(source) {
  const tree = acorn.parse(source, options);
  const config = tree.body.flatMap(s => s.declarations || []).find(d => d.id.name === "config");
  const list = fields(config?.init, "modules");
  if (list.type !== "ArrayExpression") throw Error("Förväntade en vanlig modules-lista.");
  const modules = list.elements.map(entry => {
    const name = fields(entry, "module");
    if (typeof name.value !== "string") throw Error("Dynamiskt modulnamn.");
    return name.value;
  });
  return {modules, start: list.start + 1};
}

const {modules, start} = read(text);
if (names.some(name => modules.includes(name))) throw Error("Jarvis finns redan i config.js.");
const eol = text.includes("\r\n") ? "\r\n" : "\n";
const insert = targets.map(m => eol + "    " + JSON.stringify(m) + ",").join("");
const result = text.slice(0, start) + insert + text.slice(start);
if (JSON.stringify(read(result).modules) !== JSON.stringify([...names, ...modules]))
  throw Error("Modullistan kunde inte verifieras.");
fs.writeFileSync(output, result, {flag: "wx", mode: 0o600});
