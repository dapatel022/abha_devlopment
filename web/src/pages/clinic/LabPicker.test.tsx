import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { setCredentialSource } from '../../api/client';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { fakeServer, json, refusal, type Seen } from '../../test/server';
import { LabPicker } from './LabPicker';

afterEach(() => { vi.unstubAllGlobals(); });
beforeEach(() => {
  setCredentialSource({ session: () => ({ token: 'ons_t', membershipId: 'm1' }), patient: () => null });
});

function lab(id: string, name: string, km: number, total: number,
  over: Partial<Schemas['LabListItem']> = {}): Schemas['LabListItem'] {
  return { lab_id: id, name, distance_km: km, total_price_paise: total, total_price_rupees: (total / 100).toFixed(2),
    accredited: false, doctor_shortlisted: false,
    address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' },
    opening_hours: [{ day: 'MON', opens: '07:00', closes: '20:00' }, { day: 'TUE', opens: '07:00', closes: '13:00' }],
    prices: [{ code: 'CBC', price_paise: total, price_rupees: (total / 100).toFixed(2) }], ...over };
}

// Deliberately out of name order AND out of price order: only the server's order may show.
const ROWS = [lab('l3', 'Zeta Labs', 0.44, 90000), lab('l1', 'Alpha Diagnostics', 1.26, 30000),
  lab('l2', 'Mid Lab', 2.05, 150000)];

function page(items: Schemas['LabListItem'][], over: Partial<Schemas['LabListOut']> = {}): Schemas['LabListOut'] {
  return { items, total: items.length, limit: 20, offset: 0, sort: 'distance', radius_km: 10, tests: ['CBC'],
    location_approximate: false, ...over };
}

async function search(user: ReturnType<typeof userEvent.setup>, pincode = '560034') {
  await user.type(screen.getByLabelText(/Patient's pincode/), pincode);
  await user.click(screen.getByRole('button', { name: 'Show labs' }));
}

describe('lab picker', () => {
  test('lab_rows_render_in_the_servers_order', async () => {
    const user = userEvent.setup();
    fakeServer({ 'GET /api/v1/lab-list': () => json(200, page(ROWS)) });
    render(<LabPicker tests={['CBC']} showDoctorMarks={false} value={null} onChange={() => undefined} />);
    await search(user);
    await screen.findByText('Zeta Labs');
    const names = screen.getAllByTestId('lab-name').map((n) => n.textContent);
    expect(names).toEqual(['Zeta Labs', 'Alpha Diagnostics', 'Mid Lab']);
  });

  test('price_order_uses_the_server_sort_param', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ 'GET /api/v1/lab-list': (c: Seen) => {
      const sort = new URL(c.url, 'http://x').searchParams.get('sort');
      return json(200, page(sort === 'price' ? [ROWS[1]!, ROWS[0]!, ROWS[2]!] : ROWS, { sort: sort ?? 'distance' }));
    } });
    render(<LabPicker tests={['CBC', 'HBA1C']} showDoctorMarks={false} value={null} onChange={() => undefined} />);
    await search(user);
    await screen.findByText('Zeta Labs');
    expect(server.called('GET /api/v1/lab-list')[0]!.url).toBe('/api/v1/lab-list?tests=CBC%2CHBA1C&pincode=560034&sort=distance&limit=20&offset=0');
    await user.click(screen.getByLabelText('Lowest price first'));
    await waitFor(() => expect(server.called('GET /api/v1/lab-list').at(-1)!.url).toContain('sort=price'));
    await waitFor(() => expect(screen.getAllByTestId('lab-name').map((n) => n.textContent))
      .toEqual(['Alpha Diagnostics', 'Zeta Labs', 'Mid Lab']));
  });

  test('lab_row_shows_km_one_decimal_total_per_test_rupees_opening_hours_and_accredited_words', async () => {
    const user = userEvent.setup();
    fakeServer({ 'GET /api/v1/lab-list': () => json(200, page([lab('l1', 'Alpha Diagnostics', 1.26, 140000, {
      accredited: true, prices: [{ code: 'CBC', price_paise: 30000, price_rupees: '300.00' },
        { code: 'HBA1C', price_paise: 110000, price_rupees: '1100.00' }] })])) });
    render(<LabPicker tests={['CBC', 'HBA1C']} showDoctorMarks={false} value={null} onChange={() => undefined} />);
    await search(user);
    const row = (await screen.findByText('Alpha Diagnostics')).closest('li')!;
    const r = within(row);
    expect(r.getByText('1.3 km')).toBeInTheDocument();
    expect(r.getByText('₹1,400.00')).toBeInTheDocument();
    expect(r.getByText('₹300.00')).toBeInTheDocument();
    expect(r.getByText('₹1,100.00')).toBeInTheDocument();
    expect(r.getByText(/Mon 07:00–20:00/)).toBeInTheDocument();
    expect(r.getByText(/Tue 07:00–13:00/)).toBeInTheDocument();
    expect(r.getByText('Accredited (NABL)')).toBeInTheDocument();
  });

  test('shortlist_mark_never_reorders', async () => {
    const user = userEvent.setup();
    const rows = [ROWS[0]!, { ...ROWS[1]!, doctor_shortlisted: true }, ROWS[2]!];
    const server = fakeServer({ 'GET /api/v1/lab-list': () => json(200, page(rows)) });
    render(<LabPicker tests={['CBC']} doctorId="d0000000-0000-4000-8000-000000000001" showDoctorMarks value={null}
      onChange={() => undefined} />);
    await search(user);
    await screen.findByText('Zeta Labs');
    expect(screen.getAllByTestId('lab-name').map((n) => n.textContent)).toEqual(['Zeta Labs', 'Alpha Diagnostics', 'Mid Lab']);
    const marked = screen.getByText('Alpha Diagnostics').closest('li')!;
    expect(within(marked).getByText("On the doctor's shortlist")).toBeInTheDocument();
    expect(server.called('GET /api/v1/lab-list')[0]!.url).toContain('doctor_id=d0000000-0000-4000-8000-000000000001');
  });

  test('name_search_says_within_radius', async () => {
    const user = userEvent.setup();
    const server = fakeServer({ 'GET /api/v1/lab-list': () => json(200, page([ROWS[1]!], { radius_km: 10 })) });
    render(<LabPicker tests={['CBC']} showDoctorMarks={false} value={null} onChange={() => undefined} />);
    await user.type(screen.getByLabelText(/Part of the lab's name/), 'alpha');
    await search(user);
    expect(await screen.findByText(/searched only within 10 km of pincode 560034/)).toBeInTheDocument();
    expect(server.called('GET /api/v1/lab-list')[0]!.url).toContain('name=alpha');
  });

  test('location_approximate_notice', async () => {
    const user = userEvent.setup();
    fakeServer({ 'GET /api/v1/lab-list': () => json(200, page(ROWS, { location_approximate: true })) });
    render(<LabPicker tests={['CBC']} showDoctorMarks={false} value={null} onChange={() => undefined} />);
    await search(user);
    expect(await screen.findByText(/location of this pincode is approximate/)).toBeInTheDocument();
  });

  test('pincode_unknown_says_share_a_location', async () => {
    const user = userEvent.setup();
    fakeServer({ 'GET /api/v1/lab-list': () => refusal(422, 'PINCODE_UNKNOWN',
      'This pincode has no location yet; share a location instead', 'pincode') });
    render(<LabPicker tests={['CBC']} showDoctorMarks={false} value={null} onChange={() => undefined} />);
    await search(user, '110099');
    expect(await screen.findByText(/This pincode has no location yet; share a location instead/)).toBeInTheDocument();
  });

  test('choosing_a_lab_tells_the_form', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    fakeServer({ 'GET /api/v1/lab-list': () => json(200, page(ROWS)) });
    render(<LabPicker tests={['CBC']} showDoctorMarks={false} value={null} onChange={onChange} />);
    await search(user);
    await user.click(await screen.findByRole('radio', { name: /Alpha Diagnostics/ }));
    expect(onChange).toHaveBeenCalledWith('l1', 'Alpha Diagnostics');
  });

  test('lab_picker_is_axe_clean', async () => {
    const user = userEvent.setup();
    fakeServer({ 'GET /api/v1/lab-list': () => json(200, page(ROWS, { location_approximate: true })) });
    const { container } = render(<LabPicker tests={['CBC']} showDoctorMarks value={null} onChange={() => undefined} />);
    await search(user);
    await screen.findByText('Zeta Labs');
    await expectNoAxeViolations(container);
  });
});
