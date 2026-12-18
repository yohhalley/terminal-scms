// D-119: checks on the committed bundle after `npm run build`.
// - It must be inlinable: equipment_live_tags._script_source() refuses "</script" and "<!--".
// - Prints the raw and gzip size for the PR (D-119 C2).
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const path = new URL("../../execution/static/execution/react_console_spike.js", import.meta.url);
const source = readFileSync(path, "utf8");
const problems = [];
if (source.toLowerCase().includes("</script")) problems.push('contains "</script"');
if (source.includes("<!--")) problems.push('contains "<!--"');
if (source.length < 1000) problems.push("looks like the placeholder, not a build");
const raw = Buffer.byteLength(source);
const gzip = gzipSync(source, { level: 9 }).length;
console.log(`react_console_spike.js: ${raw} bytes raw, ${gzip} bytes gzip (level 9)`);
if (problems.length) {
  console.error(`react_console_spike.js cannot be inlined: ${problems.join(", ")}`);
  process.exit(1);
}
