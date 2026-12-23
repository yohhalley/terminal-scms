// Checks on the committed OES React IIFE bundles after `npm run build`.
// - Each must be inlinable: template tags refuse "</script" and "<!--".
// - Prints raw and gzip sizes.
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

const BUNDLES = [
  "react_console_spike.js",
  "uns_explorer.js",
  "analytics_console.js",
];

let failed = false;
for (const name of BUNDLES) {
  const path = new URL(`../../execution/static/execution/${name}`, import.meta.url);
  const source = readFileSync(path, "utf8");
  const problems = [];
  if (source.toLowerCase().includes("</script")) problems.push('contains "</script"');
  if (source.includes("<!--")) problems.push('contains "<!--"');
  if (source.length < 1000) problems.push("looks like a placeholder, not a build");
  const raw = Buffer.byteLength(source);
  const gzip = gzipSync(source, { level: 9 }).length;
  console.log(`${name}: ${raw} bytes raw, ${gzip} bytes gzip (level 9)`);
  if (problems.length) {
    console.error(`${name} cannot be inlined: ${problems.join(', ')}`);
    failed = true;
  }
}
if (failed) process.exit(1);
