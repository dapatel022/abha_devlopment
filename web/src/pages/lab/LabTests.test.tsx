import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LADMIN_M, LSTAFF_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';
import { labProfile } from '../../test/lab';

afterEach(() => { vi.unstubAllGlobals(); });

function cat(code: string, name: string, over: Partial<Schemas['CatalogueTestOut']> = {}): Schemas['CatalogueTestOut'] {
  return { id: `t-${code}`, code, name, components: [], is_panel: false, loinc_code: null, retired: false,
    specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED', ...over };
}
const CATALOGUE = [cat('CBC', 'Complete blood count'), cat('HBA1C', 'HbA1c'), cat('LIPID', 'Lipid profile'),
  cat('OLD', 'Retired test', { retired: true })];

function offer(code: string, name: string, paise: number, over: Partial<Schemas['LabTestOut']> = {}): Schemas['LabTestOut'] {
  return { code, name, is_panel: false, specimen: 'WHOLE_BLOOD', price_paise: paise,
    price_rupees: `${Math.trunc(paise / 100)}.${String(paise % 100).padStart(2, '0')}`, lab_code: null, active: true,
    test_retired: false, updated_at: '2026-12-01T08:35:00Z', ...over };
}

function setup(items: Schemas['LabTestOut'][] = [offer('CBC', 'Complete blood count', 30000)],
  over: Record<string, Handler> = {}) {
  storeSession({ membershipId: LADMIN_M.id });
  let list = items;
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([LADMIN_M])),
    'GET /api/v1/members/me': () => json(200, labProfile()),
    'GET /api/v1/members/me/eligibility': () => json(200, { can_receive_orders: list.some((i) => i.active),
      can_send_orders: null, reasons: list.some((i) => i.active) ? [] : ['NO_PRICED_TESTS'] } satisfies Schemas['EligibilityOut']),
    'GET /api/v1/members/me/tests': () => json(200, { items: list, total: list.length } satisfies Schemas['LabTestPage']),
    'GET /api/v1/catalogue/tests': () => json(200, { items: CATALOGUE, total: CATALOGUE.length } satisfies Schemas['CataloguePage']),
    'PUT /api/v1/members/me/tests/HBA1C': (c) => {
      const body = c.body as Schemas['LabTestSet'];
      const out = offer('HBA1C', 'HbA1c', body.price_paise);
      list = [...list, out];
      return json(200, out);
    },
    'PUT /api/v1/members/me/tests/CBC': (c) => json(200, offer('CBC', 'Complete blood count', (c.body as Schemas['LabTestSet']).price_paise)),
    'POST /api/v1/members/me/tests/CBC/withdraw': () => {
      list = list.map((i) => (i.code === 'CBC' ? { ...i, active: false } : i));
      return json(200, offer('CBC', 'Complete blood count', 30000, { active: false }));
    },
    ...over,
  });
}

describe('lab tests and prices', () => {
  test('price_typed_in_rupees_is_sent_as_integer_paise', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/lab/tests');
    await user.selectOptions(await screen.findByRole('combobox', { name: /^Test/ }), 'HBA1C');
    // the retired test is never offered for a new price
    expect(within(screen.getByRole('combobox', { name: /^Test/ })).queryByRole('option', { name: /Retired test/ })).toBeNull();
    await user.type(screen.getByLabelText(/^Price in rupees/), '0.29');
    await user.type(screen.getByLabelText(/Your own code for this test/), 'HBA-01');
    await user.click(screen.getByRole('button', { name: 'Save the price' }));
    await waitFor(() => expect(server.called('PUT /api/v1/members/me/tests/HBA1C')).toHaveLength(1));
    // kills: parseFloat('0.29') * 100 = 28.999…
    expect(server.called('PUT /api/v1/members/me/tests/HBA1C')[0]!.body).toEqual({ price_paise: 29, lab_code: 'HBA-01' });
    expect(await screen.findByText('Saved: HbA1c at ₹0.29.')).toBeInTheDocument();

    // a row's own price change
    const input = screen.getByLabelText('New price for Complete blood count (₹)');
    await user.clear(input);
    await user.type(input, '1,234.5');
    await user.click(screen.getByRole('button', { name: 'Save the price of Complete blood count' }));
    await waitFor(() => expect(server.called('PUT /api/v1/members/me/tests/CBC')).toHaveLength(1));
    expect(server.called('PUT /api/v1/members/me/tests/CBC')[0]!.body).toEqual({ price_paise: 123450 });
  });

  test('a_bad_price_is_refused_on_its_field_before_sending', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/lab/tests');
    await user.selectOptions(await screen.findByRole('combobox', { name: /^Test/ }), 'HBA1C');
    await user.type(screen.getByLabelText(/^Price in rupees/), '12.345');
    await user.click(screen.getByRole('button', { name: 'Save the price' }));
    expect(await screen.findByText(/Enter a price in rupees/)).toBeInTheDocument();
    expect(server.called('PUT /api/v1/members/me/tests/HBA1C')).toHaveLength(0);
  });

  test('bulk_csv_all_or_nothing', async () => {
    const user = userEvent.setup();
    const server = setup([], {
      'POST /api/v1/members/me/tests/bulk': () => refusal(422, 'VALIDATION_ERROR', 'items.1.price_paise: too large', 'items'),
    });
    renderAt('/lab/tests');
    const box = await screen.findByLabelText(/^Price lines/);
    await user.type(box, 'CBC,300{enter}NOPE,12{enter}HBA1C,abc');
    await user.click(screen.getByRole('button', { name: 'Save all these prices' }));
    // every bad line named; nothing sent (kills: sending the good lines only)
    expect(await screen.findByText(/Line 2: "NOPE" is not a test/)).toBeInTheDocument();
    expect(screen.getByText(/Line 3: the price is not an amount/)).toBeInTheDocument();
    expect(server.called('POST /api/v1/members/me/tests/bulk')).toHaveLength(0);

    await user.clear(box);
    await user.type(box, 'CBC,300{enter}HBA1C,450.50,HBA-01');
    await user.click(screen.getByRole('checkbox', { name: /Also stop offering every test/ }));
    await user.click(screen.getByRole('button', { name: 'Save all these prices' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/tests/bulk')).toHaveLength(1));
    expect(server.called('POST /api/v1/members/me/tests/bulk')[0]!.body).toEqual({ items: [
      { code: 'CBC', price_paise: 30000 }, { code: 'HBA1C', price_paise: 45050, lab_code: 'HBA-01' }],
    withdraw_missing: true });
    // the server's refusal: nothing changed, its words shown
    expect(await screen.findByText(/Nothing was changed\. items\.1\.price_paise: too large/)).toBeInTheDocument();
  });

  test('bulk_retry_uses_the_same_key', async () => {
    const user = userEvent.setup();
    let n = 0;
    const server = setup([], {
      'POST /api/v1/members/me/tests/bulk': () => {
        n += 1;
        if (n === 1) return json(503, { detail: { code: 'UNAVAILABLE', message: 'x', field: null } });
        return json(200, { created: 1, updated: 0, unchanged: 0, withdrawn: 0, reinstated: 0,
          items: [offer('CBC', 'Complete blood count', 30000)] } satisfies Schemas['LabTestBulkResult']);
      },
    });
    renderAt('/lab/tests');
    await user.type(await screen.findByLabelText(/^Price lines/), 'CBC,300');
    await user.click(screen.getByRole('button', { name: 'Save all these prices' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/tests/bulk')).toHaveLength(1));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save all these prices' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/tests/bulk')).toHaveLength(2));
    const [a, b] = server.called('POST /api/v1/members/me/tests/bulk');
    expect(a!.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
    expect(b!.headers.get('Idempotency-Key')).toBe(a!.headers.get('Idempotency-Key'));   // kills: a fresh key per press
    expect(await screen.findByText(/Saved\. New: 1, changed: 0/)).toBeInTheDocument();
  });

  test('withdraw_confirms', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/lab/tests');
    await user.click(await screen.findByRole('button', { name: 'Withdraw Complete blood count' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText(/Orders already sent to your lab are not affected/)).toBeInTheDocument();
    expect(server.called('POST /api/v1/members/me/tests/CBC/withdraw')).toHaveLength(0);   // kills: no confirmation
    await user.click(within(dialog).getByRole('button', { name: 'Stop offering it' }));
    await waitFor(() => expect(server.called('POST /api/v1/members/me/tests/CBC/withdraw')).toHaveLength(1));
    expect(await screen.findByText('Withdrawn')).toBeInTheDocument();
  });

  test('no_priced_tests_banner', async () => {
    setup([offer('CBC', 'Complete blood count', 30000, { active: false })]);
    renderAt('/lab/tests');
    expect(await screen.findByText(/No test has a price yet, so the lab list does not show your lab. Add at least one/))
      .toBeInTheDocument();
  });

  test('lab_staff_sees_no_tests_page', async () => {
    storeSession({ membershipId: LSTAFF_M.id });
    fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([LSTAFF_M])) });
    renderAt('/lab/tests');
    expect(await screen.findByRole('heading', { name: 'This page is not for your role' })).toBeInTheDocument();
  });

  test('tests_page_is_axe_clean', async () => {
    setup();
    renderAt('/lab/tests');
    await screen.findByText('Complete blood count', { selector: 'td *, td' });
    await expectNoAxeViolations(document.body);
  });
});
