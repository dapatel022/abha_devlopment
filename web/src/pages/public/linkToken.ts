/**
 * A texted link's token leaves the address bar and the history at once (Global Constraints; security minor): it is
 * kept in sessionStorage (so a phone's reload keeps the flow) and the address becomes `/join` or `/claim-key`.
 * The token is removed from storage when the link is used up or found dead.
 */
import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router';

export function useLinkToken(storageKey: string, bare: '/join' | '/claim-key'): {
  token: string | null; forget(): void;
} {
  const { token: fromPath } = useParams();
  const navigate = useNavigate();
  const [token] = useState(() => fromPath ?? sessionStorage.getItem(storageKey));
  useEffect(() => {
    if (!fromPath) return;
    sessionStorage.setItem(storageKey, fromPath);
    navigate(bare, { replace: true });
  }, [fromPath, storageKey, bare, navigate]);
  return { token, forget: () => sessionStorage.removeItem(storageKey) };
}
