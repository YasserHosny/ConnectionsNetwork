import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed, fakeAsync, tick } from '@angular/core/testing';
import { FormGroup } from '@angular/forms';
import { provideRouter } from '@angular/router';
import { provideTranslateService } from '@ngx-translate/core';
import type { Strength } from '@connections/domain-types';
import { Observable, Subject, of, throwError } from 'rxjs';

import { ApiError } from '../../core/api.client';
import { AuthService } from '../../core/auth.service';
import { DraftStore } from '../../core/draft.store';
import { LocaleService } from '../../core/locale.service';
import { fakeAuthService, fakeSession, loadCatalogues } from '../../testing/test-helpers';
import type { AssistantChanges } from './assistant/assistant.model';
import { type PersonFormValue } from './person-form.model';
import { PersonFormComponent } from './person-form.component';

const AR_STRENGTH_HELP =
  'أي شخص يمكنك مراسلته ويعرف من أنت. من قابلته مرة واحدة فقط: علاقة ضعيفة. من أعطاك كارته فقط وقد لا يعرف من أنت: عابرة.';

describe('PersonFormComponent', () => {
  let fixture: ComponentFixture<PersonFormComponent>;
  let drafts: DraftStore;
  let submitter: jasmine.Spy<(value: PersonFormValue, idempotencyKey: string, retry: boolean) => Observable<unknown>>;
  let saved: jasmine.Spy;

  const el = () => fixture.nativeElement as HTMLElement;
  const field = (name: string) => el().querySelector(`[formcontrolname="${name}"]`) as HTMLInputElement;
  const alertText = () => el().querySelector('[role=alert]')?.textContent ?? '';

  function setText(name: string, value: string): void {
    const input = field(name);
    input.value = value;
    input.dispatchEvent(new Event('input'));
  }

  function chooseStrength(value: Strength): void {
    (el().querySelector(`mat-radio-button[value="${value}"] input`) as HTMLInputElement).click();
  }

  async function submit(): Promise<void> {
    el().querySelector('form')?.dispatchEvent(new Event('submit'));
    await fixture.whenStable();
    fixture.detectChanges();
  }

  function create(inputs: Record<string, unknown> = {}): void {
    fixture = TestBed.createComponent(PersonFormComponent);
    fixture.componentRef.setInput('draftKey', 'add-person');
    fixture.componentRef.setInput('submitter', submitter);
    for (const [key, value] of Object.entries(inputs)) fixture.componentRef.setInput(key, value);
    fixture.componentInstance.saved.subscribe(saved);
    fixture.detectChanges();
  }

  beforeEach(() => {
    localStorage.clear();
    submitter = jasmine.createSpy('submitter').and.returnValue(of({ ok: true }));
    saved = jasmine.createSpy('saved');
    TestBed.configureTestingModule({
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        provideTranslateService(),
        { provide: AuthService, useValue: fakeAuthService(fakeSession('aal2')) },
      ],
    });
    loadCatalogues();
    TestBed.inject(LocaleService).setLocale('en');
    drafts = TestBed.inject(DraftStore);
  });

  afterEach(() => {
    localStorage.clear();
    delete (navigator as unknown as Record<string, unknown>)['contacts'];
  });

  it('form invalid without any name', async () => {
    create();
    chooseStrength('normal');

    await submit();

    expect(submitter).not.toHaveBeenCalled();
    expect(el().textContent).toContain('Enter a name in Arabic or English.');
  });

  it('is invalid without a strength', async () => {
    create();
    setText('nameLatin', 'Sara Ali');

    await submit();

    expect(submitter).not.toHaveBeenCalled();
    expect(el().textContent).toContain('Choose the connection strength.');
  });

  it('accepts a name in either script alone', async () => {
    create();
    setText('nameAr', 'سارة علي');
    chooseStrength('weak');

    await submit();

    expect(submitter).toHaveBeenCalledTimes(1);
    expect(submitter.calls.mostRecent().args[0].nameAr).toBe('سارة علي');
    expect(saved).toHaveBeenCalledWith({ ok: true });
  });

  it('shows the connection definition under the strength control, in Arabic', () => {
    TestBed.inject(LocaleService).setLocale('ar');
    create();

    expect(el().querySelector('.strength-help')?.textContent?.trim()).toBe(AR_STRENGTH_HELP);
  });

  it('offers four strengths, Just met last', () => {
    const labels = () =>
      Array.from(el().querySelectorAll('mat-radio-button')).map((b) => b.textContent?.trim());

    create();
    expect(labels()).toEqual(['Strong', 'Normal', 'Weak', 'Just met']);

    TestBed.inject(LocaleService).setLocale('ar');
    fixture.detectChanges();
    expect(labels().at(-1)).toBe('عابرة');
  });

  it('submits Just met when it is chosen', async () => {
    create();
    setText('nameLatin', 'Sara Ali');
    chooseStrength('just_met');

    await submit();

    expect(submitter.calls.mostRecent().args[0].strength).toBe('just_met');
  });

  it('keeps the optional fields collapsed under More details', () => {
    create();
    const more = el().querySelector('details.more') as HTMLDetailsElement;

    expect(more.open).toBeFalse();
    expect(more.querySelector('summary')?.textContent).toContain('More details');
    expect(more.contains(field('headline'))).toBeTrue();
    expect(more.contains(field('nameLatin'))).toBeFalse();
  });

  it('failed submit saves draft and shows retry', async () => {
    submitter.and.returnValue(throwError(() => new ApiError('network_error', 'down', 0)));
    create();
    setText('nameLatin', 'Sara Ali');
    chooseStrength('weak');

    await submit();

    expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara Ali');
    expect(drafts.load<PersonFormValue>('add-person')?.strength).toBe('weak');
    expect(alertText()).toContain('kept on this device');
    const retry = el().querySelector('button.retry') as HTMLButtonElement;
    expect(retry).not.toBeNull();

    submitter.and.returnValue(of({ ok: true }));
    retry.click();
    await fixture.whenStable();
    fixture.detectChanges();

    expect(submitter).toHaveBeenCalledTimes(2);
    expect(saved).toHaveBeenCalledTimes(1);
    expect(drafts.load('add-person')).toBeNull();
    expect(el().querySelector('button.retry')).toBeNull();
  });

  describe('a save still in flight', () => {
    function pendingSave(): Subject<unknown> {
      const pending = new Subject<unknown>();
      submitter.and.returnValue(pending.asObservable());
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      return pending;
    }

    it('does not write its draft back after an explicit sign-out cleared the drafts', async () => {
      const pending = pendingSave();
      await submit();

      drafts.clearAll(); // what AuthService.signOut() does on an explicit sign-out
      pending.error(new ApiError('network_error', 'down', 0));
      await fixture.whenStable();

      expect(drafts.load('add-person')).toBeNull();
    });

    it('still keeps the draft when the session ended (drafts not cleared)', async () => {
      const pending = pendingSave();
      await submit();

      pending.error(new ApiError('auth.unauthenticated', 'ended', 401));
      await fixture.whenStable();

      expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara Ali');
    });

    it('is cancelled when the form is destroyed: nothing written afterwards, no saved event', async () => {
      const pending = pendingSave();
      await submit();
      const before = localStorage.getItem('connections.draft.add-person');

      fixture.destroy();
      expect(pending.observed).toBeFalse();
      pending.error(new ApiError('network_error', 'down', 0));

      expect(localStorage.getItem('connections.draft.add-person')).toBe(before);
      expect(saved).not.toHaveBeenCalled();
    });

    it('is kept with its key before it is sent, so a reload while it is in flight retries it', async () => {
      pendingSave();
      await submit();
      const key = submitter.calls.mostRecent().args[1];

      expect(drafts.load<{ idempotencyKey?: string }>('add-person')?.idempotencyKey).toBe(key);

      fixture.destroy();
      submitter.and.returnValue(of({ ok: true }));
      create();
      expect(field('nameLatin').disabled).toBeTrue();
      (el().querySelector('button.retry') as HTMLButtonElement).click();
      await fixture.whenStable();

      expect(submitter.calls.mostRecent().args[1]).toBe(key);
      expect(submitter.calls.mostRecent().args[2]).toBeTrue();
    });
  });

  it('tells the submitter a first attempt from a retry of the same submission', async () => {
    submitter.and.returnValue(throwError(() => new ApiError('network_error', 'down', 0)));
    create();
    setText('nameLatin', 'Sara Ali');
    chooseStrength('weak');
    await submit();
    expect(submitter.calls.mostRecent().args[2]).toBeFalse();

    submitter.and.returnValue(of({ ok: true }));
    (el().querySelector('button.retry') as HTMLButtonElement).click();
    await fixture.whenStable();

    expect(submitter.calls.mostRecent().args[2]).toBeTrue();
  });

  it('saves a draft on a server error too', async () => {
    submitter.and.returnValue(throwError(() => new ApiError('internal_error', 'boom', 500)));
    create();
    setText('nameLatin', 'Sara Ali');
    chooseStrength('weak');

    await submit();

    expect(drafts.load('add-person')).not.toBeNull();
    expect(el().querySelector('button.retry')).not.toBeNull();
  });

  it('does not keep a rejected request as a submission to retry, and never shows the English API message', async () => {
    submitter.and.returnValue(
      throwError(
        () =>
          new ApiError('validation.invalid_value', 'Request validation failed.', 422, {
            field: 'connect_to_person_id',
            reason: 'person_not_found',
          }),
      ),
    );
    create();
    setText('nameLatin', 'Sara Ali');
    chooseStrength('weak');

    await submit();

    // What was typed may stay as an editable draft; the refused submission (its key) does not.
    expect(drafts.load<{ idempotencyKey?: string }>('add-person')?.idempotencyKey).toBeUndefined();
    expect(field('nameLatin').disabled).toBeFalse();
    expect(el().querySelector('button.retry')).toBeNull();
    expect(alertText()).toContain('no longer exists');
    expect(alertText()).not.toContain('Request validation failed.');
  });

  // ApiClient sends the admin to /mfa or /login (api.client.spec); the form keeps what was typed.
  for (const [what, error] of [
    ['MFA step lapsed', new ApiError('mfa_required', 'Multi-factor authentication is required.', 403)],
    ['session ended', new ApiError('auth.unauthenticated', 'Authentication failed.', 401)],
  ] as const) {
    it(`keeps the draft when the ${what}`, async () => {
      submitter.and.returnValue(throwError(() => error));
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');

      await submit();

      expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara Ali');
      expect(drafts.load<PersonFormValue>('add-person')?.strength).toBe('weak');
      // Said in words too, in case nothing moves the page (a session without its person claim).
      expect(alertText()).toMatch(/session ended|authenticator app/);
    });
  }

  describe('Idempotency-Key', () => {
    const networkDown = () => throwError(() => new ApiError('network_error', 'down', 0));

    it('sends one key per submission, the same one on a retry, and keeps it in the draft', async () => {
      submitter.and.returnValue(networkDown());
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      await submit();
      const key = submitter.calls.mostRecent().args[1] as string;

      expect(key).toMatch(/^[A-Za-z0-9_-]{16,128}$/);
      expect(drafts.load<Record<string, unknown>>('add-person')?.['idempotencyKey']).toBe(key);

      (el().querySelector('button.retry') as HTMLButtonElement).click();
      await fixture.whenStable();
      expect(submitter.calls.mostRecent().args[1]).toBe(key);
    });

    it('resubmits a restored draft with the key it was first sent with', async () => {
      submitter.and.returnValue(networkDown());
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      await submit();
      const key = submitter.calls.mostRecent().args[1];
      fixture.destroy();

      submitter.and.returnValue(of({ ok: true }));
      create();
      await submit();

      expect(submitter.calls.mostRecent().args[1]).toBe(key);
    });

    it('uses a new key for a new person', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      await submit();
      const first = submitter.calls.mostRecent().args[1];
      fixture.destroy();

      create();
      setText('nameLatin', 'Omar');
      chooseStrength('weak');
      await submit();

      expect(submitter.calls.mostRecent().args[1]).not.toBe(first);
    });
  });

  describe('a create that failed is locked until it goes through', () => {
    const networkDown = () => throwError(() => new ApiError('network_error', 'down', 0));
    const formOf = () => (fixture.componentInstance as unknown as { form: FormGroup }).form;
    const dialog = () => document.querySelector('mat-dialog-container');

    async function until<T>(condition: () => T): Promise<NonNullable<T>> {
      let value = condition();
      for (let i = 0; i < 100 && !value; i++) {
        await new Promise((resolve) => setTimeout(resolve, 20));
        fixture.detectChanges();
        value = condition();
      }
      expect(value).toBeTruthy();
      return value as NonNullable<T>;
    }

    async function failCreate(failure = networkDown()): Promise<string> {
      submitter.and.returnValue(failure);
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      await submit();
      return submitter.calls.mostRecent().args[1];
    }

    function lockedControls(): (HTMLInputElement | HTMLButtonElement | HTMLSelectElement | HTMLTextAreaElement)[] {
      return Array.from(el().querySelectorAll<HTMLInputElement>('form input, form select, form textarea')).concat(
        Array.from(el().querySelectorAll<HTMLInputElement>('button.add-row, app-tag-input button')),
      );
    }

    async function startOver(answer: 'confirm' | 'cancel'): Promise<void> {
      (el().querySelector('button.start-over') as HTMLButtonElement).click();
      await until(dialog);
      (document.querySelector(`.dialog-${answer}`) as HTMLButtonElement).click();
      await until(() => !dialog());
      await fixture.whenStable();
      fixture.detectChanges();
    }

    it('disables every input after a network failure and says why', async () => {
      await failCreate();

      const controls = lockedControls();
      expect(controls.length).toBeGreaterThan(5);
      expect(controls.filter((c) => !c.disabled)).toEqual([]);
      expect((el().querySelector('button.save') as HTMLButtonElement).disabled).toBeTrue();
      expect(el().querySelector('.locked-note')?.textContent).toContain('locked until it is saved');
      expect(el().querySelector('button.retry')).not.toBeNull();
      expect(el().querySelector('button.start-over')).not.toBeNull();
    });

    it('locks the form when the session ended too (the draft is kept, R14)', async () => {
      await failCreate(throwError(() => new ApiError('auth.unauthenticated', 'ended', 401)));

      expect(field('nameLatin').disabled).toBeTrue();
      expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara Ali');
      expect(el().querySelector('button.retry')).not.toBeNull();
    });

    it('Retry resends the payload that failed, with its key, whatever a control was set to since', async () => {
      const key = await failCreate();
      const sent = submitter.calls.mostRecent().args[0];

      formOf().get('nameLatin')?.setValue('Changed behind the lock');
      formOf().get('strength')?.setValue('strong');
      submitter.and.returnValue(of({ ok: true }));
      (el().querySelector('button.retry') as HTMLButtonElement).click();
      await fixture.whenStable();

      expect(submitter).toHaveBeenCalledTimes(2);
      expect(submitter.calls.mostRecent().args[0]).toEqual(sent);
      expect(submitter.calls.mostRecent().args[0].nameLatin).toBe('Sara Ali');
      expect(submitter.calls.mostRecent().args[1]).toBe(key);
      expect(saved).toHaveBeenCalledTimes(1);
      expect(drafts.load('add-person')).toBeNull();
    });

    it('a restored draft that carries a key comes back locked, and Retry sends it with that key', async () => {
      const key = await failCreate();
      fixture.destroy();

      submitter.and.returnValue(of({ ok: true }));
      create();

      expect(field('nameLatin').value).toBe('Sara Ali');
      expect(field('nameLatin').disabled).toBeTrue();
      expect(el().querySelector('.locked-note')).not.toBeNull();
      (el().querySelector('button.retry') as HTMLButtonElement).click();
      await fixture.whenStable();

      expect(submitter.calls.mostRecent().args[0].nameLatin).toBe('Sara Ali');
      expect(submitter.calls.mostRecent().args[0].strength).toBe('weak');
      expect(submitter.calls.mostRecent().args[1]).toBe(key);
    });

    it('a restored draft without a key is not locked', () => {
      drafts.save('add-person', { nameLatin: 'Sara Ali', strength: 'weak' });

      create();

      expect(field('nameLatin').disabled).toBeFalse();
      expect(el().querySelector('.locked-note')).toBeNull();
    });

    it('Start over, once confirmed, keeps the typed values editable and sends a new key', async () => {
      const key = await failCreate();

      await startOver('confirm');

      expect(field('nameLatin').disabled).toBeFalse();
      expect(field('nameLatin').value).toBe('Sara Ali');
      expect(el().querySelector('.locked-note')).toBeNull();
      // The failed submission is forgotten; the values may stay only as an editable draft.
      expect(drafts.load<{ idempotencyKey?: string }>('add-person')?.idempotencyKey).toBeUndefined();

      setText('nameLatin', 'Sara Ali Hassan');
      submitter.and.returnValue(of({ ok: true }));
      await submit();

      expect(submitter.calls.mostRecent().args[0].nameLatin).toBe('Sara Ali Hassan');
      expect(submitter.calls.mostRecent().args[1]).not.toBe(key);
    });

    it('Start over keeps the contacts and social links of the failed submission', async () => {
      drafts.save('add-person', {
        nameLatin: 'Sara Ali',
        strength: 'weak',
        contacts: [{ kind: 'phone', value: '01012345678' }],
        socialLinks: [{ kind: 'linkedin', url: 'https://linkedin.com/in/sara' }],
        idempotencyKey: 'restored-key-0123456789',
      });
      create();
      expect(el().querySelector('.locked-note')).not.toBeNull();

      await startOver('confirm');

      expect((el().querySelector('.contacts input.contact-value') as HTMLInputElement).value).toBe('01012345678');
      expect(el().querySelectorAll('.contacts input.contact-value').length).toBe(1);
      const urls = Array.from(el().querySelectorAll<HTMLInputElement>('input')).map((i) => i.value);
      expect(urls).toContain('https://linkedin.com/in/sara');

      submitter.and.returnValue(of({ ok: true }));
      await submit();
      const sent = submitter.calls.mostRecent().args[0];
      expect(sent.contacts).toEqual([{ kind: 'phone', value: '01012345678' }]);
      expect(sent.socialLinks).toEqual([{ kind: 'linkedin', url: 'https://linkedin.com/in/sara' }]);
    });

    it('Start over that is cancelled keeps the form locked and the draft', async () => {
      await failCreate();

      await startOver('cancel');

      expect(field('nameLatin').disabled).toBeTrue();
      expect(drafts.load('add-person')).not.toBeNull();
    });

    it('says to start over when the server already took this key with other details', async () => {
      await failCreate();
      submitter.and.returnValue(
        throwError(
          () =>
            new ApiError(
              'idempotency_key_reused',
              'This Idempotency-Key was already used with a different request.',
              422,
            ),
        ),
      );

      (el().querySelector('button.retry') as HTMLButtonElement).click();
      await fixture.whenStable();
      fixture.detectChanges();

      expect(alertText()).toContain('already received with different details');
      expect(alertText()).not.toContain('Idempotency-Key');
      expect(el().querySelector('button.start-over')).not.toBeNull();
    });

    it('does not lock an edit: it keeps its draft and stays editable', async () => {
      submitter.and.returnValue(networkDown());
      create({ mode: 'edit', draftKey: 'edit-person:7', initial: { nameAr: '', nameLatin: 'Omar' } });
      setText('nameLatin', 'Omar Said');

      await submit();

      expect(drafts.load<PersonFormValue>('edit-person:7')?.nameLatin).toBe('Omar Said');
      expect(field('nameLatin').disabled).toBeFalse();
      expect(el().querySelector('.locked-note')).toBeNull();

      setText('nameLatin', 'Omar Saeed');
      submitter.and.returnValue(of({ ok: true }));
      (el().querySelector('button.retry') as HTMLButtonElement).click();
      await fixture.whenStable();

      expect(submitter.calls.mostRecent().args[0].nameLatin).toBe('Omar Saeed');
      expect(saved).toHaveBeenCalledTimes(1);
    });

    it('keeps an edit as a draft before it is sent, so a reload mid-save loses nothing', async () => {
      submitter.and.returnValue(new Subject<unknown>().asObservable());
      create({ mode: 'edit', draftKey: 'edit-person:7', initial: { nameLatin: 'Omar' } });
      setText('nameLatin', 'Omar Khaled');

      await submit();

      expect(drafts.load<PersonFormValue>('edit-person:7')?.nameLatin).toBe('Omar Khaled');
    });

    it('a restored edit draft is not locked', async () => {
      submitter.and.returnValue(networkDown());
      create({ mode: 'edit', draftKey: 'edit-person:7', initial: { nameAr: '', nameLatin: 'Omar' } });
      setText('nameLatin', 'Omar Said');
      await submit();
      fixture.destroy();

      create({ mode: 'edit', draftKey: 'edit-person:7', initial: { nameAr: '', nameLatin: 'Omar' } });

      expect(field('nameLatin').value).toBe('Omar Said');
      expect(field('nameLatin').disabled).toBeFalse();
    });
  });

  it('keeps Save disabled after a successful save, until the page moves on', async () => {
    create();
    setText('nameLatin', 'Sara Ali');
    chooseStrength('weak');

    await submit();
    await submit();

    expect(submitter).toHaveBeenCalledTimes(1);
    expect((el().querySelector('button.save') as HTMLButtonElement).disabled).toBeTrue();
  });

  describe('text typed in a tag field but not added', () => {
    function openMore(): void {
      (el().querySelector('details.more summary') as HTMLElement).click();
      fixture.detectChanges();
    }

    function typeTag(index: number, text: string): void {
      const input = el().querySelectorAll('app-tag-input input')[index] as HTMLInputElement;
      input.value = text;
      input.dispatchEvent(new Event('input'));
      fixture.detectChanges();
    }

    it('is added on save when nothing else is needed (an industry)', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      openMore();
      typeTag(1, 'Banking');

      await submit();

      expect(submitter).toHaveBeenCalledTimes(1);
      expect(submitter.calls.mostRecent().args[0].industries).toEqual(['Banking']);
    });

    it('blocks the save when a skill has no category, naming the text', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      openMore();
      typeTag(0, 'Python');

      await submit();

      expect(submitter).not.toHaveBeenCalled();
      expect(el().querySelector('.pending-tag')?.textContent).toContain('Python');
    });

    it('cannot be typed after a failed create: the tag fields are locked until it goes through', async () => {
      submitter.and.returnValue(throwError(() => new ApiError('network_error', 'down', 0)));
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      openMore();
      typeTag(1, 'Banking');
      await submit();
      const key = submitter.calls.mostRecent().args[1];

      const tagFields = Array.from(el().querySelectorAll<HTMLInputElement | HTMLButtonElement | HTMLSelectElement>(
        'app-tag-input input, app-tag-input button, app-tag-input select',
      ));
      expect(tagFields.length).toBeGreaterThan(0);
      expect(tagFields.every((f) => f.disabled)).toBeTrue();

      submitter.and.returnValue(of({ ok: true }));
      (el().querySelector('button.retry') as HTMLButtonElement).click();
      await fixture.whenStable();

      expect(submitter).toHaveBeenCalledTimes(2);
      expect(submitter.calls.mostRecent().args[0].industries).toEqual(['Banking']);
      expect(submitter.calls.mostRecent().args[1]).toBe(key);
    });

    it('is added on save when the skill has its category', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      openMore();
      typeTag(0, 'Python');
      const category = el().querySelector('app-tag-input select.category') as HTMLSelectElement;
      category.value = 'technical';
      category.dispatchEvent(new Event('change'));

      await submit();

      expect(submitter.calls.mostRecent().args[0].skills).toEqual([
        { label: 'Python', category: 'technical', level: null },
      ]);
    });
  });

  describe('a draft that belongs to someone (the contributor page)', () => {
    async function failOnce(owner: string): Promise<void> {
      submitter.and.returnValue(throwError(() => new ApiError('network_error', 'down', 0)));
      create({ draftKey: 'contribute', draftOwner: owner, draftMaxAgeDays: 7, contributor: true });
      setText('nameLatin', 'Hoda');
      chooseStrength('weak');
      await submit();
      fixture.destroy();
    }

    it('records who it belongs to and when it was saved', async () => {
      await failOnce('Sami');

      const stored = drafts.load<Record<string, unknown>>('contribute');
      expect(stored?.['draftOwner']).toBe('Sami');
      expect(Date.now() - Date.parse(stored?.['savedAt'] as string)).toBeLessThan(60_000);
    });

    it('is restored for the same contributor', async () => {
      await failOnce('Sami');

      create({ draftKey: 'contribute', draftOwner: 'Sami', draftMaxAgeDays: 7, contributor: true });

      expect(field('nameLatin').value).toBe('Hoda');
    });

    it('is dropped for another contributor', async () => {
      await failOnce('Sami');

      create({ draftKey: 'contribute', draftOwner: 'Karim', draftMaxAgeDays: 7, contributor: true });

      expect(field('nameLatin').value).toBe('');
      expect(drafts.load('contribute')).toBeNull();
    });

    it('is dropped once it is older than its maximum age', () => {
      const eightDaysAgo = new Date(Date.now() - 8 * 24 * 3600 * 1000).toISOString();
      drafts.save('contribute', { nameLatin: 'Hoda', draftOwner: 'Sami', savedAt: eightDaysAgo });

      create({ draftKey: 'contribute', draftOwner: 'Sami', draftMaxAgeDays: 7, contributor: true });

      expect(field('nameLatin').value).toBe('');
      expect(drafts.load('contribute')).toBeNull();
    });
  });

  it('restores the typed input when the page is reopened after an MFA step', async () => {
    submitter.and.returnValue(
      throwError(() => new ApiError('mfa_required', 'Multi-factor authentication is required.', 403)),
    );
    create();
    setText('nameLatin', 'Sara Ali');
    chooseStrength('weak');
    await submit();
    fixture.destroy();

    create();

    expect(field('nameLatin').value).toBe('Sara Ali');
    expect(el().querySelector('.locked-note')).not.toBeNull();
  });

  it('restores a saved draft, and discarding it clears the form', async () => {
    drafts.save('add-person', {
      nameLatin: 'Sara Ali',
      strength: 'weak',
      contacts: [{ kind: 'phone', value: '0101' }],
      skills: [{ label: 'Python', category: 'technical', level: 'good' }],
    });
    create();

    expect(field('nameLatin').value).toBe('Sara Ali');
    expect((el().querySelector('mat-radio-button[value="weak"] input') as HTMLInputElement).checked).toBeTrue();
    expect((el().querySelector('details.more') as HTMLDetailsElement).open).toBeTrue();
    expect((el().querySelector('.contacts input.contact-value') as HTMLInputElement).value).toBe('0101');
    expect(el().textContent).toContain('Python');
    expect(el().querySelector('.draft-note')).not.toBeNull();

    (el().querySelector('button.discard') as HTMLButtonElement).click();
    fixture.detectChanges();

    expect(field('nameLatin').value).toBe('');
    expect(drafts.load('add-person')).toBeNull();
    expect(el().querySelector('.draft-note')).toBeNull();
  });

  describe('typed input, before any save', () => {
    it('is kept as a draft after a pause, not on every keystroke', fakeAsync(() => {
      create();
      setText('nameLatin', 'Sara');
      chooseStrength('weak');

      expect(drafts.load('add-person')).toBeNull();
      tick(1000);

      expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara');
      expect(drafts.load<PersonFormValue>('add-person')?.strength).toBe('weak');
    }));

    it('comes back editable when the page is opened again', fakeAsync(() => {
      create();
      setText('nameLatin', 'Sara');
      tick(1000);
      fixture.destroy();

      create();

      expect(field('nameLatin').value).toBe('Sara');
      expect(field('nameLatin').disabled).toBeFalse();
      expect(el().querySelector('.draft-note')).not.toBeNull();
    }));

    it('leaves no draft once the person is saved', fakeAsync(() => {
      create();
      setText('nameLatin', 'Sara');
      chooseStrength('weak');
      el().querySelector('form')?.dispatchEvent(new Event('submit'));
      tick(1000);

      expect(saved).toHaveBeenCalled();
      expect(drafts.load('add-person')).toBeNull();
    }));

    it('is not written back after an explicit sign-out cleared the drafts', fakeAsync(() => {
      create();
      setText('nameLatin', 'Sara');

      drafts.clearAll(); // what AuthService.signOut() does, before the page goes away
      tick(1000);
      fixture.destroy();

      expect(drafts.load('add-person')).toBeNull();
    }));

    it('keeps the last edit when the form goes away before the pause', fakeAsync(() => {
      create();
      setText('nameLatin', 'Sara');

      fixture.destroy();

      expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara');
    }));

    it('keeps the last edit when the page is being unloaded (a reload)', fakeAsync(() => {
      create();
      setText('nameLatin', 'Sara');

      window.dispatchEvent(new Event('pagehide'));

      expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara');
      fixture.destroy();
    }));

    it('leaves no draft when everything typed is cleared again', fakeAsync(() => {
      create();
      setText('nameLatin', 'Sara');
      tick(1000);
      setText('nameLatin', '');
      tick(1000);

      expect(drafts.load('add-person')).toBeNull();
    }));
  });

  describe('Clear all', () => {
    const clearAll = () => el().querySelector('button.clear-all') as HTMLButtonElement | null;
    const dialog = () => document.querySelector('mat-dialog-container');
    const value = (name: string) => (el().querySelector(`input[formControlName="${name}"]`) as HTMLInputElement).value;

    async function until<T>(condition: () => T): Promise<NonNullable<T>> {
      let found = condition();
      for (let i = 0; i < 100 && !found; i++) {
        await new Promise((resolve) => setTimeout(resolve, 20));
        fixture.detectChanges();
        found = condition();
      }
      expect(found).toBeTruthy();
      return found as NonNullable<T>;
    }

    async function answerClearAll(answer: 'confirm' | 'cancel'): Promise<void> {
      clearAll()!.click();
      await until(dialog);
      (document.querySelector(`.dialog-${answer}`) as HTMLButtonElement).click();
      await until(() => !dialog());
      await fixture.whenStable();
      fixture.detectChanges();
    }

    it('shows once something is filled in on a new person, and not when editing', () => {
      create();
      expect(clearAll()).toBeNull();

      setText('nameLatin', 'Sara Ali');
      fixture.detectChanges();
      expect(clearAll()).not.toBeNull();

      fixture.destroy();
      create({ mode: 'edit', draftKey: 'edit-person:7', initial: { nameLatin: 'Omar' } });
      expect(clearAll()).toBeNull();
    });

    it('shows while a tag is typed but not added, even with nothing else filled in', () => {
      create();
      (el().querySelector('details.more summary') as HTMLElement).click();
      fixture.detectChanges();
      const industry = el().querySelectorAll('app-tag-input input')[1] as HTMLInputElement;

      industry.value = 'Banking';
      industry.dispatchEvent(new Event('input'));
      fixture.detectChanges();
      expect(clearAll()).not.toBeNull();

      industry.value = '';
      industry.dispatchEvent(new Event('input'));
      fixture.detectChanges();
      expect(clearAll()).toBeNull();
    });

    it('once confirmed, empties the whole form and forgets the entry kept on this device', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      setText('nameAr', 'سارة علي');
      chooseStrength('weak');
      const first = el().querySelector('fieldset.contacts input.contact-value') as HTMLInputElement;
      first.value = '0101 234 5678';
      first.dispatchEvent(new Event('input'));
      window.dispatchEvent(new Event('pagehide')); // keeps the draft now rather than after the pause
      fixture.detectChanges();
      expect(drafts.load('add-person')).not.toBeNull();

      await answerClearAll('confirm');
      window.dispatchEvent(new Event('pagehide'));

      expect(value('nameLatin')).toBe('');
      expect(value('nameAr')).toBe('');
      expect(el().querySelectorAll('fieldset.contacts .row').length).toBe(1);
      expect((el().querySelector('fieldset.contacts input.contact-value') as HTMLInputElement).value).toBe('');
      expect(el().querySelector('mat-radio-button.mat-mdc-radio-checked')).toBeNull();
      expect(drafts.load('add-person')).toBeNull();
      expect(clearAll()).toBeNull();
    });

    it('drops a tag typed but not added, so the next person is saved without it', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      (el().querySelector('details.more summary') as HTMLElement).click();
      fixture.detectChanges();
      const industry = el().querySelectorAll('app-tag-input input')[1] as HTMLInputElement;
      industry.value = 'Banking';
      industry.dispatchEvent(new Event('input'));
      fixture.detectChanges();

      await answerClearAll('confirm');
      setText('nameLatin', 'Omar Hassan');
      chooseStrength('weak');
      await submit();

      expect(submitter.calls.mostRecent().args[0].industries).toEqual([]);
    });

    it('drops a contact card still being read, so it does not fill the cleared form', async () => {
      let finishRead!: (text: string) => void;
      spyOn(File.prototype, 'text').and.callFake(() => new Promise<string>((resolve) => (finishRead = resolve)));
      create();
      setText('nameLatin', 'Sara Ali');
      fixture.detectChanges();
      const input = el().querySelector('input.card-file') as HTMLInputElement;
      const files = new DataTransfer();
      files.items.add(new File([''], 'Omar.vcf', { type: 'text/vcard' }));
      input.files = files.files;
      input.dispatchEvent(new Event('change'));

      await answerClearAll('confirm');
      finishRead(['BEGIN:VCARD', 'FN:Omar Hassan', 'TEL:0122 222 2222', 'END:VCARD'].join('\n'));
      await new Promise((resolve) => setTimeout(resolve));
      fixture.detectChanges();

      expect(value('nameLatin')).toBe('');
      expect((el().querySelector('fieldset.contacts input.contact-value') as HTMLInputElement).value).toBe('');
      expect((el().querySelector('button.save') as HTMLButtonElement).disabled).toBeFalse();
    });

    it('asks first and, when cancelled, keeps everything', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      fixture.detectChanges();

      await answerClearAll('cancel');

      expect(value('nameLatin')).toBe('Sara Ali');
      expect(clearAll()).not.toBeNull();
    });
  });

  describe('importing a contact from the phone', () => {
    const giveContacts = (select: () => Promise<unknown>) =>
      Object.defineProperty(navigator, 'contacts', { configurable: true, value: { select } });
    const atTop = (selector: string) => el().querySelector(`form > .top-actions > ${selector}`) as HTMLElement | null;
    const inContacts = (selector: string) => el().querySelector(`fieldset.contacts ${selector}`) as HTMLElement | null;
    const contactValues = () =>
      Array.from(el().querySelectorAll<HTMLInputElement>('fieldset.contacts input.contact-value')).map((i) => i.value);

    const card = (name: string, tel: string) => ['BEGIN:VCARD', `FN:${name}`, `TEL:${tel}`, 'END:VCARD'].join('\n');
    const nameLatin = () => (el().querySelector('input[formControlName="nameLatin"]') as HTMLInputElement).value;
    const cardAlert = () => el().querySelector('fieldset.contacts [role="alert"]')?.textContent?.trim();

    /** Chooses a .vcf file without waiting for it to be read. */
    function selectCard(text = ''): void {
      const input = el().querySelector('input.card-file') as HTMLInputElement;
      const files = new DataTransfer();
      files.items.add(new File([text], 'Sara Ali.vcf', { type: 'text/vcard' }));
      input.files = files.files;
      input.dispatchEvent(new Event('change'));
    }

    async function settle(): Promise<void> {
      await new Promise((resolve) => setTimeout(resolve));
      fixture.detectChanges();
    }

    /** Reading a chosen file waits until the test hands over its text. */
    function holdReads(): ((text: string) => void)[] {
      const reads: ((text: string) => void)[] = [];
      spyOn(File.prototype, 'text').and.callFake(() => new Promise<string>((resolve) => reads.push(resolve)));
      return reads;
    }

    /** Chooses a .vcf file, then waits (up to a second) for the form to show what it held. */
    async function chooseCard(text: string): Promise<void> {
      const input = el().querySelector('input.card-file') as HTMLInputElement;
      const files = new DataTransfer();
      files.items.add(new File([text], 'Sara Ali.vcf', { type: 'text/vcard' }));
      input.files = files.files;
      // What the form holds and says; markup alone changes for other reasons while the file is read.
      const shown = () =>
        JSON.stringify([
          Array.from(el().querySelectorAll<HTMLInputElement>('form input:not([type=file])')).map((i) => i.value),
          el().querySelector('fieldset.contacts [role="alert"]')?.textContent,
        ]);
      const before = shown();
      input.dispatchEvent(new Event('change'));
      for (let waited = 0; waited < 1000 && shown() === before; waited += 10) {
        await new Promise((resolve) => setTimeout(resolve, 10));
        fixture.detectChanges();
      }
    }

    afterEach(() => delete (navigator as unknown as Record<string, unknown>)['contacts']);

    it('offers the contacts list at the top and in Contact details where the phone has one', () => {
      giveContacts(() => Promise.resolve([]));
      create();

      expect(atTop('button.pick-contact')).not.toBeNull();
      expect(inContacts('button.pick-contact')).not.toBeNull();
      expect(el().querySelector('button.import-card')).toBeNull();
    });

    it('offers a contact card import at the top and in Contact details elsewhere (iPhone)', () => {
      create();

      expect(el().querySelector('button.pick-contact')).toBeNull();
      expect(atTop('button.import-card')).not.toBeNull();
      expect(inContacts('button.import-card')).not.toBeNull();
      expect((el().querySelector('input.card-file') as HTMLInputElement).accept).toContain('.vcf');
    });

    it('fills the name and every phone and email of the contact picked in Contact details', async () => {
      giveContacts(() =>
        Promise.resolve([{ name: ['Sara Ali'], tel: ['0101 234 5678', '02 555 1234'], email: ['s@example.com'] }]),
      );
      create();

      inContacts('button.pick-contact')!.click();
      await fixture.whenStable();
      fixture.detectChanges();
      chooseStrength('weak');
      await submit();

      const value = submitter.calls.mostRecent().args[0];
      expect(value.nameLatin).toBe('Sara Ali');
      expect(value.contacts).toEqual([
        { kind: 'phone', value: '0101 234 5678' },
        { kind: 'phone', value: '02 555 1234' },
        { kind: 'email', value: 's@example.com' },
      ]);
    });

    it('fills the name, phones and email from a chosen contact card', async () => {
      create();
      inContacts('button.import-card')!.click();

      await chooseCard(
        ['BEGIN:VCARD', 'VERSION:3.0', 'FN:سارة علي', 'TEL;type=CELL:0101 234 5678', 'EMAIL:s@example.com', 'END:VCARD'].join(
          '\r\n',
        ),
      );

      expect((el().querySelector('input[formControlName="nameAr"]') as HTMLInputElement).value).toBe('سارة علي');
      expect(contactValues()).toEqual(['0101 234 5678', 's@example.com']);
    });

    it('keeps a name already typed and skips numbers already there', async () => {
      create();
      setText('nameLatin', 'Sara');
      const first = el().querySelector('fieldset.contacts input.contact-value') as HTMLInputElement;
      first.value = '01012345678';
      first.dispatchEvent(new Event('input'));

      await chooseCard(['BEGIN:VCARD', 'FN:Sara Ali', 'TEL:0101 234 5678', 'TEL:02 555 1234', 'END:VCARD'].join('\n'));

      expect((el().querySelector('input[formControlName="nameLatin"]') as HTMLInputElement).value).toBe('Sara');
      expect(contactValues()).toEqual(['01012345678', '02 555 1234']);
    });

    it('says so when the chosen file holds no name, number or email', async () => {
      create();

      await chooseCard('not a contact card');

      expect(el().querySelector('fieldset.contacts [role="alert"]')?.textContent?.trim()).toBe(
        'That file has no contact in it. In Contacts, open the person, tap Share Contact and save it to Files.',
      );
    });

    it('says so when the chosen file cannot be read', async () => {
      spyOn(File.prototype, 'text').and.rejectWith(new DOMException('gone', 'NotReadableError'));
      create();

      selectCard();
      await settle();

      expect(cardAlert()).toBe("We couldn't read that file. Choose the contact card again.");
    });

    it('keeps emails that differ only by a dot, and skips one that differs only in case', async () => {
      create();
      const kind = el().querySelector('fieldset.contacts select') as HTMLSelectElement;
      kind.value = 'email';
      kind.dispatchEvent(new Event('change'));
      const first = el().querySelector('fieldset.contacts input.contact-value') as HTMLInputElement;
      first.value = 'sara.ali@example.org';
      first.dispatchEvent(new Event('input'));

      await chooseCard(
        ['BEGIN:VCARD', 'FN:Sara Ali', 'EMAIL:saraali@example.org', 'EMAIL:Sara.Ali@Example.org', 'END:VCARD'].join('\n'),
      );

      expect(contactValues()).toEqual(['sara.ali@example.org', 'saraali@example.org']);
    });

    it('applies only the card chosen last when two are read at once', async () => {
      const reads = holdReads();
      create();

      selectCard();
      selectCard();
      reads[1](card('Omar Hassan', '0122 222 2222'));
      await settle();
      reads[0](card('Sara Ali', '0101 234 5678'));
      await settle();

      expect(nameLatin()).toBe('Omar Hassan');
      expect(contactValues()).toEqual(['0122 222 2222']);
    });

    it('holds Save until the chosen card has been read', async () => {
      const reads = holdReads();
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');

      selectCard();
      fixture.detectChanges();
      expect((el().querySelector('button.save') as HTMLButtonElement).disabled).toBeTrue();
      await submit();
      expect(submitter).not.toHaveBeenCalled();

      reads[0](card('Sara Ali', '0101 234 5678'));
      await settle();
      await submit();
      expect(submitter.calls.mostRecent().args[0].contacts).toEqual([{ kind: 'phone', value: '0101 234 5678' }]);
    });
  });

  describe('a new person starts with one WhatsApp number field', () => {
    const contactRows = () => el().querySelectorAll('fieldset.contacts .row');
    const firstKind = () => el().querySelector('fieldset.contacts select') as HTMLSelectElement;
    const firstValue = () => el().querySelector('fieldset.contacts input.contact-value') as HTMLInputElement;

    for (const [who, inputs] of [
      ['the admin', {}],
      ['a contributor', { contributor: true, draftKey: 'contribute' }],
    ] as const) {
      it(`for ${who}, next to the names, outside More details`, () => {
        create(inputs);

        expect(contactRows().length).toBe(1);
        expect(firstKind().value).toBe('whatsapp');
        expect(firstValue().value).toBe('');
        expect(el().querySelector('details.more')?.contains(firstValue())).toBeFalse();
        expect((el().querySelector('details.more') as HTMLDetailsElement).open).toBeFalse();
      });
    }

    it('is labelled by what it holds, and follows a change of type', () => {
      TestBed.inject(LocaleService).setLocale('ar');
      create();
      const label = () => el().querySelector('fieldset.contacts mat-label:not(:first-child), fieldset.contacts .grow mat-label')?.textContent?.trim();

      expect(label()).toBe('رقم واتساب');

      firstKind().value = 'email';
      firstKind().dispatchEvent(new Event('change'));
      fixture.detectChanges();
      expect(label()).toBe('البريد الإلكتروني');

      firstKind().value = 'phone';
      firstKind().dispatchEvent(new Event('change'));
      fixture.detectChanges();
      expect(label()).toBe('رقم الهاتف');
    });

    it('sends the number typed into it', async () => {
      create();
      setText('nameLatin', 'Sara Ali');
      chooseStrength('weak');
      firstValue().value = '0101 234 5678';
      firstValue().dispatchEvent(new Event('input'));

      await submit();

      expect(submitter.calls.mostRecent().args[0].contacts).toEqual([{ kind: 'whatsapp', value: '0101 234 5678' }]);
    });

    it('is filled by a picked contact instead of adding a row beside it', async () => {
      Object.defineProperty(navigator, 'contacts', {
        configurable: true,
        value: { select: () => Promise.resolve([{ name: ['Sara Ali'], tel: ['0101 234 5678'], email: [] }]) },
      });
      create();
      (el().querySelector('button.pick-contact') as HTMLButtonElement).click();
      await fixture.whenStable();
      fixture.detectChanges();

      expect(contactRows().length).toBe(1);
      expect(firstValue().value).toBe('0101 234 5678');
    });

    it('is not added when editing someone', () => {
      create({ mode: 'edit', draftKey: 'edit-person:7', initial: { nameLatin: 'Omar' } });

      expect(contactRows().length).toBe(0);
    });
  });

  it('in edit mode starts from the person and asks for no strength', async () => {
    create({
      mode: 'edit',
      draftKey: 'edit-person:7',
      initial: { nameAr: '', nameLatin: 'Omar', city: 'Cairo' },
    });

    expect(field('nameLatin').value).toBe('Omar');
    expect(el().querySelector('mat-radio-button')).toBeNull();
    expect((el().querySelector('details.more') as HTMLDetailsElement).open).toBeTrue();

    await submit();

    expect(submitter).toHaveBeenCalledTimes(1);
  });

  describe('assistant changes', () => {
    const form = () => fixture.componentInstance;
    const marked = () => [...form().assistantMarked()].sort();
    const markers = () => Array.from(el().querySelectorAll('.assistant-mark'));
    const apply = (changes: AssistantChanges, newSkills: string[] = []): boolean => {
      const applied = form().applyAssistantChanges(changes, newSkills);
      fixture.detectChanges();
      return applied;
    };
    const describedBy = (element: Element | null) => element?.getAttribute('aria-describedby')?.split(' ') ?? [];

    it('applies only the given fields and marks them', () => {
      create();
      setText('city', 'Cairo');

      apply(
        {
          nameAr: 'سارة علي',
          skills: [
            { label: 'Python', category: 'technical', level: 'expert' },
            { label: 'Rust', category: 'technical', level: null },
          ],
        },
        ['rust'],
      );

      const value = form().assistantValue();
      expect(value.nameAr).toBe('سارة علي');
      expect(field('nameAr').value).toBe('سارة علي');
      expect(value.skills).toEqual([
        { label: 'Python', category: 'technical', level: 'expert' },
        { label: 'Rust', category: 'technical', level: null },
      ]);
      expect(value.city).toBe('Cairo');
      expect(marked()).toEqual(['nameAr', 'skills']);
      expect(markers().length).toBe(2);
      expect(markers()[0].textContent?.trim()).toBe('Changed by the assistant');
      expect(markers()[0].getAttribute('aria-label')).toContain('assistant');
      expect(describedBy(field('nameAr'))).toContain(markers()[0].id);
      expect(describedBy(el().querySelector('app-tag-input input'))).toContain(markers()[1].id);
      const chips = Array.from(el().querySelectorAll('app-tag-input .chip'));
      expect(chips[0].querySelector('.chip-new')).toBeNull();
      expect(chips[1].querySelector('.chip-new')?.textContent?.trim()).toBe('(new)');
    });

    it('null clears text, enum and list fields', () => {
      create();
      apply({
        headline: 'Engineer',
        seniority: 'manager',
        availableFor: ['freelance'],
        industries: ['Banking'],
        contacts: [{ kind: 'phone', value: '0100' }],
      });

      apply({ headline: null, seniority: null, availableFor: null, industries: null, contacts: null });

      const value = form().assistantValue();
      expect(value.headline).toBe('');
      expect(value.seniority).toBeNull();
      expect(value.availableFor).toEqual([]);
      expect(value.industries).toEqual([]);
      expect(value.contacts).toEqual([]);
      expect(el().querySelectorAll('fieldset.contacts .row').length).toBe(0);
    });

    it('a user edit clears that field marker; the assistant patch does not', () => {
      create();
      apply({ nameLatin: 'Sara', headline: 'Engineer' });
      apply({ city: 'Cairo', headline: 'Senior engineer' });
      expect(marked()).toEqual(['city', 'headline', 'nameLatin']);

      setText('nameLatin', 'Sarah');
      fixture.detectChanges();

      expect(marked()).toEqual(['city', 'headline']);
      expect(markers().length).toBe(2);
    });

    it('the next assistantValue() carries the hand-edited value', () => {
      create();
      apply({ nameLatin: 'Sara' });

      setText('nameLatin', 'Sarah');

      const value = form().assistantValue();
      expect(value.nameLatin).toBe('Sarah');
      // No blank-row dropping here: the add form's empty WhatsApp row is still in it.
      expect(value.contacts).toEqual([{ kind: 'whatsapp', value: '' }]);
    });

    it('rebuilds contacts and social links from a list change', () => {
      create();
      apply({
        contacts: [
          { kind: 'phone', value: '0100 123' },
          { kind: 'email', value: 's@example.com' },
        ],
        socialLinks: [{ kind: 'linkedin', url: 'https://linkedin.com/in/sara' }],
      });

      const contactValues = Array.from(el().querySelectorAll<HTMLInputElement>('fieldset.contacts input.contact-value'));
      expect(contactValues.map((i) => i.value)).toEqual(['0100 123', 's@example.com']);
      expect((el().querySelector('fieldset.social-links input.social-url') as HTMLInputElement).value).toBe(
        'https://linkedin.com/in/sara',
      );
      expect(form().assistantValue().socialLinks).toEqual([{ kind: 'linkedin', url: 'https://linkedin.com/in/sara' }]);
      expect(marked()).toEqual(['contacts', 'socialLinks']);

      contactValues[0].value = '0100 999';
      contactValues[0].dispatchEvent(new Event('input'));

      expect(marked()).toEqual(['socialLinks']);
      expect(form().assistantValue().contacts[0].value).toBe('0100 999');
    });

    it('never changes connectTo', () => {
      create();
      const target = { id: 'p-1', name: 'Ali' };
      form()['form'].controls.connectTo.setValue(target);

      apply({ connectTo: null, nameLatin: 'Sara', unknownField: 'x' } as unknown as AssistantChanges);

      expect(form().assistantValue().connectTo).toEqual(target);
      expect(form().assistantValue().nameLatin).toBe('Sara');
      expect(marked()).toEqual(['nameLatin']);
    });

    it('skips a field changed since the turn was sent, and applies the others', () => {
      create();
      setText('nameLatin', 'Sara');
      const sent = form().assistantValue();
      setText('nameLatin', 'Sarah');

      const applied = form().applyAssistantChanges({ nameLatin: 'Sara Ali', city: 'Cairo' }, [], sent);
      fixture.detectChanges();

      expect(applied).toBeTrue();
      expect(form().assistantValue().nameLatin).toBe('Sarah');
      expect(form().assistantValue().city).toBe('Cairo');
      expect(marked()).toEqual(['city']);
    });

    it('skips strength and the connection note when Connected to changed since the turn was sent', () => {
      create();
      const sent = form().assistantValue();
      form()['form'].controls.connectTo.setValue({ id: 'p-1', name: 'Ali' });

      const applied = form().applyAssistantChanges(
        { strength: 'strong', connectionNote: 'college friend', city: 'Cairo' },
        [],
        sent,
      );
      fixture.detectChanges();

      expect(applied).toBeTrue();
      expect(form().assistantValue().strength).toBeNull();
      expect(form().assistantValue().connectionNote).toBe('');
      expect(form().assistantValue().city).toBe('Cairo');
      expect(marked()).toEqual(['city']);
    });

    it('never applies a strength while connected to someone other than the admin', () => {
      create();
      form()['form'].controls.connectTo.setValue({ id: 'p-1', name: 'Ali' });
      const sent = form().assistantValue();

      form().applyAssistantChanges({ strength: 'strong', connectionNote: 'neighbours' }, [], sent);
      apply({ strength: 'weak' });

      expect(form().assistantValue().strength).toBeNull();
      expect(form().assistantValue().connectionNote).toBe('neighbours');
      expect(marked()).toEqual(['connectionNote']);
    });

    it('returns true when applied', () => {
      create();

      expect(apply({ nameLatin: 'Sara' })).toBeTrue();
    });

    it('applies nothing and returns false while a failed create is locked', async () => {
      submitter.and.returnValue(throwError(() => new ApiError('network_error', 'down', 0)));
      create();
      setText('nameLatin', 'Sara');
      chooseStrength('weak');
      await submit();
      expect(form().assistantBlocked()).toBeTrue();

      expect(apply({ nameLatin: 'Hoda', city: 'Cairo' })).toBeFalse();

      expect(form().assistantValue().nameLatin).toBe('Sara');
      expect(form().assistantValue().city).toBe('');
      expect(marked()).toEqual([]);
      expect(markers().length).toBe(0);
    });

    it('applies nothing and returns false while a save is in flight, and after it is done', async () => {
      const pending = new Subject<unknown>();
      submitter.and.returnValue(pending);
      create();
      setText('nameLatin', 'Sara');
      chooseStrength('weak');
      await submit();
      expect(form().assistantBlocked()).toBeTrue();

      expect(apply({ nameLatin: 'Hoda' })).toBeFalse();
      expect(form().assistantValue().nameLatin).toBe('Sara');

      pending.next({ ok: true });
      fixture.detectChanges();
      expect(apply({ nameLatin: 'Hoda' })).toBeFalse();
      expect(marked()).toEqual([]);
    });

    it('does not mark a field whose value it leaves as it is (an echo of what was typed)', () => {
      create();
      apply({ nameLatin: 'Sara' });
      setText('nameLatin', 'Sarah');

      apply({ nameLatin: 'Sarah', headline: '' });

      expect(marked()).toEqual([]);
      expect(form().assistantValue().nameLatin).toBe('Sarah');
    });

    it('adding or removing a contact row clears the contacts marker', () => {
      create();
      apply({ contacts: [{ kind: 'phone', value: '0100' }] });
      (el().querySelector('fieldset.contacts button.add-row') as HTMLButtonElement).click();
      fixture.detectChanges();
      expect(marked()).toEqual([]);

      apply({ contacts: [{ kind: 'phone', value: '0100' }, { kind: 'email', value: 's@example.com' }] });
      expect(marked()).toEqual(['contacts']);
      (el().querySelector('fieldset.contacts .row button') as HTMLButtonElement).click();
      fixture.detectChanges();

      expect(marked()).toEqual([]);
      expect(form().assistantValue().contacts).toEqual([{ kind: 'email', value: 's@example.com' }]);
    });

    it('keeps the markers on the radio, the select and the checkboxes through change detection', () => {
      create();
      apply({ strength: 'strong', seniority: 'manager', availableFor: ['freelance'] });
      fixture.detectChanges();
      fixture.detectChanges();

      expect(marked()).toEqual(['availableFor', 'seniority', 'strength']);
      expect(markers().length).toBe(3);
      const ids = markers().map((m) => m.id);
      expect(describedBy(el().querySelector('mat-radio-group'))).toEqual([ids[0]]);
      expect(describedBy(field('seniority'))).toContain(ids[1]);
      expect(describedBy(el().querySelector('fieldset.available'))).toEqual([ids[2]]);
    });

    it('discarding the draft clears the markers and the (new) labels', () => {
      create();
      apply({ skills: [{ label: 'Rust', category: 'technical', level: null }] }, ['Rust']);

      form()['discardDraft']();
      fixture.detectChanges();
      apply({ skills: [{ label: 'Rust', category: 'technical', level: null }] });

      expect(el().querySelector('app-tag-input .chip-new')).toBeNull();
      expect(marked()).toEqual(['skills']);
    });

    describe('in update mode (a card scanned on Edit person)', () => {
      const EXISTING: Partial<PersonFormValue> = {
        nameLatin: 'Omar Said',
        organization: 'Acme',
        contacts: [{ kind: 'phone', value: '01012345678' }],
        socialLinks: [{ kind: 'github', url: 'https://github.com/omar' }],
        skills: [{ label: 'Python', category: 'technical', level: 'good' }],
        industries: ['Banking'],
      };
      const update = (changes: AssistantChanges): boolean => {
        const applied = form().applyAssistantChanges(changes, [], undefined, 'update');
        fixture.detectChanges();
        return applied;
      };

      it('adds a new phone and keeps the old one, replaces the organization (marked), and leaves strength alone', () => {
        create({ mode: 'edit', draftKey: 'edit-person:p-7', initial: EXISTING });

        update({
          contacts: [{ kind: 'phone', value: '01198765432' }],
          organization: 'Vodafone',
          strength: 'strong',
        });

        const value = form().assistantValue();
        expect(value.contacts).toEqual([
          { kind: 'phone', value: '01012345678' },
          { kind: 'phone', value: '01198765432' },
        ]);
        expect(value.organization).toBe('Vodafone');
        expect(value.strength).toBeNull();
        expect(marked()).toEqual(['contacts', 'organization']);
      });

      it('adds new links, skills and industries and never removes one', () => {
        create({ mode: 'edit', draftKey: 'edit-person:p-7', initial: EXISTING });

        update({
          socialLinks: [{ kind: 'linkedin', url: 'https://linkedin.com/in/omar' }],
          skills: [{ label: 'Rust', category: 'technical', level: null }],
          industries: ['Telecom'],
          contacts: [],
        });

        const value = form().assistantValue();
        expect(value.socialLinks).toEqual([
          { kind: 'github', url: 'https://github.com/omar' },
          { kind: 'linkedin', url: 'https://linkedin.com/in/omar' },
        ]);
        expect(value.skills).toEqual([
          { label: 'Python', category: 'technical', level: 'good' },
          { label: 'Rust', category: 'technical', level: null },
        ]);
        expect(value.industries).toEqual(['Banking', 'Telecom']);
        expect(value.contacts).toEqual([{ kind: 'phone', value: '01012345678' }]);
        expect(marked()).toEqual(['industries', 'skills', 'socialLinks']);
      });

      it('never clears a saved field, even when the answer clears it', () => {
        create({
          mode: 'edit',
          draftKey: 'edit-person:p-7',
          initial: { ...EXISTING, city: 'Cairo', seniority: 'manager', availableFor: ['freelance'] },
        });

        update({
          organization: null,
          city: null,
          seniority: null,
          availableFor: null,
          contacts: null,
          headline: 'Engineer',
        });

        const value = form().assistantValue();
        expect(value.organization).toBe('Acme');
        expect(value.city).toBe('Cairo');
        expect(value.seniority).toBe('manager');
        expect(value.availableFor).toEqual(['freelance']);
        expect(value.contacts).toEqual([{ kind: 'phone', value: '01012345678' }]);
        expect(value.headline).toBe('Engineer');
        expect(marked()).toEqual(['headline']);
      });

      it('never blanks a saved text field, even when the answer is blank', () => {
        create({ mode: 'edit', draftKey: 'edit-person:p-7', initial: { ...EXISTING, headline: 'Lead' } });

        update({ organization: '   ', headline: '', city: 'Giza' });

        const value = form().assistantValue();
        expect(value.organization).toBe('Acme');
        expect(value.headline).toBe('Lead');
        expect(value.city).toBe('Giza');
        expect(marked()).toEqual(['city']);
      });

      it('marks nothing for lists the answer only repeats', () => {
        create({ mode: 'edit', draftKey: 'edit-person:p-7', initial: EXISTING });

        update({
          contacts: [{ kind: 'phone', value: ' 010 1234 5678 ' }],
          socialLinks: [{ kind: 'github', url: 'https://GitHub.com/omar' }],
          skills: [{ label: 'python', category: 'technical', level: 'expert' }],
          industries: ['banking'],
        });

        expect(form().assistantValue().contacts).toEqual([{ kind: 'phone', value: '01012345678' }]);
        expect(form().assistantValue().skills).toEqual([{ label: 'Python', category: 'technical', level: 'good' }]);
        expect(marked()).toEqual([]);
      });

      it('tells links apart by their exact path: only the scheme and host ignore case', () => {
        create({
          mode: 'edit',
          draftKey: 'edit-person:p-7',
          initial: { ...EXISTING, socialLinks: [{ kind: 'instagram', url: 'https://instagram.com/Omar' }] },
        });

        update({
          socialLinks: [
            { kind: 'instagram', url: ' HTTPS://Instagram.com/Omar ' },
            { kind: 'instagram', url: 'https://instagram.com/omar' },
          ],
        });

        expect(form().assistantValue().socialLinks).toEqual([
          { kind: 'instagram', url: 'https://instagram.com/Omar' },
          { kind: 'instagram', url: 'https://instagram.com/omar' },
        ]);
      });

      it('fills an empty field', () => {
        create({ mode: 'edit', draftKey: 'edit-person:p-7', initial: EXISTING });

        update({ city: 'Giza', adminNotes: 'From the card (2026-12-07):\nBlood type: O+' });

        expect(form().assistantValue().city).toBe('Giza');
        expect(marked()).toEqual(['adminNotes', 'city']);
      });

      it('add mode still replaces a whole list', () => {
        create();
        form().applyAssistantChanges({ contacts: [{ kind: 'phone', value: '0101' }] }, []);
        form().applyAssistantChanges({ contacts: [{ kind: 'email', value: 'a@b.co' }] }, []);

        expect(form().assistantValue().contacts).toEqual([{ kind: 'email', value: 'a@b.co' }]);
      });
    });

    it('is kept as a draft after a pause, as typing is, and marks the form dirty', fakeAsync(() => {
      create();

      form().applyAssistantChanges({ nameLatin: 'Sara', city: 'Cairo' }, []);
      expect(form()['form'].dirty).toBeTrue();
      tick(1000);

      expect(drafts.load<PersonFormValue>('add-person')?.nameLatin).toBe('Sara');
      expect(drafts.load<PersonFormValue>('add-person')?.city).toBe('Cairo');
    }));
  });

  describe('contributor mode', () => {
    it('hides the admin notes, the connection note and the Connected to picker, and keeps the strength', () => {
      create({ contributor: true, draftKey: 'contribute' });

      expect(field('adminNotes')).toBeNull();
      expect(field('connectionNote')).toBeNull();
      expect(el().querySelector('app-person-picker')).toBeNull();
      expect(el().querySelector('mat-radio-group')).not.toBeNull();
      expect(el().querySelector('.strength-help')?.textContent).toContain('Anyone you could message');
      expect(el().querySelector('legend')?.textContent).not.toContain('Private notes');
    });

    it('still requires a strength', async () => {
      create({ contributor: true, draftKey: 'contribute' });
      setText('nameLatin', 'Sara Ali');

      await submit();

      expect(submitter).not.toHaveBeenCalled();
      expect(el().textContent).toContain('Choose the connection strength.');
    });

    it('shows the admin fields by default', () => {
      create();

      expect(field('adminNotes')).not.toBeNull();
      expect(el().querySelector('app-person-picker')).not.toBeNull();
    });

    it('takes tag suggestions from the given source instead of the admin /tags', async () => {
      const source = jasmine.createSpy('suggestSource').and.returnValue(of([{ label: 'Design', category: null }]));
      create({ contributor: true, draftKey: 'contribute', suggestSource: source });
      (el().querySelector('details.more summary') as HTMLElement).click();
      fixture.detectChanges();

      const input = el().querySelector('app-tag-input input') as HTMLInputElement;
      input.value = 'des';
      input.dispatchEvent(new Event('input'));
      await new Promise((resolve) => setTimeout(resolve, 400));

      expect(source).toHaveBeenCalledWith('skill', 'des');
    });
  });
});
