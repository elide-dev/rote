'use strict';

const fs = require('node:fs');
const path = require('node:path');
const vscode = require('vscode');
const { Client, workerCommand } = require('./client');

function relativeJava(root, uri) {
  if (uri.scheme !== 'file' || !uri.fsPath.endsWith('.java')) return undefined;
  const relative = path.relative(root, uri.fsPath);
  if (path.isAbsolute(relative) || relative === '..' || relative.startsWith('..' + path.sep)) return undefined;
  return relative.split(path.sep).join('/');
}

class GraalFolder {
  constructor(folder, jar, log) {
    this.root = folder.uri.fsPath;
    this.jar = jar;
    this.log = log;
    this.version = 0;
    this.changes = new Map();
    this.subscriptions = [];
    const pattern = new vscode.RelativePattern(folder, '**/*.java');
    const selector = { scheme: 'file', language: 'java', pattern };
    this.status = vscode.languages.createLanguageStatusItem('rote.graal.' + folder.index, selector);
    this.status.name = 'Rote for Graal';
    this.status.command = { command: 'rote.graal.showLog', title: 'Show navigation log' };
    this.subscriptions.push(this.status,
      vscode.languages.registerDefinitionProvider(selector, {
        provideDefinition: (doc, pos, token) => this.query('definition', doc, pos, false, token)
      }),
      vscode.languages.registerReferenceProvider(selector, {
        provideReferences: (doc, pos, context, token) => this.query('references', doc, pos, context.includeDeclaration, token)
      }));
    const watcher = vscode.workspace.createFileSystemWatcher(pattern);
    const diskChanged = uri => {
      const file = relativeJava(this.root, uri);
      if (!file || file.split('/').includes('mxbuild')) return;
      if (vscode.workspace.textDocuments.some(doc => doc.uri.toString() === uri.toString() && doc.isDirty)) return;
      this.update(file, { method: 'refresh', file });
    };
    this.subscriptions.push(watcher, watcher.onDidCreate(diskChanged), watcher.onDidChange(diskChanged),
      watcher.onDidDelete(diskChanged));
    const model = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(folder, '**/{suite.py,.classpath,pom.xml}'));
    const reload = () => {
      clearTimeout(this.reloadTimer);
      this.reloadTimer = setTimeout(() => this.restart(), 500);
    };
    this.subscriptions.push(model, model.onDidCreate(reload), model.onDidChange(reload), model.onDidDelete(reload));
    this.restart();
  }

  setStatus(text, detail, severity = vscode.LanguageStatusSeverity.Information, busy = false) {
    this.status.text = 'Rote: ' + text;
    this.status.detail = detail;
    this.status.severity = severity;
    this.status.busy = busy;
  }

  restart() {
    this.client?.dispose();
    this.client = undefined;
    this.version++;
    this.changes.clear();
    const launch = Symbol();
    this.launch = launch;
    this.setStatus('opening Graal', this.root, vscode.LanguageStatusSeverity.Information, true);
    this.starting = (async () => {
      const config = vscode.workspace.getConfiguration('rote.graal');
      const command = await workerCommand(this.jar, this.root, config.get('javaHome'), config.get('nativeWorker'));
      if (launch !== this.launch) return;
      this.log.appendLine('Opening ' + this.root + ' with ' + command.exe);
      const stopped = e => {
        if (launch !== this.launch) return;
        this.client = undefined;
        this.log.appendLine(e.message);
        this.setStatus('unavailable', e.message, vscode.LanguageStatusSeverity.Error);
      };
      this.client = new Client(command, msg => {
        if (msg.event === 'ready') {
          this.summary = Number.isInteger(msg.files) ? msg.files + ' Java files in the workspace' : this.root;
          this.setStatus('ready', this.summary);
          this.log.appendLine(this.summary);
        }
      }, stopped, text => this.log.append(text));
      for (const doc of vscode.workspace.textDocuments) {
        if (doc.isDirty) this.documentChanged(doc);
      }
      this.flush();
    })().catch(e => {
      if (launch !== this.launch) return;
      this.log.appendLine(e.message);
      this.setStatus('unavailable', e.message, vscode.LanguageStatusSeverity.Error);
    });
  }

  update(file, message, saved = false) {
    // A save and a file watcher can arrive in the same tick. Deliver the latest
    // buffer state before asking the worker to reread this file from disk.
    const change = this.changes.get(file) || {};
    if (message.method === 'refresh' || saved) change.refresh = true;
    if (message.method !== 'refresh') change.buffer = message;
    this.changes.set(file, change);
    this.version++;
    clearTimeout(this.flushTimer);
    this.flushTimer = setTimeout(() => this.flush(), 100);
  }

  documentChanged(doc, closed = false, saved = false) {
    const file = relativeJava(this.root, doc.uri);
    if (!file) return;
    // VS Code can deliver the first edit before it updates TextDocument.isDirty.
    this.update(file, closed ? { method: 'close', file } :
      { method: 'change', file, text: doc.getText() }, saved);
  }

  flush() {
    if (!this.client) return;
    for (const [file, change] of this.changes) {
      if (change.buffer) this.client.send(change.buffer);
      if (change.refresh) this.client.send({ method: 'refresh', file });
    }
    this.changes.clear();
  }

  async query(method, doc, pos, includeDeclaration, token) {
    const file = relativeJava(this.root, doc.uri);
    if (!file) return;
    const documentVersion = doc.version;
    await this.starting;
    if (!this.client || token.isCancellationRequested || documentVersion !== doc.version) return;
    this.flush();
    const version = this.version;
    const client = this.client;
    const activity = Symbol();
    this.activity = activity;
    if (method === 'references') this.setStatus('finding references', file, vscode.LanguageStatusSeverity.Information, true);
    const result = await client.request({ method, file, line: pos.line, character: pos.character, includeDeclaration }, token);
    if (!result || version !== this.version || documentVersion !== doc.version || token.isCancellationRequested) {
      if (this.client === client && this.activity === activity) this.setStatus('ready', this.summary || this.root);
      return;
    }
    if (result.complete === false) {
      const message = result.message || 'Some source targets could not be resolved';
      if (this.activity === activity) this.setStatus('partial results', message, vscode.LanguageStatusSeverity.Warning);
      this.log.appendLine(method + ' ' + file + ': ' + message);
    } else if (this.activity === activity) {
      this.setStatus('ready', this.summary || this.root);
    }
    return (result.locations || []).map(location => {
      const uri = vscode.Uri.file(path.resolve(this.root, location.file));
      if (!relativeJava(this.root, uri)) throw new Error('Navigation result outside Graal workspace');
      return new vscode.Location(uri, new vscode.Range(location.line, location.character, location.endLine, location.endCharacter));
    });
  }

  dispose() {
    this.launch = undefined;
    clearTimeout(this.reloadTimer);
    clearTimeout(this.flushTimer);
    this.client?.dispose();
    this.subscriptions.forEach(s => s.dispose());
  }
}

function activate(context) {
  const log = vscode.window.createOutputChannel('Rote Graal Navigation');
  const folders = new Map();
  const sync = () => {
    const active = vscode.workspace.workspaceFolders || [];
    for (const [key, value] of folders) {
      if (!active.some(f => f.uri.toString() === key)) { value.dispose(); folders.delete(key); }
    }
    for (const folder of active) {
      const key = folder.uri.toString();
      if (!vscode.workspace.isTrusted || folder.uri.scheme !== 'file' || folders.has(key)) continue;
      if (['compiler/mx.compiler/suite.py', 'truffle/mx.truffle/suite.py'].every(f => fs.existsSync(path.join(folder.uri.fsPath, f)))) {
        folders.set(key, new GraalFolder(folder, context.asAbsolutePath('server.jar'), log));
      }
    }
  };
  const updateDocument = (doc, closed, saved) => folders.get(vscode.workspace.getWorkspaceFolder(doc.uri)?.uri.toString())?.documentChanged(doc, closed, saved);
  context.subscriptions.push(log, { dispose: () => folders.forEach(folder => folder.dispose()) },
    vscode.workspace.onDidChangeWorkspaceFolders(sync), vscode.workspace.onDidGrantWorkspaceTrust(sync),
    vscode.workspace.onDidChangeTextDocument(event => {
      if (event.contentChanges.length) updateDocument(event.document);
      else if (!event.document.isDirty) updateDocument(event.document, true);
    }),
    vscode.workspace.onDidCloseTextDocument(doc => updateDocument(doc, true)),
    vscode.workspace.onDidSaveTextDocument(doc => updateDocument(doc, true, true)),
    vscode.workspace.onDidChangeConfiguration(event => {
      if (event.affectsConfiguration('rote.graal')) folders.forEach(folder => folder.restart());
    }),
    vscode.commands.registerCommand('rote.graal.showLog', () => log.show()),
    vscode.commands.registerCommand('rote.graal.restart', () => folders.forEach(folder => folder.restart())));
  sync();
}

module.exports = { activate };
