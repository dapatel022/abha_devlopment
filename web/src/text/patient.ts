/**
 * Every string of the patient's pages (/o), in their own file so only the patient chunk carries them (the /o budget is
 * 150 KB gzip, plan W-5). Sentences the API sends (`notice`, `suggestion.text`, `message`, `critical_notice`,
 * `correction.text`, `question`) are NOT here: they are rendered as sent.
 */
export const PT = {
  title: 'Your test order',
  // ------------------------------------------------------------------------------------------- link and code
  noLinkTitle: 'Open the link from your text message',
  noLinkBody: 'This page opens from the link we texted to the phone number the order was made for.',
  checking: 'Opening your link…',
  notFoundTitle: 'This link cannot be opened',
  notFoundBody: 'The link may have expired or been replaced by a newer text message. Open the newest message about this order.',
  // Plan WEB C1 (coordinator ruling on B1c "find can revoke a live link"): the API answers a replaced, expired or unknown
  // link the same way, so the sentence says "may have".
  notFoundNewer: 'A newer link may have been sent to your phone — use the latest text.',
  // ------------------------------------------------------------------------------------------- new link (C1)
  newLinkButton: 'Text me a new link',
  newLinkExplain: 'We text a new link only to the phone number the order was made for.',
  newLinkSentTitle: 'Check your text messages',
  newLinkSentBody: 'If we can send a new link for this order, it is on its way by text message to the phone number the '
    + 'order was made for. It can take a few minutes. Use the newest text: older links stop working. A new link can be '
    + 'sent at most twice a day for one order, at least 10 minutes apart.',
  /** Web review r2 (Z-9, UX2-14): nothing may arrive (the order's state, the daily limits) — say whom to ask. */
  noTextComes: (whom: string) => `If no text comes within 15 minutes, ask ${whom} for a new link.`,
  noTextComesWhom: 'the clinic or app that sent the order',
  /** Z-9 (UX2-14, API2-11): the LIVE order page has no "new link" button — the API's `get_new_link_text` names one, so
   *  this page says where it is instead. */
  liveNewLink: (whom: string) => 'If this link stops working later, open it anyway: that page lets you ask for a new '
    + `link by text. Or ask ${whom} for a new link.`,
  findLink: 'Lost the text? Find your order with your phone number and order reference',
  newLinkTitle: 'Get a new link to your order',
  newLinkIntro: 'Type the mobile number the order was made for and the order reference. The reference is in the text '
    + 'message about your order and on the slip from your clinic.',
  phoneLabel: 'Mobile number the order was made for',
  phoneHint: '10 digits, for example 98123 40401',
  phoneInvalid: 'Type the 10-digit mobile number the order was made for.',
  refLabel: 'Order reference',
  refHint: 'It looks like 0A1B-2C3D (letters A to F and digits).',
  refInvalid: 'The order reference has 8 letters and digits, like 0A1B-2C3D. Check the text message or the slip.',
  resultLinkNew: 'No results link any more? We can text a new one. Your page here then closes: open the new link from '
    + 'your text messages.',
  // ------------------------------------------------------------------------------------------- who ordered (B2)
  askAbout: (whom: string) => `Questions about this order? Ask ${whom}.`,
  cancelledTitle: 'This order was cancelled',
  cancelledBody: 'This lab order was cancelled. Nothing more will happen with it.',
  codeIntro: (mask: string) => `To protect your details, we send a 6-digit code to ${mask}.`,
  sendCode: 'Send me the code',
  codeSent: (mask: string, minutes: number) => `A code was sent to ${mask}. It works for ${minutes} ${minutes === 1
    ? 'minute' : 'minutes'}.`,
  codeLabel: '6-digit code from the text message',
  codeInvalid: 'Enter the 6 digits of the code.',
  open: 'Open my order',
  resendIn: (s: number) => `You can ask for a new code in ${s} seconds.`,
  resend: 'Send a new code',
  tooMany: 'Too many codes were asked for this phone. Please try again later.',
  // ------------------------------------------------------------------------------------------- session
  endingTitle: 'This page will close soon',
  ending: (clock: string) => `For your safety this page closes at ${clock}. After that, open your link again and enter a new code.`,
  endedTitle: 'Your visit has ended',
  endedBody: 'For your safety the page was closed. Enter a new code to open it again.',
  endVisit: 'Close my order on this phone',
  // ------------------------------------------------------------------------------------------- the order
  status: 'Status',
  tests: 'Tests',
  yourLab: 'Your lab',
  total: 'Total at this lab',
  agree: 'Yes, use this lab',
  chooseOther: 'Choose another lab below',
  chooseTitle: 'Choose a lab',
  decideLater: 'Decide at the lab instead',
  decideLaterExplain: 'You get a code to show at any lab of the network. The lab will check it with a code sent to your phone.',
  codeIssued: 'Show this code at the lab you go to. It was also sent to your phone by text. Write it down or take a '
    + 'screenshot: this page shows it only once. A new code stops the old one.',
  codeActive: 'A code to show at a lab was given to you earlier. If you lost it, ask for a new one.',
  newCode: 'Give me a new code',
  cancel: 'Cancel this order',
  cancelTitle: 'Cancel this order?',
  cancelBody: 'No lab will do these tests for this order. The person who ordered them is told.',
  cancelConfirm: 'Yes, cancel the order',
  cancelled: 'This order is cancelled.',
  stale: 'This order changed since you opened it, so that could not be done. The page now shows it as it is.',
  staleRead: 'This order changed since you opened it. What you see now is up to date.',
  chosenAt: (lab: string) => `Your test will be done at ${lab}.`,
  chosenNext: 'You will get a text when the lab accepts your order.',
  chooseAnother: 'Choose another lab',
  chooseAnotherTitle: 'Choose another lab?',
  chooseAnotherBody: (lab: string) => `Your order is already with ${lab}. Choosing another lab moves the order there, and `
    + `${lab} is told.`,
  chooseAnotherConfirm: 'Yes, choose another lab',
  resultsReady: 'Results are ready',
  // ------------------------------------------------------------------------------------------- statuses (plain)
  statuses: {
    AWAITING_PATIENT_CHOICE: 'Waiting for you to choose a lab',
    AWAITING_PATIENT_CONFIRMATION: 'Waiting for you to confirm the lab',
    SENT: 'Sent to the lab — waiting for the lab to accept',
    ACCEPTED: 'The lab accepted your order',
    DECLINED: 'The lab could not take your order',
    SAMPLE_COLLECTED: 'Your sample was collected',
    IN_TESTING: 'Your sample is being tested',
    REPORT_READY: 'Some results are ready',
    COMPLETED: 'All results are ready',
    CANCELLED: 'Cancelled',
    EXPIRED: 'This order has expired',
    CLOSED_NOT_PERFORMED: 'Closed — the tests could not be done',
  },
  // ------------------------------------------------------------------------------------------- lab list
  pincode: 'Your pincode',
  pincodeHint: 'Distances are measured from this pincode.',
  pincodeInvalid: 'Enter the 6-digit pincode.',
  useLocation: 'Use my location instead',
  locationUsed: 'Using your approximate area.',
  locationApproximate: 'We use only your approximate area (about 1 km), never your exact position.',
  locationFailed: 'Your location could not be read. Enter your pincode instead.',
  name: "Part of the lab's name (optional)",
  nameHint: 'It only narrows the list. It never changes the order of the list.',
  show: 'Show labs',
  order: 'List order',
  nearest: 'Nearest first',
  cheapest: 'Lowest price first',
  nameWithin: (km: number) => `The name was searched only among labs within ${km} km.`,
  approximate: 'The location of this pincode is approximate, so distances are rough.',
  none: 'No lab near you can do all of these tests right now. Try another pincode.',
  noneDecideLater: 'No lab near you can do all of these tests right now. Try another pincode, or decide at the lab '
    + 'instead (below).',
  factSeparator: ' · ',
  pagesOfLabs: 'Pages of labs',
  labsFound: 'Labs found',
  km: (km: number) => `${km.toFixed(1)} km`,
  accredited: 'Accredited (NABL)',
  hours: 'Opening hours',
  noHours: 'Opening hours not given',
  count: (total: number, from: number, to: number) => `Labs ${from}–${to} of ${total}`,
  previous: 'Previous labs',
  next: 'More labs',
  choose: (lab: string) => `Choose ${lab}`,
  chooseConfirmTitle: (lab: string) => `Send your order to ${lab}?`,
  chooseConfirmBody: 'The lab gets your name, age, sex, phone number and the tests. You can change the lab until it accepts.',
  chooseConfirm: 'Yes, send it',
  days: { MON: 'Mon', TUE: 'Tue', WED: 'Wed', THU: 'Thu', FRI: 'Fri', SAT: 'Sat', SUN: 'Sun' } as Record<string, string>,
  // ------------------------------------------------------------------------------------------- results (A21)
  resultsTitle: 'Your results',
  resultsAsOf: 'Results as of',
  // Plan WEB B9 (UX-7): whose results these are — the API's header (short name, birth year or age band, reference).
  resultsForLabel: 'Whose results these are',
  resultsFor: 'Results for',
  bornIn: (year: number) => `born ${year}`,
  ageBand: (band: string) => `age ${band}`,
  waitingFor: 'Still waiting for',
  notPerformed: 'The lab could not do',
  closedNotPerformed: 'The lab could not do any of the tests, so this order is closed. Ask the person who ordered them what to do next.',
  noResultsYet: 'There are no results to show yet. If you were told a report was withdrawn, it is no longer shown here; a '
    + 'new report from the lab will appear here.',
  reportVersion: (v: number) => `Report version ${v}`,
  /** Web review r2 (Z-2, UX2-2/UX2-12): a report's PDF still prints a value that was later withdrawn or corrected — said
   *  beside the PDF button, by the test's NAME; a missing date is worded without one. */
  pdfAlsoPrints: (test: string, change: 'CORRECTED' | 'WITHDRAWN', date: string | null, version: number | null) => {
    const what = change === 'WITHDRAWN' ? (date ? `was withdrawn on ${date}` : 'was later withdrawn')
      : (date ? `was corrected on ${date}` : 'was later corrected');
    const then = change === 'WITHDRAWN' ? 'ignore that value in the PDF'
      : version !== null ? `see report version ${version}` : 'do not use the value printed in this PDF';
    return `This PDF also prints ${test}, which ${what} — ${then}.`;
  },
  getPdf: 'Get the report PDF',
  openPdf: 'Open the PDF',
  pdfMinutes: (m: number) => (m <= 1 ? 'The PDF link works for less than a minute.' : `The PDF link works for ${m} more minutes.`),
  pdfExpired: 'The PDF link has expired. Ask for it again.',
  pdfBadLink: 'The report link could not be used. Please try again.',
  resultLinkTitle: 'Open your results link',
  resultLinkBody: 'Results open only from the results link we texted you. Open the newest text message about this order.',
  resultsVisitEnds: (m: number) => `On a shared phone: this page closes after ${m} minutes without use.`,
  idleTitle: 'Are you still reading?',
  idleBody: 'To keep your results private on a shared phone, this page closes soon. After that you need a new code.',
  idleCountdown: (s: number) => `This page closes in ${s} seconds`,
  idleStay: 'Stay on this page',
  // ------------------------------------------------------------------------------------------- ABHA (A21)
  abhaTitle: 'Your ABHA health record',
  abhaYes: 'Yes, add these results to my ABHA record',
  abhaNo: 'No, do not add them',
  abhaLater: 'Answer later',
  abhaWhat: 'ABHA is your own health record under India\'s Ayushman Bharat Digital Mission. Records in it stay with you, '
    + 'whichever clinic or lab made them.',
  abhaYesMeans: 'If you say yes, the results of this order are added to your ABHA record. You, and doctors you allow in '
    + 'your ABHA app, can then see them later.',
  abhaNoMeans: 'If you say no, nothing from this order is sent to your ABHA record. Your results stay on this page either way.',
  abhaAlreadyAdded: 'Results already added stay in your ABHA record. A "no" now stops further sending only; it cannot '
    + 'remove what was already added.',
  abhaSave: 'Save my answer',
  abhaYourAnswer: 'Your answer',
  abhaAnswered: (yes: boolean, when: string) => `${yes ? 'You said yes' : 'You said no'} on ${when}. You can change it.`,
  abhaWaiting: 'We are waiting for your answer.',
  abhaChange: 'You can change your answer later on this page; the latest answer counts. A "no" stops further sending; it '
    + 'cannot remove results already added.',
  confirmTitle: 'Confirm your own ABHA',
  confirmExplain: 'This order was sent without an ABHA. If you have one, ABDM sends a code to the mobile number registered with your ABHA.',
  /** D1: the check of the ABHA the ORDER carries, asked for by WAITING_FOR_ABHA_CHECK (nothing typed). */
  confirmOrderTitle: 'Confirm the ABHA on this order',
  confirmOrderExplain: 'ABDM sends a code to the mobile number registered with this ABHA (it may not be this phone). '
    + 'Enter the code here to confirm the ABHA is yours.',
  confirmMethod: 'What will you enter?',
  methodNumber: 'My 14-digit ABHA number',
  methodAddress: 'My ABHA address (like name@abdm)',
  abhaNumber: 'ABHA number',
  abhaAddress: 'ABHA address',
  sendAbhaCode: 'Ask ABDM for the code',
  abhaCodeSent: (to: string) => `ABDM sent a code to ${to}.`,
  abhaCode: 'Code from ABDM',
  confirmAbha: 'Confirm my ABHA',
  confirmAnswerNote: 'Your answer above is sent with the code only if you chose one.',
  abhaVerified: 'Your ABHA is confirmed for this order.',
  abhaWrongCode: 'The code did not work. Check it and try again, or ask for a new code.',
  abhaTooManyCodes: 'Too many ABHA codes were asked for this order. Please try again later.',
  abhaUnavailable: 'The ABHA service is not answering right now. Please try again later.',
  abhaNeedsKyc: 'Only an ABHA whose details ABDM has checked against an ID can be added by naming it here. Use your '
    + '14-digit ABHA number instead, or ask whoever ordered the tests to add your ABHA to the order.',
  abhaNeedsDob: 'This order has no date of birth, so the network cannot check that this ABHA is yours. Ask whoever '
    + 'ordered the tests to add your ABHA to the order, then confirm it here.',
  abhaOff: 'Confirming an ABHA is not available right now.',
  abhaAlsoAdd: 'Also add these results to my ABHA record?',
  abhaAlsoAddHint: 'Choose only if you want to answer now. You can answer later on this page.',
  abhaOnOrder: (mask: string) => `ABHA on this order: ${mask}`,
} as const;
