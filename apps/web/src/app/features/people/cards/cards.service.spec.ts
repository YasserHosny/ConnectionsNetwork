import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { ApiError } from '../../../core/api.client';
import { AuthService } from '../../../core/auth.service';
import { fakeAuthService, fakeSession } from '../../../testing/test-helpers';
import { CardsService } from './cards.service';

describe('CardsService', () => {
  let service: CardsService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: AuthService, useValue: fakeAuthService(fakeSession('aal2')) },
      ],
    });
    service = TestBed.inject(CardsService);
    http = TestBed.inject(HttpTestingController);
    spyOn(TestBed.inject(Router), 'navigateByUrl').and.resolveTo(true);
  });

  afterEach(() => http.verify());

  it('attaches an upload to a person', () => {
    let result: unknown;
    service.attach('p1', 'u1').subscribe((r) => (result = r));

    const req = http.expectOne('/api/v1/people/p1/cards');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({ upload_id: 'u1' });
    const card = { id: 'c1', scanned_at: '2026-12-07T10:00:00Z', has_back: false };
    req.flush(card, { status: 201, statusText: 'Created' });

    expect(result).toEqual(card);
  });

  it('lists a person\'s cards', () => {
    let result: unknown;
    service.list('p1').subscribe((r) => (result = r));

    const req = http.expectOne('/api/v1/people/p1/cards');
    expect(req.request.method).toBe('GET');
    req.flush([]);

    expect(result).toEqual([]);
  });

  it('turns an image into a data: URL, fetched with the bearer token', async () => {
    const promise = firstValueFrom(service.image('p1', 'c1', 'front'));

    const req = http.expectOne('/api/v1/people/p1/cards/c1/front');
    expect(req.request.method).toBe('GET');
    expect(req.request.responseType).toBe('blob');
    expect(req.request.headers.has('Authorization')).toBeTrue();
    req.flush(new Blob(['abc'], { type: 'image/jpeg' }));

    expect(await promise).toBe('data:image/jpeg;base64,YWJj');
  });

  for (const code of ['card_image_missing', 'not_found']) {
    it(`gives null for a 404 ${code}`, async () => {
      const promise = firstValueFrom(service.image('p1', 'c1', 'back'));

      http.expectOne('/api/v1/people/p1/cards/c1/back').flush(
        new Blob([JSON.stringify({ code, message: 'gone' })], { type: 'application/json' }),
        { status: 404, statusText: 'Not Found' },
      );

      expect(await promise).toBeNull();
    });
  }

  it('passes on any other failure', async () => {
    const promise = firstValueFrom(service.image('p1', 'c1', 'thumb'));

    http.expectOne('/api/v1/people/p1/cards/c1/thumb').flush(
      new Blob([JSON.stringify({ code: 'forbidden', message: 'No.' })], { type: 'application/json' }),
      { status: 403, statusText: 'Forbidden' },
    );

    const error = await promise.then(
      () => null,
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(403);
    expect((error as ApiError).code).toBe('forbidden');
  });

  it('passes on a 404 with any other code', async () => {
    const promise = firstValueFrom(service.image('p1', 'c1', 'front'));

    http.expectOne('/api/v1/people/p1/cards/c1/front').flush(
      new Blob([JSON.stringify({ code: 'person_not_found', message: 'No.' })], { type: 'application/json' }),
      { status: 404, statusText: 'Not Found' },
    );

    const error = await promise.then(
      () => null,
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe('person_not_found');
  });
});
