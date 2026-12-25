import { GoogleGenAI, ThinkingLevel } from '@google/genai';
import { routeFor, type StepId } from './routing.ts';
import { appendLedger, AwError, Budget, budgetFor, pipelineFor, usdFor, type Reservation, type Usage } from './ledger.ts';
import thresholds from '../../thresholds.json' with { type: 'json' };

type Response = { text: string; finishReason: string; usage: Usage };
export type ImagePart = { inlineData: { mimeType: string; data: string } } | { fileData: { mimeType: string; fileUri: string } };
type Request = { step: StepId; system: string; parts: Array<string | ImagePart>; responseSchema?: object; runId: string; budget?: Budget; model?: string; thinking_budget?: number; /** Below the step's ceiling when the request needs less; the reservation follows it. */ maxOutputTokens?: number; /** Called once the money is set aside, right before the request leaves; what it returns is called when the API refuses the request unbilled. */ onSend?: () => (() => void) | undefined };
type Transport = (request: Request & { model: string; key: string; maxOutputTokens: number }) => Promise<Response>;
/** The least thinking each model family accepts: 2.5 Flash takes a budget (0 = off); 3.x takes a level (budget <512 -> low, <4096 -> medium, else high; 3.8 Flash rejects "minimal"); 2.5 Pro gets nothing (it rejects 0). */
export function thinkingConfigFor(model: string, budget: number | undefined): { thinkingConfig: { thinkingBudget: number } | { thinkingLevel: ThinkingLevel } } | Record<string, never> {
  if (budget === undefined) return {};
  if (/gemini-2\.5-flash/.test(model)) return { thinkingConfig: { thinkingBudget: budget } };
  if (/gemini-3\./.test(model)) return { thinkingConfig: { thinkingLevel: budget < 512 ? ThinkingLevel.LOW : budget < 4096 ? ThinkingLevel.MEDIUM : ThinkingLevel.HIGH } };
  return {};
}
type Counter = (request: { model: string; key: string; texts: string[] }) => Promise<number | undefined>;
/** Google does not bill countTokens. The system text and schema are counted as plain content. One short attempt: the byte bound is there when it fails. */
const apiCounter: Counter = async (request) => (await new GoogleGenAI({ apiKey: request.key }).models.countTokens({ model: request.model, contents: request.texts, config: { httpOptions: { timeout: thresholds.reservation.countTimeoutMs, retryOptions: { attempts: 1 } } } })).totalTokens;
/** The count, or undefined when it fails or does not answer in time. */
async function countInTime(request: Parameters<Counter>[0]): Promise<number | undefined> {
  let timer: NodeJS.Timeout | undefined;
  const late = new Promise<undefined>((resolve) => { timer = setTimeout(resolve, thresholds.reservation.countTimeoutMs, undefined); });
  try { return await Promise.race([counter(request), late]); } catch { return undefined; } finally { clearTimeout(timer); }
}
let counter: Counter = apiCounter;
let transport: Transport = async (request) => {
  const ai = new GoogleGenAI({ apiKey: request.key });
  const result = await ai.models.generateContent({ model: request.model, contents: request.parts as never, config: { systemInstruction: request.system, responseMimeType: request.responseSchema ? 'application/json' : undefined, responseSchema: request.responseSchema, maxOutputTokens: request.maxOutputTokens, ...thinkingConfigFor(request.model, request.thinking_budget) } });
  return { text: result.text ?? '', finishReason: String(result.candidates?.[0]?.finishReason ?? ''), usage: { in: result.usageMetadata?.promptTokenCount ?? 0, out: (result.usageMetadata?.candidatesTokenCount ?? 0) + (result.usageMetadata?.thoughtsTokenCount ?? 0) /* thinking is billed as output, so the ledger counts it */ } };
};
/** Replaces the whole network: without a counter of its own, a stubbed transport counts nothing and the byte bound applies. */
export function __setTransport(value: Transport, count: Counter = async () => undefined): void { transport = value; counter = count; }
export { AwError };
/** A bound on the input tokens of a request: Google's own count plus a margin, never above one token per byte of text (the fallback when there is no count). */
async function maxInputTokens(req: Request, model: string, key: string): Promise<number> {
  const { requestOverheadTokens, maxImageTokens, countMargin } = thresholds.reservation;
  const texts = [req.system, req.responseSchema ? JSON.stringify(req.responseSchema) : ''];
  let images = 0;
  for (const part of req.parts) {
    if (typeof part === 'string') { texts.push(part); continue; }
    const mime = 'inlineData' in part ? part.inlineData.mimeType : part.fileData.mimeType;
    if (!mime.startsWith('image/')) throw new AwError('ERROR', req.step, `cannot bound the cost of a ${mime} input`);
    images += maxImageTokens;
  }
  const sent = texts.filter(Boolean);
  const bytes = sent.reduce((sum, text) => sum + Buffer.byteLength(text, 'utf8'), 0);
  const counted = sent.length ? await countInTime({ model, key, texts: sent }) : undefined;
  return requestOverheadTokens + images + (counted && counted > 0 ? Math.min(bytes, Math.ceil(counted * countMargin)) : bytes);
}
/** Whether a request's input stays within `limit` tokens. The byte count settles most requests with no call; Google's count is asked only when the bytes are over. */
export async function fitsInput(req: Pick<Request, 'step' | 'system' | 'parts' | 'responseSchema'>, limit: number): Promise<boolean> {
  const bytes = [req.system, JSON.stringify(req.responseSchema ?? ''), ...req.parts.filter((part) => typeof part === 'string')].reduce((sum, text) => sum + Buffer.byteLength(text, 'utf8'), 0);
  if (thresholds.reservation.requestOverheadTokens + bytes <= limit) return true;
  return await maxInputTokens({ ...req, runId: '' }, routeFor(req.step).model, (process.env.GOOGLE_API_KEY ?? '').trim()) <= limit;
}
/** Requests of this process that still hold a reservation, by run and budget. */
const pending = new Map<string, Set<Promise<void>>>();
/** Reserve; when the limit is only taken by requests still in flight, wait for one to settle and try again. */
async function reserveInTurn(budget: Budget, usd: number, runId: string, step: string): Promise<{ reservation: Reservation; done: () => void }> {
  const id = `${runId}\n${pipelineFor(step)}`;
  for (;;) {
    try {
      const reservation = budget.reserve(usd, step);
      const set = pending.get(id) ?? new Set<Promise<void>>();
      pending.set(id, set);
      let release = (): void => {};
      const settled = new Promise<void>((resolve) => { release = resolve; });
      set.add(settled);
      return { reservation, done: () => { set.delete(settled); release(); } };
    } catch (error) {
      const waiting = pending.get(id);
      if (!(error instanceof AwError && error.code === 'CAP_REACHED') || !waiting?.size) throw error;
      await Promise.race(waiting);
    }
  }
}
/** The API answered with a 4xx, so it refused the request and bills nothing. 408 and 499 are a timeout and a cancel: what they cost is not known. */
function refusedUnbilled(error: unknown): boolean {
  const status = (error as { status?: unknown } | null)?.status;
  return typeof status === 'number' && status >= 400 && status < 500 && status !== 408 && status !== 499;
}
export async function callGemini(req: Request): Promise<{ json: unknown; text: string; usage: Usage }> {
  const start = Date.now();
  const route = routeFor(req.step);
  const model = req.model ?? route.model;
  const thinking_budget = req.thinking_budget ?? route.thinking_budget;
  const maxOutputTokens = Math.min(req.maxOutputTokens ?? route.maxOutputTokens, route.maxOutputTokens);
  let usage: Usage = { in: 0, out: 0 };
  let exit: 'OK' | 'ERROR' | 'CAP_REACHED' = 'ERROR';
  let reservation: Reservation | undefined;
  let done: (() => void) | undefined;
  let cost: number | undefined;
  try {
    const key = (process.env.GOOGLE_API_KEY ?? '').trim();
    if (!key) throw new AwError('ERROR', req.step, 'missing Google API key');
    const budget = req.budget ?? new Budget(req.runId, budgetFor(pipelineFor(req.step)));
    if (!(maxOutputTokens > 0)) throw new AwError('ERROR', req.step, `maxOutputTokens must be a positive number, not ${maxOutputTokens}`);
    usdFor(model, { in: 0, out: 0 }); // an unpriced model is refused before anything is sent, a token count included
    const most = usdFor(model, { in: await maxInputTokens(req, model, key), out: maxOutputTokens });
    try { ({ reservation, done } = await reserveInTurn(budget, most, req.runId, req.step)); } catch (error) { if (error instanceof AwError && error.code === 'CAP_REACHED') exit = 'CAP_REACHED'; throw error; }
    const unsend = req.onSend?.();
    let response: Response;
    try { response = await transport({ ...req, model, thinking_budget, key, maxOutputTokens }); } catch (error) {
      if (refusedUnbilled(error)) { cost = 0; reservation.settle(0); unsend?.(); }
      throw error;
    }
    usage = response.usage;
    // Usage that is missing or zero is an unknown outcome: the reservation stays as the charge.
    if (usage.in > 0 && (usage.out > 0 || !response.text)) { cost = usdFor(model, usage); reservation.settle(cost); }
    if (response.finishReason === 'MAX_TOKENS') throw new AwError('ERROR', req.step, `MAX_TOKENS: the reply was cut off at maxOutputTokens=${maxOutputTokens} and nothing of it was accepted`);
    if (response.finishReason !== 'STOP') throw new AwError('ERROR', req.step, response.finishReason || 'missing finish reason');
    let json: unknown = null;
    if (req.responseSchema) { try { json = JSON.parse(response.text) as unknown; } catch { throw new AwError('ERROR', req.step, 'invalid JSON'); } }
    // the answer is paid for: over a limit it is still handed back, and only a further request is refused
    try { budget.charge(response.usage, cost ?? reservation.usd, req.step); } catch (error) {
      if (!(error instanceof AwError && error.code === 'CAP_REACHED')) throw error;
      process.stderr.write(`warning: ${error.message}; this answer is paid for and is kept\n`);
    }
    exit = 'OK';
    return { json, text: response.text, usage: response.usage };
  } catch (error) {
    if (error instanceof AwError) throw error;
    throw new AwError('ERROR', req.step, error instanceof Error ? error.message : 'unknown model error');
  } finally {
    done?.();
    // nothing reserved means nothing was sent
    appendLedger({ run_id: req.runId, step: req.step, provider: 'gemini', model, input_tokens: usage.in, output_tokens: usage.out, cost_usd: cost ?? reservation?.usd ?? 0, latency_ms: Date.now() - start, exit, same_family: false });
  }
}
