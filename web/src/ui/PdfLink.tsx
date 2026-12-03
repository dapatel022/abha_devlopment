/**
 * A report PDF in two presses (WD-7): "Get the PDF" asks the API for a 5-minute link; "Open the PDF" opens it in a NEW
 * tab (`noopener noreferrer`), never an iframe or embed. Only a URL of the form `/api/v1/files/onf_…` is ever opened
 * (the API answers PDFs with `CSP: sandbox`); anything else is refused as an error. The link leaves the page when it
 * expires — judged on the SERVER's clock (a phone whose clock runs fast would otherwise never see the link: web review
 * r1, Y-5); the server's own 404/410 at download stays the real limit.
 */
import { useEffect, useState } from 'react';
import { serverNow } from '../api/client';
import type { Schemas } from '../api/types';
import { ErrorNotice } from './ErrorNotice';
import { useWrite } from './useWrite';

export const FILE_URL = /^\/api\/v1\/files\/onf_[A-Za-z0-9_-]{20,100}$/;

export interface PdfText {
  get: string;
  open: string;
  minutes(m: number): string;
  expired: string;
  bad: string;
}

export function PdfLink({ request, text }: { request: () => Promise<Schemas['DownloadLink']>; text: PdfText }) {
  const [link, setLink] = useState<{ url: string; expires: number } | null>(null);
  const [bad, setBad] = useState(false);
  const [expired, setExpired] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const write = useWrite();

  useEffect(() => {
    if (!link) return undefined;
    const t = window.setInterval(() => {
      const at = Date.now();
      setNow(at);
      if (at >= link.expires) { setLink(null); setExpired(true); }
    }, 1000);
    return () => window.clearInterval(t);
  }, [link]);

  function get() {
    setBad(false);
    setExpired(false);
    void write.run(async () => {
      const out = await request();
      const serverExpires = Date.parse(out.expires_at);
      if (!FILE_URL.test(out.url) || Number.isNaN(serverExpires)) { setBad(true); return; }
      // Time left on the server's clock, counted down on this device's clock.
      const expires = Date.now() + (serverExpires - serverNow());
      setNow(Date.now());
      setLink({ url: out.url, expires });
    });
  }

  const minutes = link ? Math.max(0, Math.ceil((link.expires - now) / 60_000)) : 0;
  return (
    <div className="pdf-link">
      {link ? (
        <>
          <a href={link.url} target="_blank" rel="noopener noreferrer">{text.open}</a>
          <span className="hint"> {text.minutes(minutes)}</span>
        </>
      ) : <button type="button" disabled={write.busy} onClick={get}>{text.get}</button>}
      {expired ? <p className="hint">{text.expired}</p> : null}
      {bad ? <p role="alert" className="notice tone-warning">{text.bad}</p> : null}
      <ErrorNotice error={write.error} />
    </div>
  );
}
