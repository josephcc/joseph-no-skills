// The shapes `revise.py render --json` and `revise.py status --json` print. The page only reads
// them; every number in them is computed by the script.

export type Side = 'old' | 'new';
export type Kind = 'applied' | 'proposed';
export type Choice = 'keep' | 'revert' | 'accept' | 'reject' | null;

interface Base {
  file?: string;
  zone?: string;
  ln?: number;
  /** Styles: a class name (`em`, `chip`, `mk-del`...), `c:<css colour>`, `bg:<css colour>` or `note:<macro>`. */
  s?: string[];
  /** Not in the paper's count: inside %TC:ignore, or part of a document beside the paper. */
  nc?: boolean;
}

export interface RunTok extends Base {
  k: 'r';
  v: string;
}
export interface CiteTok extends Base {
  k: 'cite';
  n: string[];
  keys: string[];
}
export interface RefTok extends Base {
  k: 'ref';
  v: string;
  label: string;
}
export interface MathTok extends Base {
  k: 'math';
  v: string;
  block?: boolean;
}
export interface UrlTok extends Base {
  k: 'url';
  v: string;
}
export interface FnTok extends Base {
  k: 'fn';
  n: number;
  runs: Tok[];
}
export interface MarkTok extends Base {
  k: 'mark';
  e: 's' | 'e';
  id: string;
}
export interface HeadTok extends Base {
  k: 'h';
  level: number;
  num: string;
  runs: Tok[];
}
export type Cell = Tok[];
export type Row = Cell[];
export type Table = Row[];
export interface FigTok extends Base {
  k: 'fig';
  num: string;
  label?: string | null;
  images: string[];
  caption: Tok[];
  tables: Table[];
}
export interface TblTok extends Base {
  k: 'tbl';
  num: string;
  label?: string | null;
  caption: Tok[];
  tables: Table[];
}
export interface PreTok extends Base {
  k: 'pre';
  v: string;
}
export interface ListTok extends Base {
  k: 'list';
  ordered: boolean;
}
export interface ItemTok extends Base {
  k: 'item';
  label: Tok[];
}
export interface BannerTok extends Base {
  k: 'banner';
  v: string;
  /** A document reviewed beside the paper (a response letter), not the appendix. */
  doc?: boolean;
}
export interface SimpleTok extends Base {
  k: 'par' | '/list' | 'quote' | '/quote' | 'br';
}

export type Tok =
  | RunTok
  | CiteTok
  | RefTok
  | MathTok
  | UrlTok
  | FnTok
  | MarkTok
  | HeadTok
  | FigTok
  | TblTok
  | PreTok
  | ListTok
  | ItemTok
  | BannerTok
  | SimpleTok;

export interface EditInfo {
  id: string;
  group: string;
  kind: Kind;
  file: string;
  side: Side;
  why: string;
  words: number | null;
  counted: boolean;
  inside: string | null;
  line: number | null;
  stale: boolean;
  old_runs: Tok[];
  new_runs: Tok[];
  /** Raw LaTeX of each side. The runs render; these are what the author edits. */
  old_src: string;
  new_src: string;
  /** The agent's wording, kept once the author has replaced it. */
  new_was: string | null;
  /** The new side is the author's queued wording: shown now, written (and counted) on Write to paper. */
  amend_pending?: boolean;
  /** The paper view cannot draw it (the preamble, a .bib): shown as source in the list and the inspector. */
  source?: boolean;
}

export interface Reply { by: string; at: string | null; text: string }
export interface Thread {
  id: string;
  /** The decision it was left on, when that one has since been replaced by this one. */
  on?: string;
  by: string;
  at: string | null;
  text: string;
  resolved: boolean;
  replies: Reply[];
}

/** A decision the author settled in an earlier round, which this proposal reopens. */
export interface PriorVerdict {
  round: string;
  review: string;
  target: string;
  choice: 'revert' | 'reject';
  note: string | null;
  title: string;
}

export interface GroupInfo {
  id: string;
  kind: Kind;
  title: string;
  why: string;
  category?: string;
  file?: string;
  /** Set when this proposal asks the author to revisit something they settled. */
  reconsiders?: PriorVerdict;
  /** The agent's revision of an earlier proposal, which it closed. */
  replaces?: string;
  /** Closed: another proposal replaced this one. In the record, not among the decisions. */
  replaced_by?: string;
}

export interface Doc {
  title: string;
  budget: number | null;
  paper: string;
  files: string[];
  /** Documents reviewed beside the paper, rendered after it. */
  documents?: { file: string; title: string }[];
  tokens: Tok[];
  edits: Record<string, EditInfo>;
  groups: GroupInfo[];
}

export interface GroupState {
  kind: Kind;
  choice: Choice;
  want: Side;
  side: Side | null;
  delta: number;
  words: number;
  moot: string | null;
  stale: boolean;
  note: string | null;
  pending: boolean;
  /** [B] comment threads hanging off this decision. */
  threads: Thread[];
}

export interface State {
  title: string;
  budget: number | null;
  words_now: number | null;
  projected: number | null;
  groups: Record<string, GroupState>;
  counts: {
    applied: { total: number; unreviewed: number; kept: number; reverted: number; hidden: number };
    proposed: { total: number; undecided: number; accepted: number; rejected: number };
  };
  stale: string[];
  pending: number;
  /** [B] comment threads still waiting on the agent. */
  threads: number;
  /** Edit id -> op id of its latest queued amendment. The paper shows queued wording, so a change here redraws it. */
  amends_pending?: Record<string, string>;
}

export interface ApplyReport {
  reverted: string[];
  kept: string[];
  accepted: string[];
  rejected: string[];
  skipped: string[];
  files: string[];
}
