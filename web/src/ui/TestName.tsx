import { useTestName } from './testNames';

/** The test's NAME with its code in small monospace. `name` given (patient pages: from the order itself) skips the
 *  catalogue; otherwise the session's catalogue names are used, and the code alone shows until they arrive. */
export function TestName({ code, name }: { code: string; name?: string }) {
  const known = useTestName(code, name === undefined);
  const shown = name ?? known;
  return (
    <span className="test-name">
      {shown ? <><span dir="auto">{shown}</span> <span className="mono code">{code}</span></>
        : <span className="mono code">{code}</span>}
    </span>
  );
}
