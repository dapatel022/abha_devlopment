/**
 * Every string of the lab pages (plan WEB A15–A19), in their own file so only the lab chunk carries them (the entry
 * chunk counts toward the patient pages' 150 KB budget). Wording the API sends (`message`, `explanations`,
 * `billing_stage_note`, `credit_explanation`, refusals) is NOT here: it is rendered as sent.
 */
import type { Schemas } from '../api/types';

const REASONS_ELIGIBILITY: Record<string, string> = {
  NOT_APPROVED: 'the network has not approved this lab yet',
  CHANNEL_NOT_CONFIRMED: 'the lab\'s contact number or address is not confirmed yet',
  NOT_ACCEPTING_ORDERS: 'the lab is not accepting orders (the switch above is off)',
  SUSPENDED: 'the lab is suspended',
  REVERIFICATION_REQUIRED: 'the network must check the lab\'s changed details again',
  NO_PRICED_TESTS: 'no test has a price yet (add prices in Tests and prices)',
};

export const LT = {
  // ----------------------------------------------------------------------------------------------- A18 tests/prices
  tests: {
    explain: 'The tests your lab offers and their prices. Doctors and patients see these prices in the lab list. '
      + 'Prices are in rupees and include everything the patient pays the lab for the test.',
    noPrices: 'No test has a price yet, so the lab list does not show your lab. Add at least one price below.',
    listCaption: 'Tests your lab offers',
    columns: { test: 'Test', code: 'Network code', price: 'Price', labCode: 'Your own code', state: 'Offered',
      updated: 'Last changed', actions: 'Actions' },
    offered: 'Offered',
    withdrawn: 'Withdrawn',
    retired: 'Retired by the network (not orderable)',
    none: 'No tests yet.',
    changePrice: (name: string) => `New price for ${name} (₹)`,
    savePrice: (name: string) => `Save the price of ${name}`,
    withdraw: (name: string) => `Withdraw ${name}`,
    withdrawTitle: 'Stop offering this test?',
    withdrawBody: 'Doctors and patients no longer find your lab for this test. Orders already sent to your lab are not '
      + 'affected. You can offer it again later by giving it a price.',
    withdrawConfirm: 'Stop offering it',
    addTitle: 'Offer a test',
    chooseTest: 'Test',
    choose: 'Choose a test',
    price: 'Price in rupees',
    priceHint: 'For example 450 or 450.50. At most ₹1,00,000.',
    labCode: 'Your own code for this test (optional)',
    labCodeHint: 'The code your lab system uses, if any: letters, digits, . _ / - (at most 40).',
    save: 'Save the price',
    saved: (name: string, rupees: string) => `Saved: ${name} at ₹${rupees}.`,
    bulkTitle: 'Change many prices at once',
    bulkExplain: 'One test per line: the network code, a comma, the price in rupees, and optionally a comma and your '
      + 'own code. For example "CBC,300" or "HBA1C,450.50,HBA-01". Either every line is saved or none is.',
    bulkText: 'Price lines',
    bulkWithdraw: 'Also stop offering every test that is not in these lines',
    bulkSend: 'Save all these prices',
    bulkDone: (o: Schemas['LabTestBulkResult']) => `Saved. New: ${o.created}, changed: ${o.updated}, unchanged: `
      + `${o.unchanged}, offered again: ${o.reinstated}, stopped: ${o.withdrawn}.`,
    bulkRefused: 'Nothing was changed. ',
    errors: {
      test: 'Choose a test.',
      price: 'Enter a price in rupees, more than ₹0 and at most ₹1,00,000, with at most 2 decimals.',
      labCode: 'Your own code may hold letters, digits and . _ / - only (at most 40).',
      bulkEmpty: 'Write at least one line.',
      bulkLine: (n: number, why: string) => `Line ${n}: ${why}`,
      bulkShape: 'write the code, a comma and the price',
      bulkUnknown: (code: string) => `"${code}" is not a test in the network's list`,
      bulkTwice: (code: string) => `"${code}" appears more than once`,
      bulkPrice: 'the price is not an amount in rupees between ₹0.01 and ₹1,00,000',
      bulkLabCode: 'your own code may hold letters, digits and . _ / - only',
      bulkTooMany: 'At most 500 lines at once.',
      bulkSeveral: 'Some lines need fixing (listed below). Nothing was sent.',
    },
  },
  // ----------------------------------------------------------------------------------------------- A18 profile
  profile: {
    acceptingTitle: 'Accepting orders',
    accepting: 'Accept new orders',
    acceptingHint: 'Turn this off for holidays or when the lab is too busy. Orders you already accepted are not affected.',
    acceptingOn: 'Your lab is accepting new orders.',
    acceptingOff: 'Your lab is NOT accepting new orders.',
    acceptingSaved: (on: boolean) => (on ? 'Saved: your lab accepts new orders.' : 'Saved: your lab does not accept new orders.'),
    listed: 'The lab list shows your lab to doctors and patients.',
    notListed: 'The lab list does NOT show your lab, because:',
    eligibilityReasons: REASONS_ELIGIBILITY,
    unknownReason: (code: string) => `another reason (${code}) — the network team can explain`,
    detailsTitle: 'Lab details',
    legalName: 'Legal name of the lab',
    line1: 'Address line 1',
    line2: 'Address line 2 (optional)',
    city: 'City or town',
    district: 'District (optional)',
    state: 'State',
    pincode: 'Pincode',
    ceNumber: 'Clinical establishment registration number',
    ceState: 'State of the registration',
    hfr: 'HFR (facility registry) id (optional)',
    hfrHint: 'IN followed by 10 digits. The network checks it before it is used.',
    nabl: 'NABL certificate number (optional)',
    nablHint: 'The network checks it with NABL before your lab is shown as accredited.',
    webhook: 'Webhook address for your own software (optional)',
    webhookHint: 'An https:// address. The network checks a new address before sending anything to it.',
    hoursTitle: 'Opening hours',
    save: 'Save the changes',
    noChange: 'Nothing was changed.',
    saved: 'Saved.',
    identityTitle: 'Pause new orders until the network checks again?',
    identityBody: (fields: string) => `You changed ${fields}. The network checks these details again before they `
      + 'apply to new business: until then the lab list does not show your lab and no new order can choose it. Orders '
      + 'you already have continue as usual.',
    identityConfirm: 'Save and wait for the check',
    identityFields: { legal_name: 'the legal name', address: 'the address', ce_registration: 'the registration' } as Record<string, string>,
    pendingTitle: 'Waiting for the network\'s check',
    heldNames: { hfr_id: 'HFR (facility registry) id', nabl_number: 'NABL certificate number',
      address_line2: 'Address line 2', webhook_url: 'Webhook address' } as Record<string, string>,
    pendingExplain: 'These changes are held until the network checks them. The value in use until then is shown beside each.',
    pendingRow: (what: string, now: string, next: string) => `${what}: in use now ${now}; waiting: ${next}`,
    nothingInUse: 'none',
    heldNote: 'A new HFR id, NABL number, second address line or webhook address is held for the network\'s check; the '
      + 'one in use stays until then.',
    accreditedYes: 'NABL accredited — checked by the network',
    accreditedNo: (n: string) => `NABL number ${n} is on record but the network has not checked it yet, so your lab is `
      + 'not shown as accredited.',
    accreditedNone: 'No NABL number on record: your lab is not shown as accredited.',
    locationTitle: 'Location',
    location: (lat: string, lon: string) => `Location on record: latitude ${lat}, longitude ${lon}.`,
    noLocation: 'No location is on record.',
    locationExplain: 'Distances in the lab list are measured from this point. Changing it from a pincode is added in a '
      + 'later step; until then the network team can change it for you.',
    errors: {
      legalName: 'Enter the lab\'s legal name (at least 2 characters).',
      line1: 'Enter the first address line.',
      city: 'Enter the city or town.',
      state: 'Choose the state.',
      pincode: 'Enter a 6-digit pincode that does not start with 0.',
      ceNumber: 'Enter the registration number: letters, digits and / . _ - (2 to 50).',
      ceState: 'Choose the state of the registration.',
      hfr: 'Write the HFR id as IN followed by 10 digits.',
      nabl: 'Write the NABL number with letters, digits, / and - only (2 to 30).',
      webhook: 'Write an address that starts with https://',
      hfrInUse: 'The network already has this HFR id on record for another lab. Check the id; if it is yours, the '
        + 'network team will help.',
    },
  },
  // ----------------------------------------------------------------------------------------------- A18 ABHA readiness
  abha: {
    explain: 'Whether new reports from your lab can be added to patients\' ABHA health records (when the patient agrees). '
      + 'The network sets these details with you; this page only shows them.',
    off: 'The connection to ABHA (ABDM) is switched off for the whole network at the moment. Nothing is added to ABHA '
      + 'records by any lab until it is switched on.',
    ready: 'Ready: new reports can be added to patients\' ABHA records when they agree.',
    notReady: 'Not ready: new reports are NOT added to ABHA records yet. What is missing:',
    served: 'Records already added from your lab are still available to patients.',
    notServed: 'Records already added from your lab are NOT being served at the moment.',
    hipName: (n: string) => `Name patients see in their ABHA app: ${n}`,
    noHipName: 'Name patients see in their ABHA app: not set yet.',
    bridgeMissing: 'ABDM stopped listing your lab under the network since',
  },
} as const;
