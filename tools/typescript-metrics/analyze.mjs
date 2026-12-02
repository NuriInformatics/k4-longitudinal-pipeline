import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import ts from "typescript";

const branches = new Set([
  ts.SyntaxKind.IfStatement,
  ts.SyntaxKind.ForStatement,
  ts.SyntaxKind.ForInStatement,
  ts.SyntaxKind.ForOfStatement,
  ts.SyntaxKind.WhileStatement,
  ts.SyntaxKind.DoStatement,
  ts.SyntaxKind.CatchClause,
  ts.SyntaxKind.CaseClause,
  ts.SyntaxKind.ConditionalExpression,
]);

const shortCircuits = new Set([
  ts.SyntaxKind.AmpersandAmpersandToken,
  ts.SyntaxKind.BarBarToken,
  ts.SyntaxKind.QuestionQuestionToken,
  ts.SyntaxKind.AmpersandAmpersandEqualsToken,
  ts.SyntaxKind.BarBarEqualsToken,
  ts.SyntaxKind.QuestionQuestionEqualsToken,
]);

export function analyzeFile(path, source) {
  if (!path.endsWith(".ts") && !path.endsWith(".tsx")) {
    return { path, status: "unsupported", loc: null, functions: null };
  }
  const file = ts.createSourceFile(path, source, ts.ScriptTarget.Latest);
  if (file.parseDiagnostics.length) {
    return { path, status: "parse_error", loc: null, functions: null };
  }
  return { path, status: "complete", loc: countLines(file), functions: functions(file) };
}

function countLines(file) {
  const lines = file.text.split(/\r\n|[\n\r\u{2028}\u{2029}]/u);
  const occupied = new Set();
  const stack = [file];
  while (stack.length) {
    const node = stack.pop();
    if (ts.isJSDoc(node) || node.kind === ts.SyntaxKind.EndOfFileToken) continue;
    if (node.kind > ts.SyntaxKind.LastToken) {
      for (const child of node.getChildren(file)) stack.push(child);
      continue;
    }
    const start = node.getStart(file);
    if (start >= node.end) continue;
    const first = file.getLineAndCharacterOfPosition(start).line;
    const last = file.getLineAndCharacterOfPosition(node.end - 1).line;
    for (let line = first; line <= last; line++) {
      if (lines[line].trim()) occupied.add(line);
    }
  }
  return occupied.size;
}

function functions(file) {
  const rows = [];
  function visit(node) {
    if (ts.isFunctionLike(node) && node.body) {
      const start = node.getStart(file);
      rows.push({
        function_key: `${start}:${node.end}`,
        name: node.name?.getText(file) ?? null,
        start_line: file.getLineAndCharacterOfPosition(start).line + 1,
        end_line: file.getLineAndCharacterOfPosition(node.end - 1).line + 1,
        cyclomatic_complexity: complexity(node.body),
      });
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
  return rows;
}

function complexity(body) {
  let score = 1;
  function visit(node) {
    if (ts.isFunctionLike(node)) return;
    const shortCircuit = ts.isBinaryExpression(node) && shortCircuits.has(node.operatorToken.kind);
    if (branches.has(node.kind) || shortCircuit) {
      score += 1;
    }
    ts.forEachChild(node, visit);
  }
  visit(body);
  return score;
}

function isSourceRecord(item) {
  return typeof item?.path === "string" && typeof item.source === "string";
}

function main() {
  try {
    const inputs = JSON.parse(readFileSync(0, "utf8"));
    if (!Array.isArray(inputs) || !inputs.every(isSourceRecord)) {
      throw new TypeError("Expected file records");
    }
    const files = inputs.map(({ path, source }) => analyzeFile(path, source));
    process.stdout.write(`${JSON.stringify({ tool: "typescript", tool_version: ts.version, files })}\n`);
  } catch {
    process.stderr.write("TypeScript metrics failed: expected valid JSON file records or an analyzable source.\n");
    process.exitCode = 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) main();
