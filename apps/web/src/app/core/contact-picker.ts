import type { ContactCard } from './contact-card';

/** What the Contact Picker API returns for one contact: every property is a list of strings. */
interface PickedEntry {
  name?: string[];
  tel?: string[];
  email?: string[];
}

interface ContactsManager {
  select(properties: string[], options?: { multiple?: boolean }): Promise<PickedEntry[]>;
}

function contactsManager(): ContactsManager | null {
  const manager = (navigator as Navigator & { contacts?: Partial<ContactsManager> }).contacts;
  return typeof manager?.select === 'function' ? (manager as ContactsManager) : null;
}

/** The Contact Picker API exists on Android Chrome (secure context); elsewhere hide the button. */
export function isContactPickerSupported(): boolean {
  return contactsManager() !== null;
}

const filled = (values: string[] | undefined): string[] => (values ?? []).map((v) => v.trim()).filter(Boolean);

/**
 * Asks the person to pick one contact and returns its name, phones and emails. It resolves null
 * when the API is missing, nothing was picked, or the picker was dismissed or failed.
 */
export async function pickContact(): Promise<ContactCard | null> {
  const manager = contactsManager();
  if (!manager) return null;
  try {
    const [entry] = await manager.select(['name', 'tel', 'email'], { multiple: false });
    if (!entry) return null;
    const picked: ContactCard = { tels: filled(entry.tel), emails: filled(entry.email) };
    const [name] = filled(entry.name);
    if (name) picked.name = name;
    return name || picked.tels.length || picked.emails.length ? picked : null;
  } catch {
    return null;
  }
}
