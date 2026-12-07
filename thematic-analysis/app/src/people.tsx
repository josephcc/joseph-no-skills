// Who else is in the folder (plans/2026-12-07-shared-session.plan.md §4.2, §4.3, §4.5): the roster
// in the header, the host's tunnel meter beside it, and the stack at the bottom left that names
// what someone else just did. The stack is its own element, apart from the toast, so another
// person's change can never cover the reason one of your own gestures was refused.
import { rosterOrder, usageChip } from './session';
import type { Notice } from './session';
import type { Person, Usage } from './types';

/** One small chip per person, the host first, a dot for whoever has the workbench open right now. */
export function Roster({ people, me }: { people: Person[]; me: string | null }) {
  const list = rosterOrder(people);
  if (!list.length) return null;
  return (
    <span className="wb-people" aria-label="Who is in this session">
      {list.map((p) => (
        <span
          key={`${p.role}:${p.name}`}
          className={`wb-person${p.name === me ? ' wb-person-me' : ''}`}
          title={`${p.name}${p.role === 'host' ? ' (host)' : ''}${p.name === me ? ' — you' : ''} · ${p.online ? 'here now' : 'away'}`}
        >
          <span className={`wb-dot${p.online ? ' wb-dot-on' : ''}`} aria-hidden="true" />
          {p.name}
        </span>
      ))}
    </span>
  );
}

/** The host's count of what went through the tunnel this month; amber at 70% of a limit, red at 90%. */
export function UsageChip({ usage, sharing }: { usage: Usage | null; sharing: boolean }) {
  const chip = usageChip(usage, sharing);
  if (!chip) return null;
  return (
    <span className={`wb-usage${chip.level === 'ok' ? '' : ` wb-usage-${chip.level}`}`} title={chip.title}>
      {chip.text}
    </span>
  );
}

/** Someone else's change, as a sync brought it: "Maya · E-0412: +trust-calibration". */
export function OthersStack({ notices }: { notices: Notice[] }) {
  if (!notices.length) return null;
  return (
    <div className="wb-others" role="status" aria-live="polite">
      {notices.map((n) => (
        <div key={n.key} className={`wb-other${n.agent ? ' wb-other-agent' : ''}`}>
          <b className="wb-name">{n.who}</b> · {n.text}
        </div>
      ))}
    </div>
  );
}
