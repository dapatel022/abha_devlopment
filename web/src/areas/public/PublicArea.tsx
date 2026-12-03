import ClaimKey from '../../pages/public/ClaimKey';
import Join from '../../pages/public/Join';

/** Invite and key-claim links (plan WEB A8): one lazy chunk, no session needed. */
export default function PublicArea({ kind }: { kind: 'join' | 'claim-key' }) {
  return kind === 'join' ? <Join /> : <ClaimKey />;
}
