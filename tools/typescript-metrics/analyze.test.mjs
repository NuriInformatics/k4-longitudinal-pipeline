import assert from "node:assert/strict";
import { test } from "node:test";
import { analyzeFile } from "./analyze.mjs";

test("LOC excludes comments and blanks, including CRLF files", () => {
  const source = [
    "/** Documentation */",
    "const value = 1; // inline comment",
    "/* comment",
    "   still a comment */",
    "",
    "const template = `first",
    "",
    "third`;",
  ].join("\r\n");
  assert.equal(analyzeFile("sample.ts", source).loc, 3);
  assert.equal(analyzeFile("empty.ts", "// only a comment\n").loc, 0);
});

test("complexity counts runtime branches, not nested functions or type declarations", () => {
  const source = `
function sample(value: number): number;
function sample(value: number) {
  const nested = () => value > 0 ? 1 : 0;
  if (value > 1 && value < 5) return nested();
  switch (value) {
    case 0: return 0;
    default: return 1;
  }
}
`;
  const result = analyzeFile("sample.ts", source);
  assert.equal(result.status, "complete");
  assert.deepEqual(result.functions.map((row) => [row.name, row.cyclomatic_complexity]), [
    ["sample", 4],
    [null, 2],
  ]);
  assert.deepEqual(result.functions.map((row) => [row.start_line, row.end_line]), [[3, 10], [4, 4]]);
});

test("loop, catch, and short-circuit counts follow the pilot definition", () => {
  const source = `
function calculate(values: number[], initial = 0) {
  let total = initial;
  try {
    for (const value of values) total += value ?? 0;
    total ||= values?.length ?? 0;
  } catch {
    return 0;
  }
  return total;
}
`;
  assert.equal(analyzeFile("sample.ts", source).functions[0].cyclomatic_complexity, 6);
});

test("TSX preserves comment-like JSX text and flags syntax failures", () => {
  const source = `const View = () => (
  <div>
    // JSX text
    {/* comment only */}
  </div>
);`;
  const result = analyzeFile("view.tsx", source);
  assert.equal(result.status, "complete");
  assert.equal(result.loc, 6);
  assert.equal(result.functions[0].cyclomatic_complexity, 1);
  assert.deepEqual(analyzeFile("broken.ts", "const ="), {
    path: "broken.ts", status: "parse_error", loc: null, functions: null,
  });
  assert.equal(analyzeFile("file.js", "const a = 1;").status, "unsupported");
});
