/**
 * The patient's pages (/o, /o/new) — their own lazy chunk, ≤ 150 KB gzip with the entry (scripts/check-bundle.mjs).
 * They never read or touch the dashboard session. `/o/new` ("text me a new link" by phone and reference, plan WEB C1)
 * needs no link and no session: it sits outside the patient provider.
 */
import { useEffect, useState } from 'react';
import { useLocation } from 'react-router';
import { serverNow } from '../../api/client';
import { formatClockIST } from '../../format/time';
import { PatientProvider, usePatient } from '../../patient/PatientProvider';
import { LinkPage } from '../../pages/patient/LinkPage';
import { NewLinkPage } from '../../pages/patient/NewLink';
import { PatientOrder } from '../../pages/patient/PatientOrder';
import { PatientResults } from '../../pages/patient/PatientResults';
import { TEXT } from '../../text/en';
import { PT } from '../../text/patient';
import { Icon } from '../../ui/Icon';
import { usePageTitle } from '../../ui/usePageTitle';

const WARN_BEFORE_MS = 2 * 60_000;

/** Two minutes before the 30-minute patient session ends, say when the page will close (it cannot be extended). */
function SessionEnding() {
  const { sessionExpiresAt } = usePatient();
  const [soon, setSoon] = useState(false);
  useEffect(() => {
    setSoon(false);
    if (!sessionExpiresAt) return undefined;
    const left = Date.parse(sessionExpiresAt) - serverNow() - WARN_BEFORE_MS;
    const timer = window.setTimeout(() => setSoon(true), Math.max(0, left));
    return () => window.clearTimeout(timer);
  }, [sessionExpiresAt]);
  if (!soon || !sessionExpiresAt) return null;
  return (
    <div role="alert" className="notice tone-warning">
      <Icon name="clock" />
      <div><strong>{PT.endingTitle}</strong><p>{PT.ending(formatClockIST(sessionExpiresAt))}</p></div>
    </div>
  );
}

function Door() {
  const { stage } = usePatient();
  if (stage !== 'order') return <LinkPage />;
  return (
    <>
      <SessionEnding />
      <PatientOrder results={(order) => <PatientResults order={order} />} />
    </>
  );
}

export default function PatientArea() {
  const { pathname } = useLocation();
  usePageTitle(PT.title);
  return (
    <main id="main" tabIndex={-1} className="patient">
      <p className="app-name">{TEXT.appName}</p>
      {pathname === '/o/new' ? <NewLinkPage /> : <PatientProvider><Door /></PatientProvider>}
    </main>
  );
}
