import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { Router } from '@angular/router';

import { ApiError } from '../../../core/api.client';
import { AuthService } from '../../../core/auth.service';
import { fakeAuthService, fakeSession } from '../../../testing/test-helpers';
import { emptyPersonFormValue } from '../person-form.model';
import { AssistantService } from './assistant.service';
import {
  toAssistantForm,
  type CardDraftRequest,
  type CardDraftResponse,
  type PersonDraftRequest,
  type PersonDraftResponse,
} from './assistant.model';

const budget = { used_usd: 0.1, cap_usd: 5, warning: false };

describe('AssistantService', () => {
  let service: AssistantService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: AuthService, useValue: fakeAuthService(fakeSession('aal2')) },
      ],
    });
    service = TestBed.inject(AssistantService);
    http = TestBed.inject(HttpTestingController);
    spyOn(TestBed.inject(Router), 'navigateByUrl').and.resolveTo(true);
  });

  afterEach(() => http.verify());

  it('reads the status from /assistant/status', () => {
    let result: unknown;
    service.status().subscribe((r) => (result = r));

    const req = http.expectOne('/api/v1/assistant/status');
    expect(req.request.method).toBe('GET');
    req.flush({ available: true, reason: null, speech: { mode: 'server', language: 'ar', max_seconds: 59 }, budget });

    expect(result).toEqual(jasmine.objectContaining({ available: true }));
  });

  it('posts the draft request to /assistant/person-draft', () => {
    const request: PersonDraftRequest = {
      utterance: 'Ahmed, a banker',
      form: toAssistantForm(emptyPersonFormValue()),
      history: [{ utterance: 'hi', reply: 'hello' }],
      declined: ['phone'],
    };
    const response: PersonDraftResponse = {
      changes: { nameLatin: 'Ahmed', profession: 'Banker' },
      reply: 'Got it.',
      declined: [],
      new_skills: [],
      budget,
    };
    let result: unknown;
    service.draft(request).subscribe((r) => (result = r));

    const req = http.expectOne('/api/v1/assistant/person-draft');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual(request);
    req.flush(response);

    expect(result).toEqual(response);
  });

  it('sends the audio as multipart to /assistant/transcribe', () => {
    const audio = new Blob(['abc'], { type: 'audio/webm' });
    let result: unknown;
    service.transcribe(audio).subscribe((r) => (result = r));

    const req = http.expectOne('/api/v1/assistant/transcribe');
    expect(req.request.method).toBe('POST');
    const body = req.request.body as FormData;
    expect(body instanceof FormData).toBeTrue();
    const file = body.get('file') as File;
    expect(file.size).toBe(3);
    expect(file.type).toBe('audio/webm');
    req.flush({ text: 'hello', budget });

    expect(result).toEqual({ text: 'hello', budget });
  });

  describe('scanCard', () => {
    const request: CardDraftRequest = {
      form: toAssistantForm(emptyPersonFormValue()),
      history: [],
      declined: [],
      mode: 'add',
    };
    const response: CardDraftResponse = {
      changes: { nameLatin: 'Ahmed' },
      reply: 'Read it.',
      declined: [],
      new_skills: [],
      budget,
      card_upload_id: 'u1',
    };

    it('posts front, thumb and the payload as multipart to /assistant/card-draft', () => {
      const front = new Blob(['front'], { type: 'image/jpeg' });
      const thumb = new Blob(['t'], { type: 'image/jpeg' });
      let result: unknown;
      service.scanCard(request, front, null, thumb).subscribe((r) => (result = r));

      const req = http.expectOne('/api/v1/assistant/card-draft');
      expect(req.request.method).toBe('POST');
      const body = req.request.body as FormData;
      expect(body instanceof FormData).toBeTrue();
      expect((body.get('front') as File).size).toBe(5);
      expect((body.get('front') as File).type).toBe('image/jpeg');
      expect((body.get('thumb') as File).size).toBe(1);
      expect(body.has('back')).toBeFalse();
      expect(JSON.parse(body.get('payload') as string)).toEqual(request);
      req.flush(response);

      expect(result).toEqual(response);
    });

    it('adds the back when there is one', () => {
      const jpeg = (s: string) => new Blob([s], { type: 'image/jpeg' });
      service.scanCard(request, jpeg('f'), jpeg('back'), jpeg('t')).subscribe();

      const req = http.expectOne('/api/v1/assistant/card-draft');
      expect(((req.request.body as FormData).get('back') as File).size).toBe(4);
      req.flush(response);
    });
  });

  it('turns an error envelope into an ApiError with its code', () => {
    let error: unknown;
    service.draft({ utterance: 'x', form: toAssistantForm(emptyPersonFormValue()), history: [], declined: [] }).subscribe({
      error: (e: unknown) => (error = e),
    });

    http
      .expectOne('/api/v1/assistant/person-draft')
      .flush({ code: 'assistant_budget_exhausted', message: 'Budget used up.' }, { status: 429, statusText: 'Too Many' });

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe('assistant_budget_exhausted');
  });
});
