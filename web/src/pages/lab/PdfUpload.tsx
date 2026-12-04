/**
 * Choose a report PDF and upload it (POST /api/v1/lab/orders/{id}/report-files — the raw file as application/pdf;
 * backend/app/results/router_lab.py). A file that is not a PDF or is over 20 MiB (REPORT_MAX_BYTES) is refused BEFORE
 * any upload; the server's own refusal (413 REPORT_TOO_LARGE, 422 REPORT_NOT_PDF, 429 TOO_MANY_UPLOADS) is shown in its
 * words. The button is disabled while uploading, so a second click never starts a second upload (an extra unattached
 * file would be harmless anyway: the server caps them at 10 a day). The upload answer's `file_id` is handed up.
 */
import { useId, useState } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { LT } from '../../text/lab';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Icon } from '../../ui/Icon';
import { useWrite } from '../../ui/useWrite';

const U = LT.upload;
export const REPORT_MAX_BYTES = 20 * 1024 * 1024;

export function isPdf(file: File): boolean {
  return file.type === 'application/pdf' || (file.type === '' && /\.pdf$/i.test(file.name));
}

export function PdfUpload({ orderId, onUploaded, uploaded, uploadedName = null }: {
  orderId: string;
  /** The uploaded file and the chosen file's name; `null` when the person chose another file (or none). */
  onUploaded: (file: Schemas['FileUploaded'] | null, name: string | null) => void;
  uploaded: Schemas['FileUploaded'] | null;
  /** The name of the file already uploaded (kept by a draft above this component, web review r2 Z-3). */
  uploadedName?: string | null;
}) {
  const id = useId();
  const [file, setFile] = useState<File | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const write = useWrite();

  function choose(f: File | null) {
    setFile(f);
    onUploaded(null, null);
    write.setError(null);
    if (!f) { setProblem(null); return; }
    if (!isPdf(f)) setProblem(U.notPdf);
    else if (f.size > REPORT_MAX_BYTES) setProblem(U.tooBig(U.size(f.size)));
    else setProblem(null);
  }

  function upload() {
    if (!file || problem) return;
    void write.run(async () => {
      const out = await api<Schemas['FileUploaded']>('POST', apiPath`/api/v1/lab/orders/${orderId}/report-files`,
        { raw: file, contentType: 'application/pdf' });
      onUploaded(out, file.name);
    });
  }

  const name = file?.name ?? uploadedName;
  if (uploaded && name) {
    return (
      <div className="field">
        <p role="status" className="notice tone-ok"><Icon name="check" /> {U.uploaded(name, U.size(uploaded.size_bytes))}</p>
        <button type="button" onClick={() => choose(null)}>{U.another}</button>
      </div>
    );
  }
  return (
    <div className={problem ? 'field has-error' : 'field'}>
      <label htmlFor={id}>{U.file}</label>
      <p id={`${id}-hint`} className="hint">{U.fileHint}</p>
      <input id={id} type="file" accept="application/pdf,.pdf" aria-describedby={`${id}-hint`} aria-invalid={Boolean(problem)}
        onChange={(e) => choose(e.target.files?.[0] ?? null)} />
      {problem ? <p className="field-error" role="alert"><Icon name="alert" /> {problem}</p> : null}
      <ErrorNotice error={write.error} />
      <button type="button" disabled={!file || Boolean(problem) || write.busy} onClick={upload}>
        {write.busy ? U.uploading : U.upload}
      </button>
    </div>
  );
}
