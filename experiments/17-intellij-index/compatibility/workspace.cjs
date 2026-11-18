// Read the same immutable workspace pages as IDEA via the portable JVM CLI.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const vscode = require('vscode');

exports.run = async function () {
  const config = JSON.parse(fs.readFileSync(process.env.ROTE_PROBE_SPEC, 'utf8'));
  const root = vscode.workspace.workspaceFolders[0].uri;
  for (const q of config.queries) {
    const result = JSON.parse(execFileSync(config.cli, ['workspace', root.fsPath, config.repository,
      config.manifest, config.cache, path.relative(root.fsPath, q.path), String(q.line), String(q.column),
      q.gotoOnly ? 'definition' : 'usages'], {encoding: 'utf8'}));
    assert.equal(result.manifest, config.manifest);
    assert.equal(result.target, q.expected);
    const span = result.definition.source.span;
    assert.equal(span.begin[0], q.definitionLine);
    const document = await vscode.workspace.openTextDocument(vscode.Uri.file(result.sourcePath));
    assert.ok(document.lineAt(span.begin[0] - 1).text.trim().length);
    if (q.expectedUsages) {
      assert.equal(result.complete, !config.partial);
      assert.deepEqual(result.usages.map(s => [s.file,s.line]).sort(), q.expectedUsages.sort());
    }
  }
  fs.writeFileSync(config.result, config.manifest);
};
