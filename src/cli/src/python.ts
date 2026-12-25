import { spawnSync } from 'node:child_process';
import { accessSync, constants, lstatSync, realpathSync, statSync } from 'node:fs';
import { delimiter, isAbsolute, join, resolve } from 'node:path';
import { allowedEnv } from './library/backends.ts';
import { pluginRoot } from './paths.ts';

/**
 * The one place the `aw` CLI finds a Python 3 for the plugin's own scripts. It follows bin/aw-python: try
 * python3, python, then the Windows launcher `py -3`; a candidate counts only when `--version` exits 0 and
 * prints Python 3.<minor> with minor at least MIN_PYTHON_MINOR (the same minimum as MIN_PYTHON in
 * scripts/setup_checks.py). That skips the Microsoft Store stub Windows ships as python.exe.
 */
export type PythonCommand = { command: string; args: string[] };

export const MIN_PYTHON_MINOR = 9;
const CANDIDATES: PythonCommand[] = [
  { command: 'python3', args: [] },
  { command: 'python', args: [] },
  { command: 'py', args: ['-3'] },
];
const PROBE_TIMEOUT_MS = 15000;

/** True when `--version` output names Python 3 at the minimum minor or newer. */
export function isSupportedPythonVersion(output: string): boolean {
  const match = output.match(/Python 3\.(\d+)/u);
  return match !== null && Number(match[1]) >= MIN_PYTHON_MINOR;
}

/** UTF-8 mode for the child: Hebrew text files must read and write the same on Windows as elsewhere. */
export function pythonEnv(env: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  return { ...env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' };
}

/** The whole path of a program on PATH, never one in the folder the command runs in: Windows looks there first, and a program planted beside an article
 * would run. A PATH entry that is not a whole path (`.`) is left out for the same reason. */
export function programPath(name: string, env: NodeJS.ProcessEnv = process.env): string | undefined {
  const windows = process.platform === 'win32';
  const here = realpathSync(process.cwd()); const real = (folder: string): string => { try { return realpathSync(folder); } catch { return folder; } };
  const endings = windows ? (env.PATHEXT ?? '.COM;.EXE').split(';').filter((end) => /^\.(?:com|exe)$/iu.test(end)) : [''];
  for (const folder of pathKey(env).split(delimiter).map((entry) => entry.replace(/^"(.*)"$/u, '$1'))) {
    if (!isAbsolute(folder) || real(folder) === here) continue;
    for (const end of endings) {
      const file = join(folder, `${name}${end}`);
      try {
        // the Microsoft Store's python.exe is a link that cannot be followed, only started
        if (windows) { if (lstatSync(file).isDirectory()) continue; } else { if (!statSync(file).isFile()) continue; accessSync(file, constants.X_OK); }
        return file;
      } catch { /* not here */ }
    }
  }
  return undefined;
}

const cache = new Map<string, PythonCommand | null>();

/** Forget what was found (tests change PATH between cases). */
export function resetPythonCache(): void { cache.clear(); }

function pathKey(env: NodeJS.ProcessEnv): string { return env.PATH ?? env.Path ?? ''; }

/** The first working Python 3 on this PATH, or null. The answer is cached per PATH value. */
export function discoverPython(env: NodeJS.ProcessEnv = process.env): PythonCommand | null {
  const key = pathKey(env);
  if (cache.has(key)) return cache.get(key) ?? null;
  let found: PythonCommand | null = null;
  for (const candidate of CANDIDATES) {
    const program = programPath(candidate.command, env);
    if (!program) continue;
    const result = spawnSync(program, [...candidate.args, '--version'], { encoding: 'utf8', env, timeout: PROBE_TIMEOUT_MS, windowsHide: true });
    if (result.error || result.status !== 0) continue;
    if (isSupportedPythonVersion(`${result.stdout ?? ''}${result.stderr ?? ''}`)) { found = candidate; break; }
  }
  cache.set(key, found);
  return found;
}

/** Like discoverPython, but a plain error line when there is none. */
export function requirePython(env: NodeJS.ProcessEnv = process.env): PythonCommand {
  const found = discoverPython(env);
  if (!found) throw new Error(`ERROR python: Python 3.${MIN_PYTHON_MINOR} or newer was not found on this computer. Run /academic-writer:setup to install it.`);
  return found;
}

/** The program and arguments that run `script` (with its own arguments) under the discovered Python. */
export function pythonInvocation(script: string, args: string[], env: NodeJS.ProcessEnv = process.env): { command: string; args: string[] } {
  const python = requirePython(env);
  return { command: python.command, args: [...python.args, script, ...args] };
}
/** The same with the whole path of the program, which is what is started. */
export function pythonProgram(script: string, args: string[], env: NodeJS.ProcessEnv = process.env): { command: string; args: string[] } {
  const run = pythonInvocation(script, args, env);
  return { ...run, command: programPath(run.command, env) ?? run.command };
}
/** Runs one of the plugin's scripts from the plugin's own folder, so every path in `args` must be a whole one. */
export function runScript(script: string, args: string[]): { status: number; stdout: string; stderr: string; error?: Error } {
  const env = allowedEnv(process.env, 'script');
  const folder = resolve(pluginRoot(), 'scripts');
  const run = pythonProgram(join(folder, script), args, env);
  const { status, stdout, stderr, error } = spawnSync(run.command, run.args, { cwd: folder, env: pythonEnv(env), encoding: 'utf8', maxBuffer: 1 << 28, windowsHide: true });
  return { status: status ?? 1, stdout: stdout ?? '', stderr: stderr ?? '', ...(error ? { error } : {}) };
}
