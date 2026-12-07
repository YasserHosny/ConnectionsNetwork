import { ComponentFixture, TestBed } from '@angular/core/testing';
import { MatDialog, MatDialogRef } from '@angular/material/dialog';
import { provideTranslateService } from '@ngx-translate/core';
import type { CardOut, CardSide } from '@connections/domain-types';
import { type Observable, of, throwError } from 'rxjs';

import { LocaleService } from '../../../core/locale.service';
import { loadCatalogues, waitFor } from '../../../testing/test-helpers';
import { CardViewerDialog, type CardViewerDialogData } from './card-viewer.dialog';
import { CardsService } from './cards.service';

const NEWEST: CardOut = { id: 'card-new', scanned_at: '2026-12-01T10:00:00Z', has_back: true };
const OLDER: CardOut = { id: 'card-old', scanned_at: '2025-03-15T10:00:00Z', has_back: false };
const dataUrl = (cardId: string, side: CardSide) => `data:image/jpeg;base64,${btoa(`${cardId}-${side}`)}`;

describe('CardViewerDialog', () => {
  let ref: MatDialogRef<CardViewerDialog>;
  let image: jasmine.Spy<(person: string, card: string, side: CardSide) => Observable<string | null>>;

  const dialog = () => Array.from(document.querySelectorAll('mat-dialog-container')).at(-1) as HTMLElement | undefined;
  const tick = { detectChanges: () => TestBed.tick() } as Pick<ComponentFixture<unknown>, 'detectChanges'>;
  const sources = (root: Element | null | undefined) =>
    Array.from(root?.querySelectorAll('img') ?? []).map((img) => img.getAttribute('src'));

  async function show(cards: CardOut[]): Promise<HTMLElement> {
    const data: CardViewerDialogData = { personId: 'p-7', cards };
    ref = TestBed.inject(MatDialog).open(CardViewerDialog, { data });
    return waitFor(tick, () => dialog()?.querySelector<HTMLElement>('.card-viewer'));
  }

  beforeEach(() => {
    image = jasmine
      .createSpy<(person: string, card: string, side: CardSide) => Observable<string | null>>('image')
      .and.callFake((_person, card, side) => of(dataUrl(card, side)));
    TestBed.configureTestingModule({
      providers: [provideTranslateService(), { provide: CardsService, useValue: { image } }],
    });
    loadCatalogues();
    TestBed.inject(LocaleService).setLocale('en');
  });

  afterEach(() => {
    ref?.close();
    localStorage.clear(); // setLocale saves the language
  });

  it('shows the newest card front and back, with its scanned date', async () => {
    const viewer = await show([NEWEST]);
    await waitFor(tick, () => viewer.querySelectorAll('img').length === 2);

    const [front, back] = Array.from(viewer.querySelectorAll('img'));
    expect(front.getAttribute('src')).toBe(dataUrl('card-new', 'front'));
    expect(front.getAttribute('alt')).toBe('Front of the card');
    expect(back.getAttribute('src')).toBe(dataUrl('card-new', 'back'));
    expect(back.getAttribute('alt')).toBe('Back of the card');
    expect(viewer.textContent).toContain('Scanned Dec 1, 2026');
    expect(dialog()?.querySelector('h2')?.textContent).toContain('Card');
    expect(viewer.textContent).not.toContain('Older cards');
  });

  it('shows no back when the card has none, and never asks for it', async () => {
    const viewer = await show([OLDER]);
    await waitFor(tick, () => viewer.querySelectorAll('img').length === 1);
    TestBed.tick();

    expect(sources(viewer)).toEqual([dataUrl('card-old', 'front')]);
    expect(image).not.toHaveBeenCalledWith('p-7', 'card-old', 'back');
    expect(viewer.textContent).not.toContain('Back of the card');
  });

  it('says "Image unavailable" for a picture that is gone, or that could not be loaded', async () => {
    image.and.callFake((_person, _card, side) =>
      side === 'front' ? of(null) : throwError(() => new Error('down')),
    );
    const viewer = await show([NEWEST]);
    await waitFor(tick, () => viewer.querySelectorAll('.unavailable').length === 2);

    expect(viewer.querySelector('img')).toBeNull();
    expect(viewer.querySelector('.unavailable')?.textContent).toContain('Image unavailable');
  });

  it('lists the older cards with their dates, loading their pictures only when one is opened', async () => {
    const viewer = await show([NEWEST, OLDER]);
    await waitFor(tick, () => viewer.querySelectorAll('img').length === 2);

    expect(viewer.textContent).toContain('Older cards');
    const older = viewer.querySelectorAll('.older li');
    expect(older.length).toBe(1);
    expect(older[0].querySelector('summary')?.textContent).toContain('Scanned Mar 15, 2025');
    expect(image).not.toHaveBeenCalledWith('p-7', 'card-old', 'front');

    const details = older[0].querySelector('details') as HTMLDetailsElement;
    details.open = true;
    await waitFor(tick, () => details.querySelector('img'));

    expect(sources(details)).toEqual([dataUrl('card-old', 'front')]);
    expect(image).toHaveBeenCalledWith('p-7', 'card-old', 'front');
    expect(image).not.toHaveBeenCalledWith('p-7', 'card-old', 'back');
  });

  it('closes with its close button', async () => {
    await show([NEWEST]);
    const closed = new Promise((resolve) => ref.afterClosed().subscribe(resolve));

    (dialog()?.querySelector('button.dialog-close') as HTMLButtonElement).click();

    await expectAsync(closed).toBeResolved();
  });
});
