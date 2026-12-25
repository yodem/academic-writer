import thresholds from '../../thresholds.json' with { type: 'json' };

export const stepIds = ['proofread.find','proofread.verify','proofread.memo','evidence.extract','write.draft','write.synthesize','voice.moves','revise.classify','ocr','edit','review.logic','review.flow','review.hebrew','review.grammar','review.proofread','review.check'] as const;
export type StepId = typeof stepIds[number];
export type Route = { provider: 'gemini' | 'code'; model: string; maxOutputTokens: number; concurrency: number; thinking_budget?: number };
const modelTable = thresholds.models as Record<StepId, Route>;
const PROVIDERS = ['gemini', 'code'];
const ROUTE_KEYS = ['provider', 'model', 'maxOutputTokens', 'concurrency', 'thinking_budget'];
/** A setting from an older version (a removed provider, or a model line nothing reads) is an error, never silently ignored. */
export function checkRoute(step: string, route: Route): Route {
  if (!PROVIDERS.includes(route.provider)) throw new Error(`ERROR ${step}: provider "${route.provider}" is no longer supported; set provider to gemini under models in thresholds.json`);
  const unknown = Object.keys(route).find((key) => !ROUTE_KEYS.includes(key));
  if (unknown) throw new Error(`ERROR ${step}: the setting "${unknown}" is no longer supported; remove it from models in thresholds.json`);
  return route;
}
export function routeFor(step: StepId): Route { const route = modelTable[step]; if (!route) throw new Error(`ERROR ${step}: no route configured`); return checkRoute(step, route); }
