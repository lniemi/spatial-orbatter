// Export ORBAT Mapper's symbology tables (src/symbology/standards) as the JSON files the
// plugin's symbol picker reads: plugin/resources/symbology/{2525d,app6d,2525e}.json.
//
//   node dev/symbology/export_orbat_mapper_tables.mjs [path/to/orbat-mapper]
//
// The .ts modules are object literals with type annotations; the annotations are removed
// and the rest runs as JavaScript. 2525E gets the common modifiers appended to every
// symbol set, as ORBAT Mapper's loader (src/symbology/standards.ts) does.
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const repo = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const source = join(process.argv[2] ?? join(repo, "..", "orbat-mapper"), "src", "symbology", "standards");
const target = join(repo, "plugin", "resources", "symbology");

function load(file) {
  const text = readFileSync(join(source, file), "utf8")
    .replace(/^import type .*$/gm, "")
    .replace(/export const (\w+)\s*:\s*(?:\w+|\{[^}]*\})\s*=/g, "exports.$1 =");
  const exports = {};
  new Function("exports", text)(exports);
  return exports;
}

const { ms2525d } = load("milstd2525.ts");
const { app6d } = load("app6d.ts");
const { ms2525e, ms2525eCommonModifiers: common } = load("milstd2525e.ts");
const ms2525eWithCommon = Object.fromEntries(
  Object.entries(ms2525e).map(([code, symbolSet]) => [
    code,
    {
      ...symbolSet,
      modifierOne: [...symbolSet.modifierOne, ...common.modifierOne],
      modifierTwo: [...symbolSet.modifierTwo, ...common.modifierTwo],
    },
  ]),
);

mkdirSync(target, { recursive: true });
for (const [name, data] of [
  ["2525d", ms2525d],
  ["app6d", app6d],
  ["2525e", ms2525eWithCommon],
]) {
  writeFileSync(join(target, `${name}.json`), JSON.stringify(data));
  console.log(name, Object.keys(data).length, "symbol sets");
}
copyFileSync(join(source, "LICENSE"), join(target, "LICENSE"));
