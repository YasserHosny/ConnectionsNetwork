import { emptyPersonFormValue } from '../person-form.model';
import { toAssistantForm } from './assistant.model';

describe('toAssistantForm', () => {
  it('drops blank contact rows and maps connectTo to connectedToAdmin', () => {
    const form = toAssistantForm({
      ...emptyPersonFormValue(),
      contacts: [{ kind: 'whatsapp', value: ' ' }],
      connectTo: { id: 'x', name: 'Y' },
    });

    expect(form).toEqual(jasmine.objectContaining({ contacts: [], connectedToAdmin: false }));
    expect('connectTo' in form).toBeFalse();
  });

  it('says connectedToAdmin when connectTo is null', () => {
    expect(toAssistantForm(emptyPersonFormValue()).connectedToAdmin).toBeTrue();
  });

  it('keeps filled rows as typed and drops blank social links', () => {
    const form = toAssistantForm({
      ...emptyPersonFormValue(),
      contacts: [
        { kind: 'phone', value: ' 0100 ' },
        { kind: 'email', value: '' },
      ],
      socialLinks: [
        { kind: 'x', url: '   ' },
        { kind: 'github', url: ' https://github.com/a ' },
      ],
    });

    expect(form.contacts).toEqual([{ kind: 'phone', value: ' 0100 ' }]);
    expect(form.socialLinks).toEqual([{ kind: 'github', url: ' https://github.com/a ' }]);
  });

  it('passes every other field through unchanged', () => {
    const value = {
      ...emptyPersonFormValue(),
      nameAr: ' أحمد ',
      nameLatin: ' Ahmed ',
      strength: 'strong' as const,
      connectionNote: ' note ',
      headline: 'h',
      profession: 'p',
      seniority: 'manager' as const,
      availableFor: ['freelance' as const],
      adminNotes: ' n ',
      skills: [{ label: 'Python', category: 'technical' as const, level: 'good' as const }],
      industries: ['Banking'],
    };

    const { connectedToAdmin, ...rest } = toAssistantForm(value);
    const { connectTo, ...expected } = value;

    expect(connectedToAdmin).toBeTrue();
    expect(connectTo).toBeNull();
    expect(rest).toEqual(expected);
  });
});
