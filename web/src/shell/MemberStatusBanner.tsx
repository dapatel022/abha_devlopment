/**
 * The member's own standing, said once at the top of every page (plan WEB A9; carry-forward l.109): waiting for the
 * network's check, suspended (with the reason and what still works, R-01), changes awaiting a re-check, and for an
 * approved lab the two reasons the lab list does not show it (not accepting orders, no priced test). Reads
 * GET /members/me (and /members/me/eligibility for labs) once per membership. A failed read shows nothing here: the
 * page itself reports the failure.
 */
import { api } from '../api/client';
import type { Schemas } from '../api/types';
import { TEXT } from '../text/en';
import { Icon } from '../ui/Icon';
import { useApi } from '../ui/useApi';

type Profile = Schemas['MemberProfileOut'];
type Eligibility = Schemas['EligibilityOut'];
const S = TEXT.status;

function fieldWords(fields: string[]): string {
  return fields.map((f) => S.fields[f] ?? f.replace(/_/g, ' ')).join(', ');
}

export function MemberStatusBanner({ kind }: { kind: string | null }) {
  const profile = useApi<Profile>((signal) => api<Profile>('GET', '/api/v1/members/me', { signal }), [],
    { isEmpty: () => false });
  const isLab = kind === 'LAB';
  const eligibility = useApi<Eligibility | null>((signal) => (isLab
    ? api<Eligibility>('GET', '/api/v1/members/me/eligibility', { signal }) : Promise.resolve(null)), [isLab],
  { isEmpty: () => false });
  const p = profile.data;
  if (profile.state !== 'ready' || !p) return null;
  const lines: Array<{ key: string; tone: 'warning' | 'info'; text: string }> = [];
  if (p.verification_status === 'PENDING') lines.push({ key: 'pending', tone: 'info', text: S.pending });
  if (p.suspended) {
    const reason = (p.suspension_reason && S.suspensionReasons[p.suspension_reason]) || S.unknownReason;
    lines.push({ key: 'suspended', tone: 'warning', text: `${S.suspended(reason)} ${S.suspendedMore}` });
  }
  const fields = p.reverification_fields ?? [];
  if (p.reverification_required || fields.length > 0) {
    lines.push({ key: 'reverify', tone: 'warning', text: `${S.reverify} ${fieldWords(fields)}.` });
  }
  const reasons = eligibility.data?.reasons ?? [];
  if (isLab && p.verification_status === 'APPROVED' && !p.suspended) {
    if (reasons.includes('NOT_ACCEPTING_ORDERS')) lines.push({ key: 'accepting', tone: 'info', text: S.notAccepting });
    if (reasons.includes('NO_PRICED_TESTS')) lines.push({ key: 'prices', tone: 'info', text: S.noPrices });
  }
  if (lines.length === 0) return null;
  return (
    <div data-testid="member-status" role="status" className="member-status">
      {lines.map((l) => (
        <p key={l.key} className={`notice tone-${l.tone}`}><Icon name={l.tone === 'warning' ? 'alert' : 'info'} /> {l.text}</p>
      ))}
    </div>
  );
}
