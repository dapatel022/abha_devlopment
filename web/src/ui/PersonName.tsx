/** A person's name exactly as stored, in any script: a text node (never HTML), its direction worked out per name. */
export function PersonName({ name }: { name: string }) {
  return <span className="person-name" dir="auto">{name}</span>;
}
