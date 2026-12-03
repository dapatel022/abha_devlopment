/**
 * A lab's location from its pincode (plan WEB C3, WD-8) — words shared by the lab's joining form (public chunk) and the
 * lab's profile (lab chunk), in their own file so neither chunk carries the other's strings.
 */
export const LOCATION = {
  title: 'Location in the lab list',
  explain: 'Distances in the lab list are measured from the centre of the lab\'s pincode (India Post). It is never typed '
    + 'by hand and there is no map pin. Use the pincode of the lab\'s own street.',
  pincodeLabel: 'Pincode for the lab\'s location',
  pincodeHint: '6 digits, the pincode of the lab\'s street — usually the pincode of the address above.',
  find: 'Find this pincode\'s location',
  finding: 'Looking up the pincode…',
  found: (pincode: string, lat: string, lon: string) =>
    `The lab will be shown at the centre of pincode ${pincode} (latitude ${lat}, longitude ${lon}).`,
  pincodeShape: 'Enter a 6-digit pincode that does not start with 0.',
  needed: 'Find the location of the lab\'s pincode before sending.',
  stale: 'The pincode changed: find its location again.',
  current: (lat: string, lon: string) => `Location on record: latitude ${lat}, longitude ${lon}.`,
  none: 'No location is on record.',
  use: 'Use this location',
  saved: 'The location was saved.',
  askTitle: 'Change the lab\'s location?',
  askBody: 'The location is one of the lab\'s identity details. After the change the network checks the lab again, and '
    + 'new orders pause until it has. Orders already started go on.',
  askConfirm: 'Yes, change the location',
};
