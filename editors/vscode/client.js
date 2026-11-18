'use strict';

const { execFile, spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { createInterface } = require('node:readline');
const { promisify } = require('node:util');

const execute = promisify(execFile);

async function findJava(configuredHome, native) {
  const exe = process.platform === 'win32' ? 'java.exe' : 'java';
  const binary = home => path.join(home, 'bin', exe);
  const candidates = configuredHome ? [binary(configuredHome)] :
    [...[process.env.JAVA_HOME, process.env.JDK_HOME].filter(Boolean).map(binary), exe];
  if (!configuredHome && process.platform === 'darwin') {
    try {
      const { stdout } = await execute('/usr/libexec/java_home', ['-v', native ? '25' : '25+']);
      candidates.push(binary(stdout.trim()));
    } catch { /* Check the other candidates. */ }
  }
  if (!configuredHome && process.platform === 'linux') {
    const homes = await fs.readdir('/usr/lib/jvm').catch(() => []);
    candidates.push(...homes.sort().reverse().map(home => binary(path.join('/usr/lib/jvm', home))));
  }
  for (const java of new Set(candidates)) {
    try {
      const { stdout, stderr } = await execute(java, ['-XshowSettings:properties', '--list-modules'],
        { cwd: os.tmpdir(), timeout: 8000 });
      const version = Number(/^java\.base@(\d+)/m.exec(stdout)?.[1]);
      const home = /^\s*java\.home = (.+)$/m.exec(stderr)?.[1].trim();
      if ((native ? version === 25 : version >= 25) && /^jdk\.compiler@/m.test(stdout) && home) return { java, home };
    } catch { /* Continue searching for a full JDK. */ }
  }
  throw new Error('Graal navigation needs ' + (native ? 'JDK 25' : 'JDK 25 or newer') +
    '. Set rote.graal.javaHome to a full JDK installation.');
}

async function workerCommand(jar, root, javaHome, nativeWorker) {
  if (nativeWorker && !path.isAbsolute(nativeWorker)) throw new Error('rote.graal.nativeWorker must be an absolute executable path.');
  const { java, home } = await findJava(javaHome, Boolean(nativeWorker));
  return nativeWorker ? { exe: nativeWorker, args: ['-Djava.home=' + home, root] } :
    { exe: java, args: ['-jar', jar, root] };
}

// One ordered stream per checkout. Every buffer notification precedes queries for that version.
class Client {
  constructor(command, receive, stopped, log) {
    this.next = 1;
    this.pending = new Map();
    this.child = spawn(command.exe, command.args, { cwd: os.tmpdir(), stdio: ['pipe', 'pipe', 'pipe'] });
    this.child.stderr.setEncoding('utf8').on('data', log);
    const lines = createInterface({ input: this.child.stdout });
    lines.on('line', line => {
      try {
        const msg = JSON.parse(line);
        if (msg.id === undefined) return receive(msg);
        const request = this.pending.get(msg.id);
        if (request) {
          this.pending.delete(msg.id);
          request.resolve(msg);
        }
      } catch (e) {
        this.fail(new Error('Invalid response from navigation server: ' + e.message));
      }
    });
    this.stopped = stopped;
    this.child.on('error', e => this.fail(e));
    this.child.stdin.on('error', e => this.fail(e));
    this.child.on('close', (code, signal) => this.fail(new Error('Navigation server stopped (' + (signal || code) + ')')));
  }

  send(msg) {
    if (this.closed) throw new Error('Navigation server is closed');
    this.child.stdin.write(JSON.stringify(msg) + '\n');
  }

  request(msg, token) {
    if (token.isCancellationRequested) return Promise.resolve(undefined);
    const id = this.next++;
    return new Promise((resolve, reject) => {
      const cancel = token.onCancellationRequested(() => {
        if (!this.pending.delete(id)) return;
        if (!this.closed) this.send({ method: 'cancel', id });
        cancel.dispose();
        resolve(undefined);
      });
      this.pending.set(id, {
        resolve: result => { cancel.dispose(); resolve(result); },
        reject: error => { cancel.dispose(); reject(error); }
      });
      try { this.send({ ...msg, id }); }
      catch (e) { this.pending.get(id)?.reject(e); this.pending.delete(id); }
    });
  }

  fail(error) {
    if (this.closed) return;
    this.dispose();
    this.stopped(error);
  }

  dispose() {
    if (this.closed) return;
    this.closed = true;
    for (const request of this.pending.values()) request.resolve(undefined);
    this.pending.clear();
    this.child.stdin.end();
    this.child.kill();
  }
}

module.exports = { Client, workerCommand };
