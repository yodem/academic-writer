import { lstatSync, realpathSync } from 'node:fs';
import { basename, dirname, join, resolve, sep } from 'node:path';

let dataArgument: string | undefined;
let projectArgument: string | undefined;
export function setPathArguments(args: string[]): string[] {
  const rest: string[] = [];
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    if ((arg === '--data-dir' || arg === '--project-dir') && args[index + 1]) {
      if (arg === '--data-dir') dataArgument = args[index + 1];
      else projectArgument = args[index + 1];
      index += 1;
    } else rest.push(arg);
  }
  return rest;
}
export function dataDir(): string { if (!dataArgument) throw new Error('ERROR: --data-dir is required'); return resolve(dataArgument); }
export function projectDir(): string { if (!projectArgument) throw new Error('ERROR: --project-dir is required'); return resolve(projectArgument); }
// Non-throwing variant for `aw library`: --project-dir, else CLAUDE_PROJECT_DIR, else the current directory.
export function projectDirOr(): string { return resolve(projectArgument ?? process.env.CLAUDE_PROJECT_DIR ?? process.cwd()); }

/** Where a path really leads: links followed, for the part of it that exists. Undefined when it goes through a link to nothing, or cannot be told. */
export function realPath(path: string): string | undefined {
  try { return realpathSync(path); } catch (error) {
    // what was missing a moment ago and is there now, and is no link, was made by another command in between: it is where its name says
    const missing = (error as NodeJS.ErrnoException).code === 'ENOENT';
    try { const entry = lstatSync(path, { throwIfNoEntry: false }); if (entry && (entry.isSymbolicLink() || !missing)) return undefined; } catch { return undefined; } // a name below a file, or one that may not be looked at
    const above = dirname(path);
    const real = above === path ? above : realPath(above);
    return real === undefined ? undefined : join(real, basename(path));
  }
}
/** True when a path really leads to `folder` or to something in it. `folder` must be a real path already. */
export function isInside(folder: string | undefined, path: string): boolean {
  const real = realPath(resolve(path));
  return folder !== undefined && real !== undefined && (real === folder || real.startsWith(folder.endsWith(sep) ? folder : folder + sep));
}
/** The path, once it is certain that the file or folder it opens is in the project, links followed. */
export function inProject(project: string, path: string, command = 'review'): string {
  if (!isInside(realPath(project), path)) throw new Error(`ERROR ${command}: ${basename(path)} is not inside the project folder, or a link leads outside it. Copy it into the project folder and use that copy.`);
  return path;
}
// Bash subprocesses get no CLAUDE_PLUGIN_ROOT (a documented Claude Code runtime fact): derive it from
// this binary's location, <root>/bin/aw.
export function pluginRoot(argv1: string = process.argv[1] ?? ''): string {
  const bin = dirname(resolve(argv1));
  if (basename(bin) === 'bin') return dirname(bin);
  const env = (process.env.CLAUDE_PLUGIN_ROOT ?? '').trim();
  if (env) return env;
  throw new Error('ERROR: cannot locate the plugin root (run aw from <plugin>/bin/aw)');
}
