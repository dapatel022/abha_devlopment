/**
 * Every user-facing string of the web app (design §2: translatable; English only in release 1).
 * Wording the API sends (`notice`, `message`, …) is NOT copied here: it is rendered as sent.
 */
export const TEXT = {
  appName: 'Health Order Network',
  unsupportedBrowser: 'This service needs JavaScript. Please use an up-to-date Chrome, Safari, Firefox or Edge.',
  signIn: {
    title: 'Sign in',
  },
  patient: {
    title: 'Your test order',
  },
  labels: {
    orderReference: 'Order reference',
    labCode: 'Code to show at the lab',
    patient: 'Patient',
  },
  results: {
    noFlag: 'No flag from the lab',
    noUnit: '(no unit given)',
    noRange: 'No range given',
    range: 'Range',
    rangeBoth: (low: string, high: string) => `${low} to ${high}`,
    rangeLowOnly: (low: string) => `${low} or more`,
    rangeHighOnly: (high: string) => `${high} or less`,
    labComment: 'Lab comment',
    interpretation: 'Interpretation',
    flag: 'Flag',
    result: 'Result',
  },
  errors: {
    network: 'We could not reach the service. Check your connection and try again.',
    timeout: 'The service took too long to answer. Check your connection and try again.',
    server: 'Something went wrong on our side. Please try again.',
    badResponse: 'The service sent an answer we could not read. Please try again.',
    signedOut: 'You are signed out. Please sign in again.',
    patientSignedOut: 'This visit has ended. Open the link in your text message again.',
  },
} as const;
