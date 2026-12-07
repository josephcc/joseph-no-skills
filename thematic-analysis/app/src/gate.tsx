// What stands in front of the workbench on a shared link (plans/2026-12-07-shared-session.plan.md
// §4.2): the name box a guest fills in before anything loads, and the two full-page screens for a
// link that no longer works and a session that has ended. Each replaces the whole page, so nothing
// behind it runs or retries.
import { useState, type ReactNode } from 'react';
import { setName } from './api';
import { typedName } from './session';
import type { Me } from './types';

/** A whole page with one sentence on it. */
export function GateScreen({ children }: { children: ReactNode }) {
  return (
    <div className="wb-gate">
      <div className="wb-gate-box" role="status">
        <p className="wb-gate-msg">{children}</p>
      </div>
    </div>
  );
}

/** One centred box: the name the others will see, which signs everything this person does. What was
 *  typed stays when the daemon refuses it (a name someone here already has, a reserved one), with
 *  the daemon's sentence under the input. */
export function NameBox({ onJoined }: { onJoined: (me: Me) => void }) {
  const [name, setNameText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (busy) return;
    const n = typedName(name);
    if (!n) {
      setError('a name is 1 to 24 characters');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const me = await setName(n);
      if (!me.name) {
        setError('the workbench did not keep that name; try again');
        return;
      }
      onJoined(me);
    } catch (e) {
      // A 401 here is the session ending, which the app shows in place of this box.
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="wb-gate">
      <form
        className="wb-gate-box"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <label htmlFor="wb-name-input">Your name, as the others will see it</label>
        <div className="wb-row">
          <input
            id="wb-name-input"
            className="wb-input wb-gate-input"
            autoFocus
            maxLength={24}
            autoComplete="given-name"
            value={name}
            onChange={(e) => setNameText(e.target.value)}
          />
          <button type="submit" className="wb-btn wb-btn-primary" disabled={busy}>
            Join
          </button>
        </div>
        {error && <p className="wb-error wb-gate-error">{error}</p>}
        <p className="wb-muted">It signs every change you make here, and shows beside the others’ in the header.</p>
      </form>
    </div>
  );
}
