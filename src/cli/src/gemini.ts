import { GoogleGenAI, ThinkingLevel } from '@google/genai';
import { routeFor, type StepId } from './routing.ts';
import { appendLedger, AwError, Budget, budgetFor, pipelineFor, usdFor, type Reservation, type Usage } from './ledger.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };

type Response = { text: string; finishReason: string; usage: Usage };
export type ImagePart = { inlineData: { mimeType: string; data: string } } | { fileData: { mimeType: string; fileUri: string } };
type Request = { step: StepId; system: string; parts: Array<string | ImagePart>; responseSchema?: object; runId: string; budget?: Budget; model?: string; thinking_budget?: number };
type Transport = (request: Request & { model: string; key: string; maxOutputTokens: number }) => Promise<Response>;
/** The least thinking each model family accepts: 2.5 Flash takes a budget (0 = off); 3.x takes a level (budget <512 -> low, <4096 -> medium, else high; 3.8 Flash rejects "minimal"); 2.5 Pro gets nothing (it rejects 0). */
export function thinkingConfigFor(model: string, budget: number | undefined): { thinkingConfig: { thinkingBudget: number } | { thinkingLevel: ThinkingLevel } } | Record<string, never> {
  if (budget === undefined) return {};
  if (/gemini-2\.5-flash/.test(model)) return { thinkingConfig: { thinkingBudget: budget } };
  if (/gemini-3\./.test(model)) return { thinkingConfig: { thinkingLevel: budget < 512 ? ThinkingLevel.LOW : budget < 4096 ? ThinkingLevel.MEDIUM : ThinkingLevel.HIGH } };
  return {};
}
let transport: Transport = async (request) => {
  const ai = new GoogleGenAI({ apiKey: request.key });
  const result = await ai.models.generateContent({ model: request.model, contents: request.parts as never, config: { systemInstruction: request.system, responseMimeType: request.responseSchema ? 'application/json' : undefined, responseSchema: request.responseSchema, maxOutputTokens: request.maxOutputTokens, ...thinkingConfigFor(request.model, request.thinking_budget) } });
  return { text: result.text ?? '', finishReason: String(result.candidates?.[0]?.finishReason ?? ''), usage: { in: result.usageMetadata?.promptTokenCount ?? 0, out: (result.usageMetadata?.candidatesTokenCount ?? 0) + (result.usageMetadata?.thoughtsTokenCount ?? 0) /* thinking is billed as output, so the ledger counts it */ } };
};
export function __setTransport(value: Transport): void { transport = value; }
export { AwError };
/** An upper bound on the input tokens of a request: a token is never less than one byte of text. */
function maxInputTokens(req: Request): number {
  const bytes = (text: string): number => Buffer.byteLength(text, 'utf8');
  let total = thresholds.reservation.requestOverheadTokens + bytes(req.system) + (req.responseSchema ? bytes(JSON.stringify(req.responseSchema)) : 0);
  for (const part of req.parts) {
    if (typeof part === 'string') { total += bytes(part); continue; }
    const mime = 'inlineData' in part ? part.inlineData.mimeType : part.fileData.mimeType;
    if (!mime.startsWith('image/')) throw new AwError('ERROR', req.step, `cannot bound the cost of a ${mime} input`);
    total += thresholds.reservation.maxImageTokens;
  }
  return total;
}
export async function callGemini(req: Request): Promise<{ json: unknown; text: string; usage: Usage }> {
  const start = Date.now();
  const route = routeFor(req.step);
  const model = req.model ?? route.model;
  const thinking_budget = req.thinking_budget ?? route.thinking_budget;
  let usage: Usage = { in: 0, out: 0 };
  let exit: 'OK' | 'ERROR' | 'CAP_REACHED' = 'ERROR';
  let reservation: Reservation | undefined;
  let cost: number | undefined;
  try {
    const key = (process.env.GOOGLE_API_KEY ?? '').trim();
    if (!key) throw new AwError('ERROR', req.step, 'missing Google API key');
    const budget = req.budget ?? new Budget(req.runId, budgetFor(pipelineFor(req.step)));
    const most = usdFor(model, { in: maxInputTokens(req), out: route.maxOutputTokens });
    try { reservation = budget.reserve(most, req.step); } catch (error) { if (error instanceof AwError && error.code === 'CAP_REACHED') exit = 'CAP_REACHED'; throw error; }
    const response = await transport({ ...req, model, thinking_budget, key, maxOutputTokens: route.maxOutputTokens });
    usage = response.usage;
    // Usage that is missing or zero is an unknown outcome: the reservation stays as the charge.
    if (usage.in > 0 && (usage.out > 0 || !response.text)) { cost = usdFor(model, usage); reservation.settle(cost); }
    if (response.finishReason === 'MAX_TOKENS') throw new AwError('ERROR', req.step, `MAX_TOKENS: the reply was cut off at maxOutputTokens=${route.maxOutputTokens} and nothing of it was accepted`);
    if (response.finishReason !== 'STOP') throw new AwError('ERROR', req.step, response.finishReason || 'missing finish reason');
    let json: unknown = null;
    if (req.responseSchema) { try { json = JSON.parse(response.text) as unknown; } catch { throw new AwError('ERROR', req.step, 'invalid JSON'); } }
    try { budget.charge(response.usage, cost ?? reservation.usd, req.step); } catch (error) { if (error instanceof AwError) exit = 'CAP_REACHED'; throw error; }
    exit = 'OK';
    return { json, text: response.text, usage: response.usage };
  } catch (error) {
    if (error instanceof AwError) throw error;
    throw new AwError('ERROR', req.step, error instanceof Error ? error.message : 'unknown model error');
  } finally {
    // nothing reserved means nothing was sent
    appendLedger({ run_id: req.runId, step: req.step, provider: 'gemini', model, input_tokens: usage.in, output_tokens: usage.out, cost_usd: cost ?? reservation?.usd ?? 0, latency_ms: Date.now() - start, exit, same_family: false });
  }
}
