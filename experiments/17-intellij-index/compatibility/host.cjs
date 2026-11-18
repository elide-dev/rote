// Extension-host interoperability probe over the exact attachment opened by the IDEA fixture.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vscode = require('vscode');

exports.run = async function () {
  const work = process.env.ROTE_FIXTURE;
  const index = path.join(work, 'library-rote-index.jar');
  const digest = createHash('sha256').update(fs.readFileSync(index)).digest('hex');
  assert.equal(digest, process.env.ROTE_INDEX_SHA);
  for (const [parameters, line] of [['int,int', 7], ['int,int,int', 8]]) {
    const symbol = `demo.Calls#select(${parameters})`;
    const rows = JSON.parse(execFileSync(process.env.ROTE_CLI, ['query',
      path.join(work, 'library.jar'), index, 'references', symbol], {encoding: 'utf8'}));
    assert.equal(rows.length, 1);
    const row = rows[0];
    assert.equal(row.file, 'demo/Covered.java');
    assert.equal(row.line, line);
    const uri = vscode.Uri.joinPath(vscode.workspace.workspaceFolders[0].uri, 'src', row.file);
    const doc = await vscode.workspace.openTextDocument(uri);
    assert.equal(doc.lineAt(line - 1).text.slice(row.column - 1, row.column - 1 + row.length), 'select');
  }
  fs.writeFileSync(process.env.ROTE_RESULT, digest);
};
