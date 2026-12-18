// Run after bun run build.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { join } from "node:path";

function page(route) {
  return readFileSync(join("dist", route, "index.html"), "utf8");
}
test("home exposes both language references and runnable examples", () => {
  const home = page("/");
  for (const href of [
    "/reference/specification/",
    "/reference/compiler-status/",
    "/playground/",
    "/docs/",
    "/blog/",
  ]) {
    assert.ok(home.includes('href="' + href + '"'), href);
  }
  assert.equal((home.match(/aria-controls="sample-/g) || []).length, 3);
});
test("local article remains readable without the CMS", () => {
  assert.match(page("/blog/"), /href="\/blog\/building-run\/"/);
  assert.match(page("/blog/building-run/"), /zig build bootstrap/);
});
test("all internal links on the primary pages resolve", () => {
  for (const path of ["/", "/docs/", "/blog/", "/blog/building-run/"]) {
    for (const [, href] of page(path).matchAll(/<a\s[^>]*?href="(\/[^"#?]*)"/g)) {
      assert.ok(existsSync(join("dist", href, "index.html")), path + " → " + href);
    }
  }
});
