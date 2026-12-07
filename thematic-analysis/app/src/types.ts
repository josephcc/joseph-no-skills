// Mirrors the JSON `ta.py` emits (bundle / transcript / collate). The script is the
// single source of every computed number; nothing here recomputes one.

export type Kind = 'said' | 'did' | 'intent';
export type CodeStatus = 'candidate' | 'accepted' | 'merged' | 'retired';
export type ThemeStatus = 'candidate' | 'accepted' | 'merged' | 'dropped';
export type InPaper = 'undecided' | 'headline' | 'secondary' | 'no';

export interface Stamp {
  at: string;
  version: number;
}

export interface Hint {
  kind: string;
  text: string;
}

export interface Extract {
  id: string;
  transcript: string;
  participant: string;
  speaker: string;
  timestamp: string | null;
  line_start: number;
  line_end: number;
  text: string;
  codes: string[];
  kind: Kind;
  context: string | null;
  note: string | null;
  codebook_version: number;
  added: string;
  highlight?: string;
  reviewed?: Stamp | null;
  updated?: string;
  /** Computed by ta.py: new since the researcher last reviewed it, and why. */
  new: boolean;
  reason: string | null;
  words: number;
  hints?: Hint[];
}

export interface Proposal {
  why?: string;
  alternatives?: string;
  round?: string | number;
  borderline?: string[];
}

export interface Code {
  id: string;
  name: string;
  parent: string | null;
  status: CodeStatus;
  definition: string;
  include: string;
  exclude: string;
  tags: string[];
  examples: string[];
  merged_into: string | null;
  added: { version?: number; date?: string; source?: string };
  proposal: Proposal | null;
  reviewed: Stamp | null;
  redefined_version: number | null;
  family: string[];
  participants: string[];
  n: number;
  extracts: number;
  direct_extracts: number;
  child_extracts: number;
  kinds: Record<Kind, number>;
}

/** The numbers a claim was written against — computed by ta.py at the time, never typed. */
export interface ClaimEvidence {
  n: number;
  N: number;
  said: number;
  did: number;
  intent: number;
  extracts?: number;
  codes?: string[];
  computed?: string;
}

/** One of the agent's candidate claims for a theme: a sentence, the tension it survives, its evidence. */
export interface Claim {
  text: string;
  tension: string | null;
  evidence: ClaimEvidence | null;
}

/** The agent's case for a theme's edge: what it did not propose, and why, plus a second reading. */
export interface ThemeProposal {
  near_misses?: { code: string; why_not: string }[];
  second_reading?: string;
  round?: string | number | null;
  at?: string;
}

/** An errand the researcher asked of the agent from the theme's inspector. */
export interface ThemeRequest {
  kind: 'codes' | 'claims' | 'both';
  note: string | null;
  asked: string;
  by: string;
  status: string;
}

export interface Theme {
  id: string;
  name: string;
  parent: string | null;
  status: ThemeStatus;
  in_paper: InPaper;
  rq: string | null;
  essence: string;
  /** The researcher's: the rule, the near-miss, and what they want to say. Markdown; nothing parses it. */
  brief: string;
  story: string;
  codes: string[];
  family: string[];
  tensions: string[];
  selected_extracts: string[];
  quote_spans: Record<string, { text: string; words: number; from: string; to: string }>;
  reviewed: Stamp | null;
  participants: string[];
  n: number;
  N: number;
  extracts: number;
  /** The agent's: derived from the evidence, so they can go stale; never staged for acceptance. */
  claims: Claim[];
  claims_written: { by: string; at: string; version: number } | null;
  claims_stale: string[];
  proposal: ThemeProposal | null;
  requests: ThemeRequest[];
}

export interface ParticipantRow {
  id: string;
  role: string;
  group: string | null;
  notes: string | null;
  speakers: string[];
  transcripts: string[];
  extracts: number;
  distinct_codes: number;
  missing_top: string[];
}

export interface TranscriptRow {
  id: string;
  path: string;
  participants: string[];
  kind: string | null;
  extracts: number;
  new_extracts: number;
  coded_with_version: number | null;
  state: 'uncoded' | 'stale' | 'current';
}

export interface Dupe {
  kind: 'names' | 'extracts' | 'subset' | 'identical-definition';
  a: string;
  b: string;
  score: number;
  shared: number;
  text: string;
}

export interface StaleRow {
  transcript: string;
  coded_with_version: number | null;
  reason: string;
  codes_since: string[];
  severity: 'recode' | 'version-only';
}

/** What a staged `new-theme` would be — computed by ta.py from the codes the proposal names,
 *  the way a theme row is, so the board can draw a theme that does not exist yet. */
export interface ThemePreview {
  /** Live code ids: a code merged since the proposal was staged is reported as its target. */
  codes: string[];
  unknown: string[];
  renamed: { from: string; to: string }[];
  family: string[];
  participants: string[];
  n: number;
  N: number;
  extracts: number;
}

export interface Op {
  id: string;
  at: string;
  by: 'user' | 'agent';
  view: string;
  op: string;
  target: string | null;
  args: Record<string, unknown>;
  note: string | null;
  status?: string;
  error?: string | null;
  result?: string;
  resolved_by?: string | null;
  resolved_at?: string | null;
  /** Which researcher, beside `by` (plans/2026-12-07-shared-session.plan.md §4.3). The daemon stamps
   *  it from the session, never from a request; rows written before that plan have none. */
  who?: string | null;
  resolved_who?: string | null;
  proposed_by?: string | null;
  proposed_who?: string | null;
}

/** One of the last applied rows across the applied logs, as the bundle's `recent_applied` lists
 *  them (oldest first, up to 30). `op` may be one the page has no words for (`restore`): `result`
 *  is what to show. */
export interface RecentApplied {
  id: string;
  at: string;
  by: 'user' | 'agent';
  who?: string | null;
  op: string;
  target: string | null;
  result?: string | null;
  proposed_by?: string | null;
}

/** Someone in the share session: the host first in what the daemon sends, then each named guest. */
export interface Person {
  name: string;
  role: 'host' | 'guest';
  /** At least one open event stream (for the host: one on the shared folder). */
  online: boolean;
}

/** What went through the tunnel this month, as this daemon counted it. ngrok's dashboard is the
 *  authority; `limits` is null when `tunnelLimits` was removed in config.json. */
export interface Usage {
  month: string;
  requests: number;
  bytes: number;
  limits: { requests: number | null; bytes: number | null } | null;
}

/** `GET /api/me`: who this tab is. The page asks before anything else. */
export type Me =
  | {
      role: 'host';
      /** The name the daemon signs the host's rows with; null when it knows none. */
      name: string | null;
      share: { active: boolean; dir?: string | null; link?: string | null; frames?: boolean; people: Person[] };
      usage?: Usage;
    }
  | {
      role: 'guest';
      /** Null until they typed one in the name box. */
      name: string | null;
      analysis: 'shared';
      /** `id` names this share and nothing else (not the link): it goes in frame addresses. */
      share: { active: true; id?: string | null; frames: boolean; people: Person[] };
    };

export interface Spread {
  themes: { theme: string; name: string; in_paper: string; selected: number; kinds: Record<string, number>; available_kinds: Record<string, number>; tensions: number }[];
  per_participant: Record<string, { theme: string; extract: string }[]>;
  unquoted: string[];
  warnings: { kind: string; text: string; theme?: string; participant?: string }[];
}

export interface PaperDraft {
  path: string;
  abs: string;
  exists: boolean;
  words: number | null;
}

export interface Bundle {
  cooccur: Cooccur;
  /** The analysis folder's path; `''` on a guest's page, which never receives a path. */
  root: string | null;
  study: string;
  approach: Record<string, string>;
  /** The paper draft(s) registered in study.yaml, and the agent's one-paragraph reading of them. */
  paper: PaperDraft[];
  framing: string;
  research_questions: { id: string; text: string }[];
  codebook_version: number;
  /** Ticks on every codebook change; the version only moves when the codebook is applied to transcripts. */
  codebook_revision: number;
  codebook_pending: { date: string; revision?: number; change: string }[];
  codebook_next_version: number;
  frozen: boolean;
  N: number;
  total_extracts: number;
  codes: Code[];
  cells: Record<string, Record<string, { extracts: string[]; kinds: Record<Kind, number> }>>;
  participants: ParticipantRow[];
  roster: { id: string; role: string; speakers?: string[]; group?: string; notes?: string }[];
  transcripts: TranscriptRow[];
  themes: Theme[];
  zero_codes: string[];
  silent_participants: string[];
  dupes: Dupe[];
  stale: {
    codebook_version: number;
    next_version: number;
    pending: { date: string; revision?: number; change: string }[];
    transcripts: number;
    stale: StaleRow[];
    reread_requests: { transcript: string; code: string | null; note: string | null; asked: string; status: string }[];
    theme_requests: (ThemeRequest & { theme: string; name: string })[];
  };
  extracts_all: Extract[];
  changelog: { version: number; date: string; change: string }[];
  inbox: Op[];
  /** By the op id of each staged `new-theme`. */
  theme_previews: Record<string, ThemePreview>;
  spread: Spread;
  memos: string;
  applied_logs: string[];
  /** The last applied rows, oldest first. Absent from a bundle written by a script older than the
   *  shared-session plan. */
  recent_applied?: RecentApplied[];
  /** On a guest's page `abs_path` is null and `frames_dir` is `'frames'` or null: test them for truth only. */
  transcript_files: Record<string, { abs_path: string | null; frames_dir: string | null }>;
  /** Dropped by the sync protocol (it changes on every run without the data changing). */
  generated?: string;
}

export interface Span {
  extract: string;
  start: number | null;
  end: number | null;
}

export interface Turn {
  index: number;
  line: number;
  end_line: number;
  timestamp: string | null;
  speaker: string;
  participant: string | null;
  role: string;
  text: string;
  spans: Span[];
}

export interface FrameRow {
  file: string;
  timestamp: string;
  seconds: number;
  exact: boolean;
}

export interface TranscriptPayload {
  transcript: {
    id: string;
    path: string;
    /** Null on a guest's page. */
    abs_path: string | null;
    participants: string[];
    kind: string | null;
    coded_with_version: number | null;
    state: string;
    lines: number;
    turns: number;
  };
  turns: Turn[];
  extracts: Extract[];
  codes: Record<string, Code>;
  /** `dir` is `'frames'` or null on a guest's page, and `frames` is empty when the share has none. */
  frames: { dir: string | null; frames: FrameRow[] };
  stats: { extracts: number; new: number; kinds: Record<Kind, number>; unlocated: string[] };
}

export interface CollateGroup {
  participant: string;
  role: string;
  extracts: Extract[];
}

export interface Collate {
  target: string;
  kind: 'code' | 'theme';
  title: string;
  family: string[];
  N: number;
  participants: number;
  total: number;
  groups: CollateGroup[];
}

export type CooccurPair = {
  a: string; b: string; both: number; a_total: number; b_total: number;
  jaccard: number; b_given_a: number; a_given_b: number;
  related: 'parent-child' | 'siblings' | null;
};
export type CooccurMerge = CooccurPair & {
  kind: 'twins' | 'nested' | 'overlap';
  suggest: 'merge' | 'child' | 'look';
  why: string;
  inner?: string;
  outer?: string;
};
export type CooccurSplit = {
  code: string; name: string; parent: string | null;
  extracts: number; participants: number; children: number;
  facets: { with: string; n: number; share: number }[];
  clean: number; blurred: number; residue: number; alone: number;
  kinds: { said: number; did: number; intent: number };
  needs_promotion: boolean;
};
export type Cooccur = {
  generated: string;
  codes: { id: string; name: string; parent: string | null; extracts: number; participants: number }[];
  pairs: CooccurPair[];
  merges: CooccurMerge[];
  splits: CooccurSplit[];
};
