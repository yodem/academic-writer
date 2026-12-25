import { callGemini } from './gemini.ts';
import type { StepId } from './routing.ts';
import type { Budget } from './ledger.ts';

export type JudgeRequest = { step: StepId; prompt: string; schema: object; runId: string; finderProvider: 'gemini'; budget?: Budget; maxOutputTokens?: number };
export type JudgeResult = { json: unknown; sameFamily: boolean };
export async function judge(req: JudgeRequest): Promise<JudgeResult> {
  const result = await callGemini({ step: req.step, system: 'Return JSON matching the supplied schema.', parts: [req.prompt], responseSchema: req.schema, runId: req.runId, budget: req.budget, maxOutputTokens: req.maxOutputTokens });
  return { json: result.json, sameFamily: req.finderProvider === 'gemini' };
}
