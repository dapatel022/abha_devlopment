/** Plan WEB C2: several parts may know a critical result is open at once; one leaving never hides the others. */
import { act, render } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, test } from 'vitest';
import { CriticalOpenContext, useCriticalOpenRegistry, useReportCriticalOpen } from './criticalOpen';

function Reporter({ open }: { open: boolean }) {
  useReportCriticalOpen(open);
  return null;
}

let shown: boolean | null = null;
let setA: (v: boolean) => void = () => undefined;
let setB: (v: boolean) => void = () => undefined;
let setBSays: (v: boolean) => void = () => undefined;

function Shell() {
  const [open, report] = useCriticalOpenRegistry();
  const [a, sa] = useState(true);
  const [b, sb] = useState(true);
  const [bSays, sbs] = useState(false);
  setA = sa; setB = sb; setBSays = sbs;
  shown = open;
  return (
    <CriticalOpenContext.Provider value={report}>
      {a ? <Reporter open /> : null}
      {b ? <Reporter open={bSays} /> : null}
    </CriticalOpenContext.Provider>
  );
}

describe('critical-open registry', () => {
  test('one_reporter_saying_no_or_leaving_never_hides_another_that_says_yes', () => {
    render(<Shell />);
    expect(shown).toBe(true);           // A says yes, B says no: still open
    act(() => setBSays(true));          // both say yes …
    act(() => setBSays(false));         // … then the LATER one says no: A still says yes
    expect(shown).toBe(true);
    act(() => setBSays(true));
    act(() => setB(false));             // B leaves
    expect(shown).toBe(true);
    act(() => setA(false));             // A leaves: nothing open any more
    expect(shown).toBe(false);
  });
});
