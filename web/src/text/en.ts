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
} as const;
