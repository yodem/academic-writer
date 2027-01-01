/**
 * TypeScript type definitions for Academic Writer hooks
 * Based on Claude Code hook protocol (CC 2.1.69+)
 */

export type HookEvent =
  | 'SessionStart'
  | 'SessionEnd'
  | 'PreToolUse'
  | 'PostToolUse'
  | 'UserPromptSubmit'
  | 'Stop'
  | 'SubagentStop';

export interface HookInput {
  hook_event?: HookEvent;
  tool_name: string;
  session_id: string;
  tool_input: Record<string, unknown>;
  tool_output?: unknown;
  project_dir?: string;
  plugin_root?: string;
  prompt?: string;
  stop_hook_active?: boolean;
}

export interface HookResult {
  continue: boolean;
  suppressOutput?: boolean;
  systemMessage?: string;
  /** SubagentStop: 'block' sends the agent back to work with `reason` as its next instruction. */
  decision?: 'block';
  reason?: string;
  hookSpecificOutput?: {
    hookEventName?: string;
    additionalContext?: string;
  };
}

export interface ProfileData {
  name?: string;
  role?: string;
  workspace?: string;
  course?: string;
  term?: string;
  /** Set when the home folder pointer names a folder that does not exist: the missing path. */
  homeMissing?: string;
  fieldOfStudy: string;
  citationStyle: string;
  targetLanguage: string;
  styleFingerprint?: StyleFingerprint;
  tools?: Record<string, ToolConfig>;
  articleStructure?: ArticleStructure;
  outputFormatPreferences?: OutputFormatPreferences;
  sources?: Array<{ id: string; title?: string; type?: string }>;
  abstractLanguages?: string[];
  analyzedArticles?: string[];
}

export interface ToolConfig {
  enabled: boolean;
  path?: string;
}

export interface StyleFingerprint {
  sentenceLevel?: SentenceLevel;
  vocabularyAndRegister?: VocabularyAndRegister;
  paragraphStructure?: ParagraphStructureConfig;
  toneAndVoice?: ToneAndVoice;
  transitions?: Transitions;
  citations?: Citations;
  rhetoricalPatterns?: RhetoricalPatterns;
  representativeExcerpts?: string[];
  // Legacy flat format fields
  averageSentenceLength?: string;
  vocabularyComplexity?: string;
  passiveVoiceFrequency?: string;
  paragraphStructure_legacy?: string;
  citationDensity?: string;
  toneDescriptors?: string[];
  preferredTransitions?: string[];
  sampleExcerpts?: string[];
}

interface SentenceLevel {
  averageLength?: string;
  structureVariety?: string;
  commonOpeners?: string[];
  passiveVoice?: string;
}

interface VocabularyAndRegister {
  complexity?: string;
  registerLevel?: string;
  firstPersonUsage?: string;
  hebrewConventions?: string;
}

interface ParagraphStructureConfig {
  pattern?: string;
  argumentProgression?: string;
  evidenceIntroduction?: string;
  evidenceAnalysis?: string;
}

interface ToneAndVoice {
  descriptors?: string[];
  authorStance?: string;
  hedgingPatterns?: string[];
}

interface Transitions {
  preferred?: Record<string, string[]>;
}

interface Citations {
  integrationStyle?: string;
  density?: string;
  footnotesPerParagraph?: string;
  quoteLengthPreference?: string;
}

interface RhetoricalPatterns {
  common?: string[];
  emphasisTechniques?: string[];
}

interface ArticleStructure {
  sections?: string[];
  introPattern?: string;
  conclusionPattern?: string;
}

interface OutputFormatPreferences {
  font?: string;
  bodySize?: number;
  titleSize?: number;
  lineSpacing?: number;
  margins?: string;
  rtl?: boolean;
}
