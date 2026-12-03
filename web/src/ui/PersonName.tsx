/** Text in Devanagari gets `lang="und-Deva"` (the script is known, the language — Hindi, Marathi… — is not), so screen
 *  readers pick a voice that can read it (web review r1, UX-30). */
export function scriptLang(text: string): string | undefined {
  return /[\u0900-\u097F]/.test(text) ? 'und-Deva' : undefined;
}

/** A person's name exactly as stored, in any script: a text node (never HTML), its direction worked out per name. */
export function PersonName({ name }: { name: string }) {
  return <span className="person-name" dir="auto" lang={scriptLang(name)}>{name}</span>;
}
