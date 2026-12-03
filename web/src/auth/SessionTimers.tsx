import { useIdleSignOut } from './idle';
import { IdleWarning } from './IdleWarning';
import { useKeepAlive } from './keepAlive';
import { IDLE_MINUTES, useSession } from './SessionProvider';

/** Idle sign-out + keep-alive for every signed-in page (the dashboard shells). Never on the patient pages. */
export function SessionTimers({ criticalOpen = false }: { criticalOpen?: boolean }) {
  const { signOut } = useSession();
  const idle = useIdleSignOut({ minutes: IDLE_MINUTES, warnSeconds: 60,
    onSignOut: () => { void signOut({ reason: 'idle' }); } });
  useKeepAlive({ everyMs: 300_000 });
  return idle.warning ? <IdleWarning secondsLeft={idle.secondsLeft} onStay={idle.stay} criticalOpen={criticalOpen} /> : null;
}
