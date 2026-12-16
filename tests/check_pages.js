// Every script the dashboard's pages run parses: dashboard/static/*.js and the <script> blocks inside its .html pages.
// A syntax error there blanks a whole page (11 Dec: a line break inside a string), so CI checks it before anything else.
//   node tests/check_pages.js
const fs = require("fs"), path = require("path"), vm = require("vm");
const dir = path.join(__dirname, "..", "dashboard", "static");
let bad = 0, n = 0;
const check = (what, code) => {
  n++;
  try { new vm.Script(code, { filename: what }); }
  catch (e) { bad++; console.log(`  FAIL ${what}: ${e.message}`); }
};
for (const f of fs.readdirSync(dir).sort()) {
  const p = path.join(dir, f);
  if (f.endsWith(".js")) check(f, fs.readFileSync(p, "utf8"));
  if (f.endsWith(".html")) {
    const re = /<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g;
    let m, i = 0;
    while ((m = re.exec(fs.readFileSync(p, "utf8")))) check(`${f} (script ${++i})`, m[1]);
  }
}
console.log(`  ${n} page scripts checked`);
console.log(`RESULT: ${bad} failure(s)`);
process.exit(bad ? 1 : 0);
