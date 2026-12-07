/** What one contact card holds that the person form can use. */
export interface ContactCard {
  name?: string;
  tels: string[];
  emails: string[];
}

interface Property {
  name: string;
  quotedPrintable: boolean;
  value: string;
}

/** One `NAME;PARAMS:VALUE` line, with any `item1.` group prefix dropped and the name upper-cased. */
function property(line: string): Property | null {
  const colon = line.indexOf(':');
  if (colon < 0) return null;
  const [name, ...params] = line.slice(0, colon).split(';');
  return {
    name: name.replace(/^.*\./, '').toUpperCase(),
    quotedPrintable: params.some((p) => /^(ENCODING=)?QUOTED-PRINTABLE$/i.test(p)),
    value: line.slice(colon + 1),
  };
}

/** `=D8=B3` byte escapes (vCard 2.1, as Android writes non-Latin text) back to UTF-8 text. */
function decodeQuotedPrintable(value: string): string {
  const bytes: number[] = [];
  for (let i = 0; i < value.length; i++) {
    const hex = value[i] === '=' ? value.slice(i + 1, i + 3) : '';
    if (/^[0-9A-F]{2}$/i.test(hex)) {
      bytes.push(parseInt(hex, 16));
      i += 2;
    } else {
      bytes.push(...new TextEncoder().encode(value[i]));
    }
  }
  return new TextDecoder().decode(new Uint8Array(bytes));
}

/** `\,` `\;` `\\` and `\n` escapes (vCard 3.0 and later) back to what they stand for. */
const unescape = (value: string): string => value.replace(/\\([nN]|.)/g, (_, c: string) => (c === 'n' || c === 'N' ? ' ' : c));

/** `N:family;given;middle;prefix;suffix` as one name, read in order: "Dr. Sara Ali". */
function joinNameParts(value: string): string {
  const [family = '', given = '', middle = '', prefix = '', suffix = ''] = value.split(/(?<!\\);/);
  return [prefix, given, middle, family, suffix]
    .map((part) => unescape(part).trim())
    .filter(Boolean)
    .join(' ');
}

/** The number of a `tel:+20-101-234-5678;ext=102` link (vCard 4.0); its extension would dial as digits. */
const telNumber = (value: string): string => (/^tel:/i.test(value) ? value.slice(4).split(';')[0] : value);

/** Reads the first contact of a vCard file (as Contacts on iPhone and Android share it). */
export function readContactCard(text: string): ContactCard {
  const card: ContactCard = { tels: [], emails: [] };
  let nameParts: string | undefined;
  let inCard = false;
  // A line starting with a space or tab goes on from the line before it (folding).
  const lines = text.replace(/\r?\n[ \t]/g, '').split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const prop = property(lines[i]);
    if (!prop) continue;
    if (prop.name === 'BEGIN' && prop.value.trim().toUpperCase() === 'VCARD') inCard = true;
    if (!inCard) continue;
    if (prop.name === 'END') break;
    let raw = prop.value;
    // A quoted-printable value ending in `=` goes on in the next line (a soft line break).
    while (prop.quotedPrintable && raw.endsWith('=') && i + 1 < lines.length) raw = raw.slice(0, -1) + lines[++i];
    const decoded = prop.quotedPrintable ? decodeQuotedPrintable(raw) : raw;
    if (prop.name === 'N') {
      nameParts ??= decoded;
      continue;
    }
    const value = unescape(decoded).trim();
    if (!value) continue;
    if (prop.name === 'FN') card.name ??= value;
    else if (prop.name === 'TEL') card.tels.push(telNumber(value));
    else if (prop.name === 'EMAIL') card.emails.push(value);
  }
  const joined = !card.name && nameParts ? joinNameParts(nameParts) : '';
  if (joined) card.name = joined;
  return card;
}
