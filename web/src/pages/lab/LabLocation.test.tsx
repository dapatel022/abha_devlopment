/** Web review round 2 (API2-20): the location follows the address's pincode, and a refused pincode is said on its field. */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { fakeServer, json, refusal } from '../../test/server';
import { LabLocation, type PincodePoint } from './LabLocation';

afterEach(() => { vi.unstubAllGlobals(); });

function Probe({ onPoint }: { onPoint: (p: PincodePoint | null) => void }) {
  const [pin, setPin] = useState('560034');
  return (
    <>
      <label>Address pincode <input value={pin} onChange={(e) => setPin(e.target.value)} /></label>
      <LabLocation initialPincode={pin} onPoint={onPoint} />
    </>
  );
}

describe('the lab location (API2-20)', () => {
  test('a_changed_address_pincode_after_a_lookup_clears_the_point_and_takes_the_new_pincode', async () => {
    const user = userEvent.setup();
    fakeServer({ 'GET /api/v1/public/pincodes/560034': () => json(200, { pincode: '560034', latitude: 12.93, longitude: 77.62 } satisfies Schemas['PincodePoint']) });
    const points: Array<PincodePoint | null> = [];
    render(<Probe onPoint={(p) => points.push(p)} />);
    await user.click(screen.getByRole('button', { name: "Find this pincode's location" }));
    expect(await screen.findByTestId('lab-location')).toHaveTextContent('pincode 560034');
    const address = screen.getByLabelText('Address pincode');
    await user.clear(address);
    await user.type(address, '560001');
    // kills: the lab listed at the old pincode's centre after its address moved
    await waitFor(() => expect(screen.getByLabelText(/Pincode for the lab's location/)).toHaveValue('560001'));
    expect(screen.queryByTestId('lab-location')).toBeNull();
    expect(points.at(-1)).toBeNull();
    expect(screen.getByText('The pincode changed: find its location again.')).toBeInTheDocument();
  });

  test('an_unknown_pincode_is_said_on_the_pincode_field', async () => {
    const user = userEvent.setup();
    fakeServer({ 'GET /api/v1/public/pincodes/560034': () => refusal(422, 'PINCODE_UNKNOWN', 'The network does not know this pincode yet.', 'pincode') });
    render(<Probe onPoint={() => undefined} />);
    await user.click(screen.getByRole('button', { name: "Find this pincode's location" }));
    const field = screen.getByLabelText(/Pincode for the lab's location/);
    await waitFor(() => expect(field).toHaveAccessibleDescription(/The network does not know this pincode yet\./));
    expect(field).toHaveAttribute('aria-invalid', 'true');
  });
});
