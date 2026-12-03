import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { DOCTOR_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const ENTRY: Schemas['ShortlistItem'] = { id: 'e1', lab_id: 'l9', doctor_id: 'd1', clinic_id: 'c1', added_at: '2026-12-01T08:35:00Z',
  name: 'Hill Lab', can_receive_orders: false };
const ROW: Schemas['LabListItem'] = { lab_id: 'l1', name: 'Alpha Diagnostics', distance_km: 1.2, total_price_paise: 30000,
  total_price_rupees: '300.00', accredited: false, doctor_shortlisted: false,
  address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' }, opening_hours: [],
  prices: [{ code: 'CBC', price_paise: 30000, price_rupees: '300.00' }] };

function setup() {
  storeSession({ membershipId: DOCTOR_M.id });
  let items = [ENTRY];
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
    'GET /api/v1/lab-shortlist': () => json(200, { items } satisfies Schemas['ShortlistPage']),
    'GET /api/v1/catalogue/tests': () => json(200, { items: [{ id: 't1', code: 'CBC', name: 'Complete blood count',
      components: [], is_panel: false, loinc_code: null, retired: false, specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' }], total: 1 } satisfies Schemas['CataloguePage']),
    'GET /api/v1/lab-list': () => json(200, { items: [ROW], total: 1, limit: 20, offset: 0, sort: 'distance',
      radius_km: 10, tests: ['CBC'], location_approximate: false } satisfies Schemas['LabListOut']),
    'POST /api/v1/lab-shortlist': () => { items = [...items, { ...ENTRY, id: 'e2', lab_id: 'l1', name: 'Alpha Diagnostics',
      can_receive_orders: true }]; return json(201, { id: 'e2', lab_id: 'l1', doctor_id: 'd1', clinic_id: 'c1',
      added_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ShortlistEntryOut']); },
    'POST /api/v1/lab-shortlist/l9/remove': () => { items = items.filter((i) => i.lab_id !== 'l9');
      return json(200, { lab_id: 'l9', removed: true } satisfies Schemas['ShortlistRemoved']); },
  });
}

describe('shortlist', () => {
  test('doctor_reaches_the_shortlist_page_and_adds_and_removes', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/orders');
    await user.click(await screen.findByRole('link', { name: 'Shortlist' }));
    expect(await screen.findByText('Hill Lab')).toBeInTheDocument();
    expect(screen.getByText(/not taking orders now/)).toBeInTheDocument();
    expect(screen.getByText(/never moves a lab up/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText(/Find labs that do/), 'CBC');
    await user.type(screen.getByLabelText(/Patient's pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    await user.click(await screen.findByRole('radio', { name: /Alpha Diagnostics/ }));
    await user.click(screen.getByRole('button', { name: 'Add Alpha Diagnostics to your shortlist' }));
    await waitFor(() => expect(server.called('POST /api/v1/lab-shortlist')).toHaveLength(1));
    await user.click(screen.getByRole('button', { name: 'Remove Hill Lab from your shortlist' }));
    await waitFor(() => expect(screen.queryByText('Hill Lab')).toBeNull());
    expect(server.called('POST /api/v1/lab-shortlist/l9/remove')).toHaveLength(1);
  });

  test('shortlist_add_carries_an_idempotency_key', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/clinic/shortlist');
    await user.selectOptions(await screen.findByLabelText(/Find labs that do/), 'CBC');
    await user.type(screen.getByLabelText(/Patient's pincode/), '560034');
    await user.click(screen.getByRole('button', { name: 'Show labs' }));
    await user.click(await screen.findByRole('radio', { name: /Alpha Diagnostics/ }));
    await user.click(screen.getByRole('button', { name: 'Add Alpha Diagnostics to your shortlist' }));
    await waitFor(() => expect(server.called('POST /api/v1/lab-shortlist')).toHaveLength(1));
    const call = server.called('POST /api/v1/lab-shortlist')[0]!;
    expect(call.body).toEqual({ lab_id: 'l1' });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('shortlist_is_axe_clean', async () => {
    setup();
    const { container } = renderAt('/clinic/shortlist');
    await screen.findByText('Hill Lab');
    await expectNoAxeViolations(container);
  });
});
