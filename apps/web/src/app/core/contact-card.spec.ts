import { readContactCard } from './contact-card';

describe('reading a contact card (.vcf)', () => {
  it('takes the name, every phone and every email of an iPhone card', () => {
    const card = [
      'BEGIN:VCARD',
      'VERSION:3.0',
      'PRODID:-//Apple Inc.//iPhone OS 17.0//EN',
      'N:Ali;Sara;;;',
      'FN:Sara Ali',
      'TEL;type=CELL;type=VOICE;type=pref:+20 101 234 5678',
      'TEL;type=HOME;type=VOICE:02 555 1234',
      'item1.EMAIL;type=INTERNET;type=pref:sara@example.com',
      'item1.X-ABLabel:_$!<Other>!$_',
      'END:VCARD',
      '',
    ].join('\r\n');

    expect(readContactCard(card)).toEqual({
      name: 'Sara Ali',
      tels: ['+20 101 234 5678', '02 555 1234'],
      emails: ['sara@example.com'],
    });
  });

  it('decodes the quoted-printable Arabic name of an Android card, across its soft line break', () => {
    const card = [
      'BEGIN:VCARD',
      'VERSION:2.1',
      'N;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=D8=B9=D9=84=D9=8A;=D8=B3=D8=A7=D8=B1=D8=A9;;;',
      'FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=D8=B3=D8=A7=D8=B1=D8=A9=20=D8=B9=D9=84=',
      '=D9=8A',
      'TEL;CELL:010-1234-5678',
      'EMAIL;HOME:sara@example.com',
      'END:VCARD',
    ].join('\n');

    expect(readContactCard(card)).toEqual({
      name: 'سارة علي',
      tels: ['010-1234-5678'],
      emails: ['sara@example.com'],
    });
  });

  it('unfolds long lines and unescapes commas', () => {
    const card = [
      'BEGIN:VCARD',
      'VERSION:3.0',
      'FN:Dr. Sara Ali\\, Cairo University Faculty of Engineering\\, Department of C',
      ' omputer Science',
      'END:VCARD',
    ].join('\r\n');

    expect(readContactCard(card).name).toBe(
      'Dr. Sara Ali, Cairo University Faculty of Engineering, Department of Computer Science',
    );
  });

  it('takes only the first contact of a file that holds several', () => {
    const card = [
      'BEGIN:VCARD',
      'VERSION:3.0',
      'FN:Sara Ali',
      'TEL:0101 234 5678',
      'END:VCARD',
      'BEGIN:VCARD',
      'VERSION:3.0',
      'FN:Omar Hassan',
      'TEL:0122 222 2222',
      'EMAIL:omar@example.com',
      'END:VCARD',
    ].join('\r\n');

    expect(readContactCard(card)).toEqual({ name: 'Sara Ali', tels: ['0101 234 5678'], emails: [] });
  });

  it('builds the name from the name parts when the card has no display name', () => {
    const card = ['BEGIN:VCARD', 'VERSION:3.0', 'N:Ali;Sara;;Dr.;', 'TEL:0101 234 5678', 'END:VCARD'].join('\r\n');

    expect(readContactCard(card).name).toBe('Dr. Sara Ali');
  });

  it('takes the number out of a tel: link, without its extension', () => {
    const card = [
      'BEGIN:VCARD',
      'VERSION:4.0',
      'FN:Sara Ali',
      'TEL;VALUE=uri;TYPE=cell:tel:+20-101-234-5678;ext=102',
      'END:VCARD',
    ].join('\r\n');

    expect(readContactCard(card).tels).toEqual(['+20-101-234-5678']);
  });

  it('reads nothing outside a BEGIN:VCARD … END:VCARD block', () => {
    expect(readContactCard('FN:Unrelated text\nEMAIL:record@example.org\n')).toEqual({ tels: [], emails: [] });
  });
});
