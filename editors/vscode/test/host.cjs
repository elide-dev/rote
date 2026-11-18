// Loaded by VS Code's extension host through --extensionTestsPath.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {setTimeout: pause} = require('node:timers/promises');
const vscode = require('vscode');

const caller = 'compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/truffle/AbstractKnownTruffleTypes.java';
const runtime = 'truffle/src/com.oracle.truffle.compiler/src/com/oracle/truffle/compiler/TruffleCompilerRuntime.java';
const memory = 'sdk/src/org.graalvm.nativeimage/src/org/graalvm/nativeimage/UnmanagedMemory.java';
const factory = 'sdk/src/org.graalvm.word/src/org/graalvm/word/WordFactory.java';
const exportsMapper = 'sulong/projects/com.oracle.truffle.llvm.parser/src/com/oracle/truffle/llvm/parser/coff/PEExportSymbolsMapper.java';
const pair = 'sdk/src/org.graalvm.collections/src/org/graalvm/collections/Pair.java';
const visualizer = 'visualizer/IdealGraphVisualizer/';
const edgeFilter = visualizer + 'Graal/src/main/java/org/graalvm/visualizer/graal/filters/GraalEdgeColorFilter.java';
const abstractFilter = visualizer + 'Filter/src/main/java/org/graalvm/visualizer/filter/AbstractFilter.java';

function cursor(document, line, identifier) {
  const text = document.lineAt(line - 1).text;
  const column = text.indexOf(identifier);
  assert.ok(column >= 0, `Expected ${identifier} on line ${line}: ${text}`);
  return new vscode.Position(line - 1, column + 1);
}

async function locations(command, document, position) {
  const result = await vscode.commands.executeCommand(command, document.uri, position);
  return (result ?? []).map(item => ({
    path: vscode.workspace.asRelativePath(item.targetUri ?? item.uri),
    range: item.targetSelectionRange ?? item.range ?? item.targetRange,
  }));
}

async function definition(document, line, identifier, path, declarationLine, firstAnnotation = declarationLine) {
  const position = cursor(document, line, identifier);
  const found = await locations('vscode.executeDefinitionProvider', document, position);
  const targets = found.map(item => `${item.path}:${item.range.start.line + 1}-${item.range.end.line + 1}`);
  assert.ok(found.length > 0 && found.every(item => item.path === path && item.range.start.line + 1 >= firstAnnotation &&
      item.range.start.line + 1 <= declarationLine && item.range.end.line + 1 >= declarationLine),
    `${document.fileName}:${line} should resolve only to ${path}:${declarationLine}; received ${JSON.stringify(targets)}`);
}

async function references(document, line, included, excluded) {
  const found = await locations('vscode.executeReferenceProvider', document, cursor(document, line, 'resolveType'));
  const sites = found.filter(item => item.path === caller);
  const lines = sites.map(item => item.range.start.line + 1);
  for (const expected of included) {
    const position = cursor(document, expected, 'resolveType');
    assert.ok(sites.some(item => item.range.start.line === position.line && item.range.contains(position)),
      `Missing call token at ${expected}; received ${lines}`);
  }
  for (const unexpected of excluded) assert.ok(!lines.includes(unexpected), `Wrong overload at ${unexpected}; received ${lines}`);
}

async function editAndUndo(document, position, text, verify) {
  assert.equal(vscode.workspace.getConfiguration('files', document.uri).get('autoSave'), 'off');
  assert.equal(document.isDirty, false, 'The test expects a clean source document');
  const editor = await vscode.window.showTextDocument(document, {preview: false});
  const before = document.getText();
  assert.ok(await editor.edit(edit => edit.insert(position, text)));
  try {
    assert.equal(document.isDirty, true);
    await verify();
  } finally {
    await vscode.window.showTextDocument(document, {preview: false, preserveFocus: false});
    await vscode.commands.executeCommand('workbench.action.focusActiveEditorGroup');
    await vscode.commands.executeCommand('undo');
    // The renderer can acknowledge the command before the host receives the model change.
    const deadline = Date.now() + 5000;
    while (document.getText() !== before && Date.now() < deadline) await pause(20);
    assert.ok(document.getText() === before, `Undo restores ${document.fileName}`);
  }
}

exports.run = async function run() {
  const report = {version: vscode.version, passed: []};
  try {
    const folders = vscode.workspace.workspaceFolders;
    assert.equal(folders?.length, 1, 'Open the Graal root as the only workspace folder');
    const root = folders[0].uri;
    assert.equal(fs.realpathSync(root.fsPath), fs.realpathSync(process.env.ROTE_TEST_GRAAL_ROOT));
    for (const suite of ['compiler', 'truffle', 'sdk', 'substratevm', 'espresso', 'sulong']) {
      assert.equal((await vscode.workspace.fs.stat(vscode.Uri.joinPath(root, suite))).type, vscode.FileType.Directory);
    }
    const open = path => vscode.workspace.openTextDocument(vscode.Uri.joinPath(root, path));
    const app = await open(caller);
    assert.equal(app.languageId, 'java');
    const extension = vscode.extensions.getExtension('rote.graal-navigation');
    assert.ok(extension, 'Rote development extension is installed');
    const deadline = Date.now() + 30_000;
    while (!extension.isActive && Date.now() < deadline) await pause(100);
    assert.ok(extension.isActive, 'Opening Graal and a Java document activates the extension');
    report.passed.push('activated in complete Graal checkout');

    await definition(app, 67, 'resolveType', runtime, 336);
    await definition(app, 73, 'resolveType', runtime, 349);
    await references(app, 67, [67, 89], [73]);
    report.passed.push('compiler to Truffle definitions and overload-specific references');

    await definition(await open(memory), 87, 'unsigned', factory, 125, 124);
    report.passed.push('SDK nativeimage to word definition');
    await definition(await open(exportsMapper), 82, 'getLeft', pair, 122);
    report.passed.push('Sulong COFF parser to SDK collections definition');
    await definition(await open(edgeFilter), 42, 'AbstractFilter', abstractFilter, 30);
    report.passed.push('Ideal Graph Visualizer superclass definition across Maven modules');

    const api = await open(runtime);
    await editAndUndo(api, new vscode.Position(335, 0), '\n\n', async () => {
      await definition(app, 67, 'resolveType', runtime, 338);
    });
    await definition(app, 67, 'resolveType', runtime, 336);
    report.passed.push('untouched caller follows an unsaved declaration move and undo');

    const line = app.lineAt(66);
    const suffix = 'className)';
    const index = line.text.indexOf(suffix);
    assert.ok(index >= 0);
    await editAndUndo(app, new vscode.Position(66, index + suffix.length - 1), ', false', async () => {
      await definition(app, 67, 'resolveType', runtime, 349);
      await references(app, 67, [67, 73], [89]);
      await references(app, 89, [89], [67, 73]);
      report.passed.push('unsaved edit changes overload and both usage sets');
    });
    await definition(app, 67, 'resolveType', runtime, 336);
    await references(app, 67, [67, 89], [73]);
    report.passed.push('undo restores clean navigation');

    if (process.env.ROTE_TEST_SAVE_ROOT) {
      assert.equal(fs.realpathSync(root.fsPath), fs.realpathSync(process.env.ROTE_TEST_SAVE_ROOT));
      const before = api.getText();
      const beginning = new vscode.Position(335, 0);
      const offset = api.offsetAt(beginning);
      const editor = await vscode.window.showTextDocument(api, {preview: false});
      assert.ok(await editor.edit(edit => edit.insert(beginning, '\n\n')));
      assert.ok(await api.save());
      assert.equal(fs.readFileSync(api.uri.fsPath, 'utf8'), before.slice(0, offset) + '\n\n' + before.slice(offset));
      // A different process writes new contents while the save's notifications may still be in flight.
      const external = before.slice(0, offset) + '\n\n\n\n' + before.slice(offset);
      fs.writeFileSync(api.uri.fsPath, external);
      const deadline = Date.now() + 10_000;
      while (api.getText() !== external && Date.now() < deadline) await pause(50);
      assert.ok(api.getText() === external, 'VS Code reloaded the externally edited declaration');
      await definition(app, 67, 'resolveType', runtime, 340);
      report.passed.push('saved declaration superseded by an external edit in a disposable copy');
    }
  } catch (error) {
    report.error = String(error.stack ?? error);
    throw error;
  } finally {
    fs.writeFileSync(process.env.ROTE_TEST_REPORT, JSON.stringify(report, null, 2));
  }
};
