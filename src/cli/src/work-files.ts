// The one way to write, append to or delete a file of the plugin's own in a project (`.academic-helper/<kind>/...`): the
// review stores, the runs, the drafts. A link planted there must not lead a write or a delete to another file, and a
// name that comes from a saved file or a flag must not lead out of its folder.
import { appendFileSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { isInside, realPath } from './paths.ts';

const WORK = /^(.*)[\\/]\.academic-helper[\\/]([^\\/]+)((?:[\\/].*)?)$/su;
/** True for a path in a project's `.academic-helper` folder. */
export const isWork = (path: string): boolean => WORK.test(resolve(path));
/** The path itself, once it is certain that it is the place it names. The project may be reached through a link (/tmp and /var are links on a Mac), and
 * `.academic-helper` or a folder in it (`runs`, `reviews`) may be a link to another folder of the project. Below that nothing may be a link, the file included. */
export function inWork(path: string): string {
  const full = resolve(path);
  const [, project, kind, rest] = WORK.exec(full) ?? [];
  if (project !== undefined && kind !== undefined) {
    const root = realPath(project || '/');
    const base = realPath(join(project || '/', '.academic-helper', kind));
    if (root !== undefined && base !== undefined && base !== root && isInside(root, base) && realPath(full) === (rest ? join(base, rest) : base)) return full;
  }
  throw new Error(`ERROR files: ${basename(full)} is not inside the project's .academic-helper folder, or a link there leads somewhere else, so nothing was written or deleted: ${full}. Remove the link and run this again.`);
}
export function makeWorkFolder(path: string): string { const folder = inWork(path); mkdirSync(folder, { recursive: true }); return folder; }
export function writeWork(path: string, text: string, flag: 'w' | 'wx' = 'w'): void {
  const file = inWork(path);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, text, { encoding: 'utf8', flag });
}
export function appendWork(path: string, text: string): void {
  const file = inWork(path);
  mkdirSync(dirname(file), { recursive: true });
  appendFileSync(file, text, 'utf8');
}
export const removeWork = (path: string): void => rmSync(inWork(path), { recursive: true, force: true, maxRetries: 3 });

/** A name that becomes a folder or a file: a run (`--run`) or a unit of the outline (`--unit`). Letters of any script, digits, `_`, `-` and a dot inside. */
const NAME = /^[\p{L}\p{N}_](?:[\p{L}\p{M}\p{N}_.-]{0,98}[\p{L}\p{M}\p{N}_-])?$/u;
export function safeName(name: string, what: string): string {
  if (!NAME.test(name)) throw new Error(`ERROR ${what}: "${name}" cannot be the name of a ${what}. Use letters, digits, hyphens and underscores only.`);
  return name;
}
/** Where a run keeps its files. */
export const runFolderOf = (project: string, runId: string): string => join(project, '.academic-helper', 'runs', safeName(runId, 'run'));
export const draftFileOf = (project: string, unitId: string): string => join(project, '.academic-helper', 'drafts', `${safeName(unitId, 'unit')}.md`);
