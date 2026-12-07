import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { ActivatedRoute, Router, convertToParamMap, provideRouter } from '@angular/router';
import { provideTranslateService } from '@ngx-translate/core';
import type { PersonInput, PersonOut } from '@connections/domain-types';
import { type Observable, of, throwError } from 'rxjs';

import { AuthService } from '../../core/auth.service';
import { DraftStore } from '../../core/draft.store';
import { LocaleService } from '../../core/locale.service';
import { fakeAuthService, fakeSession, loadCatalogues } from '../../testing/test-helpers';
import type { AssistantStatus, CardDraftResponse } from './assistant/assistant.model';
import { AssistantService } from './assistant/assistant.service';
import { EditPersonPage } from './edit-person.page';

const BUDGET = { used_usd: 0.5, cap_usd: 5, warning: false };
const AVAILABLE: AssistantStatus = {
  available: true,
  reason: null,
  speech: { mode: 'browser', language: 'ar-EG', max_seconds: 59 },
  budget: BUDGET,
  cards: true,
};

const PERSON = {
  id: 'p-7',
  name_ar: null,
  name_latin: 'Omar Said',
  headline: 'Engineer',
  organization: null,
  profession: null,
  seniority: 'manager',
  available_for: ['freelance'],
  city: 'Cairo',
  country: null,
  admin_notes: 'met at a wedding',
  skills: [{ tag_id: 't1', label: 'Python', category: 'technical', level: 'good' }],
  industries: [{ tag_id: 't2', label: 'Banking' }],
  social_links: [{ id: 's1', kind: 'github', url: 'https://github.com/omar' }],
  contacts: [{ id: 'c1', kind: 'phone', value: '01012345678', added_by_person_id: null }],
} as unknown as PersonOut;

describe('EditPersonPage', () => {
  let fixture: ComponentFixture<EditPersonPage>;
  let http: HttpTestingController;
  let navigate: jasmine.Spy;
  let routeId = 'p-7';
  let routeQuery: Record<string, string> = {};
  let assistant: { status: jasmine.Spy; draft: jasmine.Spy; transcribe: jasmine.Spy; scanCard: jasmine.Spy };

  const el = () => fixture.nativeElement as HTMLElement;

  async function settle(): Promise<void> {
    await fixture.whenStable();
    fixture.detectChanges();
  }

  async function open(id = 'p-7', query: Record<string, string> = {}): Promise<void> {
    routeId = id;
    routeQuery = query;
    fixture = TestBed.createComponent(EditPersonPage);
    fixture.detectChanges();
  }

  beforeEach(() => {
    localStorage.clear();
    assistant = {
      status: jasmine.createSpy('status').and.callFake((): Observable<AssistantStatus> => of(AVAILABLE)),
      draft: jasmine.createSpy('draft'),
      transcribe: jasmine.createSpy('transcribe'),
      scanCard: jasmine.createSpy('scanCard'),
    };
    TestBed.configureTestingModule({
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        provideTranslateService(),
        {
          provide: ActivatedRoute,
          useFactory: () => ({
            snapshot: { paramMap: convertToParamMap({ id: routeId }), queryParamMap: convertToParamMap(routeQuery) },
          }),
        },
        { provide: AuthService, useValue: fakeAuthService(fakeSession('aal2')) },
        { provide: AssistantService, useValue: assistant },
      ],
    });
    loadCatalogues();
    TestBed.inject(LocaleService).setLocale('en');
    http = TestBed.inject(HttpTestingController);
    navigate = spyOn(TestBed.inject(Router), 'navigateByUrl').and.resolveTo(true);
  });

  afterEach(() => {
    http.verify();
    localStorage.clear();
  });

  it('loads the person into the form and saves every field back with PUT', async () => {
    await open();
    http.expectOne('/api/v1/people/p-7').flush(PERSON);
    await settle();

    const nameLatin = el().querySelector('[formcontrolname="nameLatin"]') as HTMLInputElement;
    expect(nameLatin.value).toBe('Omar Said');
    expect(el().textContent).toContain('Python');

    el().querySelector('form')?.dispatchEvent(new Event('submit'));
    const req = http.expectOne('/api/v1/people/p-7');
    expect(req.request.method).toBe('PUT');
    expect(req.request.body as PersonInput).toEqual({
      name_ar: null,
      name_latin: 'Omar Said',
      headline: 'Engineer',
      organization: null,
      profession: null,
      seniority: 'manager',
      available_for: ['freelance'],
      city: 'Cairo',
      country: null,
      admin_notes: 'met at a wedding',
      skills: [{ label: 'Python', category: 'technical', level: 'good' }],
      industries: ['Banking'],
      social_links: [{ kind: 'github', url: 'https://github.com/omar' }],
      contacts: [{ kind: 'phone', value: '01012345678' }],
    });
    req.flush(PERSON);
    await settle();

    expect(navigate).toHaveBeenCalledWith('/people/p-7');
  });

  it('offers no assistant without scan=1', async () => {
    await open();
    http.expectOne('/api/v1/people/p-7').flush(PERSON);
    await settle();

    expect(el().querySelector('app-assistant-panel')).toBeNull();
    expect(assistant.status).not.toHaveBeenCalled();
  });

  describe('with scan=1', () => {
    const cardDraft = (uploadId: string): CardDraftResponse => ({
      changes: { organization: 'Vodafone' },
      reply: 'Updated from the card.',
      declined: [],
      new_skills: [],
      budget: BUDGET,
      card_upload_id: uploadId,
    });

    async function scan(): Promise<void> {
      const canvas = new OffscreenCanvas(40, 25);
      canvas.getContext('2d')!.fillRect(0, 0, 40, 25);
      const file = new File([await canvas.convertToBlob({ type: 'image/png' })], 'card.png', { type: 'image/png' });
      const files = new DataTransfer();
      files.items.add(file);
      const input = el().querySelector('app-assistant-panel input.scan-front') as HTMLInputElement;
      input.files = files.files;
      input.dispatchEvent(new Event('change'));
      for (let i = 0; i < 200 && !el().querySelector('.scan-preview img'); i++) {
        await new Promise((resolve) => setTimeout(resolve, 10));
        fixture.detectChanges();
      }
      (el().querySelector('app-assistant-panel button.read-card') as HTMLButtonElement).click();
      fixture.detectChanges();
    }

    async function openScan(): Promise<void> {
      await open('p-7', { scan: '1' });
      http.expectOne('/api/v1/people/p-7').flush(PERSON);
      await settle();
    }

    it('shows a scan-only panel: no text box, no mic', async () => {
      await openScan();

      expect(el().querySelector('app-assistant-panel .assistant')).not.toBeNull();
      expect(el().querySelector('app-assistant-panel input.scan-front')).not.toBeNull();
      expect(el().querySelector('app-assistant-panel textarea')).toBeNull();
      expect(el().querySelector('app-assistant-panel ag-voice-capture')).toBeNull();
      expect(el().querySelector('app-assistant-panel .speech-language')).toBeNull();
    });

    it('shows no panel at all when card storage is not set up', async () => {
      assistant.status.and.returnValue(of({ ...AVAILABLE, cards: false }));
      await openScan();

      expect(el().querySelector('app-assistant-panel .assistant')).toBeNull();
      expect(el().querySelector('.scan-unavailable')?.textContent).toContain("Card scanning isn't available right now.");
    });

    it('a card read before a reload is still attached when the restored draft is saved', async () => {
      assistant.scanCard.and.returnValue(of(cardDraft('up-1')));
      await openScan();
      await scan();

      fixture.destroy();
      await openScan();
      el().querySelector('form')?.dispatchEvent(new Event('submit'));
      http.expectOne('/api/v1/people/p-7').flush(PERSON);
      await settle();

      expect(http.expectOne('/api/v1/people/p-7/cards').request.body).toEqual({ upload_id: 'up-1' });
    });

    it('reads the card in update mode into the form', async () => {
      assistant.scanCard.and.returnValue(of(cardDraft('up-1')));
      await openScan();

      await scan();

      expect(assistant.scanCard.calls.mostRecent().args[0].mode).toBe('update');
      expect((el().querySelector('[formcontrolname="organization"]') as HTMLInputElement).value).toBe('Vodafone');
    });

    it('a successful PUT then attaches each card read, one after the other, then goes to the person', async () => {
      assistant.scanCard.and.returnValues(of(cardDraft('up-1')), of(cardDraft('up-2')));
      await openScan();
      await scan();
      await scan();

      el().querySelector('form')?.dispatchEvent(new Event('submit'));
      const put = http.expectOne('/api/v1/people/p-7');
      expect(put.request.method).toBe('PUT');
      expect((put.request.body as PersonInput).organization).toBe('Vodafone');
      put.flush(PERSON);
      await settle();

      const first = http.expectOne('/api/v1/people/p-7/cards');
      expect(first.request.method).toBe('POST');
      expect(first.request.body).toEqual({ upload_id: 'up-1' });
      expect(navigate).not.toHaveBeenCalled();
      const attaching = el().querySelector('.attaching') as HTMLElement;
      expect(attaching.getAttribute('aria-live')).toBe('polite');
      expect(attaching.textContent).toContain('Attaching the card…');
      first.flush({ id: 'c-1', scanned_at: '2026-12-07T10:00:00Z', has_back: false });
      await settle();
      const second = http.expectOne('/api/v1/people/p-7/cards');
      expect(second.request.body).toEqual({ upload_id: 'up-2' });
      second.flush({ id: 'c-2', scanned_at: '2026-12-07T10:00:00Z', has_back: false });
      await settle();

      expect(navigate).toHaveBeenCalledOnceWith('/people/p-7');
    });

    it('a card that cannot be attached still goes to the person, which says so', async () => {
      assistant.scanCard.and.returnValue(of(cardDraft('up-1')));
      await openScan();
      await scan();

      el().querySelector('form')?.dispatchEvent(new Event('submit'));
      http.expectOne('/api/v1/people/p-7').flush(PERSON);
      await settle();
      http.expectOne('/api/v1/people/p-7/cards').error(new ProgressEvent('error'));
      await settle();

      expect(navigate).toHaveBeenCalledOnceWith('/people/p-7', { state: { cardAttachFailedAfterEdit: true } });
    });

    it('says card scanning is not available when the assistant is not', async () => {
      assistant.status.and.returnValue(of({ available: false, reason: 'not_configured' }));
      await openScan();

      expect(el().querySelector('app-assistant-panel .assistant')).toBeNull();
      expect(el().querySelector('.scan-unavailable')?.textContent).toContain("Card scanning isn't available right now.");
      expect(el().querySelector('form')).not.toBeNull();
    });

    it('says so too when the status cannot be loaded', async () => {
      assistant.status.and.returnValue(throwError(() => new Error('down')));
      await openScan();

      expect(el().querySelector('.scan-unavailable')).not.toBeNull();
    });

    it('says nothing about scanning when it is available', async () => {
      await openScan();

      expect(el().querySelector('.scan-unavailable')).toBeNull();
    });

    it('saving without a scan attaches nothing', async () => {
      await openScan();

      el().querySelector('form')?.dispatchEvent(new Event('submit'));
      http.expectOne('/api/v1/people/p-7').flush(PERSON);
      await settle();

      http.expectNone('/api/v1/people/p-7/cards');
      expect(navigate).toHaveBeenCalledOnceWith('/people/p-7');
    });
  });

  it('uses its own draft key per person', async () => {
    TestBed.inject(DraftStore).save('edit-person:p-7', { nameLatin: 'Omar Draft' });
    await open();
    http.expectOne('/api/v1/people/p-7').flush(PERSON);
    await settle();

    const nameLatin = el().querySelector('[formcontrolname="nameLatin"]') as HTMLInputElement;
    expect(nameLatin.value).toBe('Omar Draft');
  });

  it('says so when the person does not exist', async () => {
    await open('nope');
    http
      .expectOne('/api/v1/people/nope')
      .flush(
        { code: 'not_found', message: 'Resource was not found.', details: null, trace_id: 't' },
        { status: 404, statusText: 'Not Found' },
      );
    await settle();

    expect(el().querySelector('form')).toBeNull();
    expect(el().querySelector('[role=alert]')?.textContent).toContain('was not found');
  });

  it('offers a retry when the person cannot be loaded', async () => {
    await open();
    http.expectOne('/api/v1/people/p-7').error(new ProgressEvent('error'));
    await settle();

    (el().querySelector('button.retry') as HTMLButtonElement).click();
    http.expectOne('/api/v1/people/p-7').flush(PERSON);
    await settle();

    expect(el().querySelector('form')).not.toBeNull();
  });
});
