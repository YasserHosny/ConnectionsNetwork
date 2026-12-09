import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { provideTranslateService } from '@ngx-translate/core';
import { type Observable, Subject, of, throwError } from 'rxjs';

import { ApiError } from '../../../core/api.client';
import { AuthService } from '../../../core/auth.service';
import { DraftStore } from '../../../core/draft.store';
import { LocaleService } from '../../../core/locale.service';
import { fakeAuthService, fakeSession, loadCatalogues } from '../../../testing/test-helpers';
import type { PersonFormValue } from '../person-form.model';
import { PersonFormComponent } from '../person-form.component';
import type {
  AssistantStatus,
  Budget,
  CardDraftRequest,
  CardDraftResponse,
  PersonDraftRequest,
  PersonDraftResponse,
  TranscribeResponse,
} from './assistant.model';
import { AssistantService } from './assistant.service';

const BUDGET: Budget = { used_usd: 0.5, cap_usd: 5, warning: false };
const AVAILABLE: AssistantStatus = {
  available: true,
  reason: null,
  speech: { mode: 'browser', language: 'ar-EG', max_seconds: 59 },
  budget: BUDGET,
  cards: true,
};
const LIMIT_MESSAGE = "The assistant has reached this month's limit. You can still fill the form by hand.";

/** No lone surrogate (the API rejects one in any string). */
const wellFormed = (text: string): boolean => !/\p{Cs}/u.test(text);

function reply(overrides: Partial<PersonDraftResponse> = {}): PersonDraftResponse {
  return { changes: {}, reply: 'Noted.', declined: [], new_skills: [], budget: BUDGET, ...overrides };
}

class FakeAssistantService {
  nextStatus: Observable<AssistantStatus> = of(AVAILABLE);
  readonly status = jasmine.createSpy('status').and.callFake(() => this.nextStatus);
  readonly draft = jasmine
    .createSpy<(request: PersonDraftRequest) => Observable<PersonDraftResponse>>('draft')
    .and.returnValue(of(reply()));
  readonly transcribe = jasmine
    .createSpy<(audio: Blob) => Observable<TranscribeResponse>>('transcribe')
    .and.returnValue(of({ text: '', budget: BUDGET }));
  readonly scanCard = jasmine
    .createSpy<
      (request: CardDraftRequest, front: Blob, back: Blob | null, thumb: Blob) => Observable<CardDraftResponse>
    >('scanCard')
    .and.returnValue(of({ ...reply(), card_upload_id: 'up-1' }));
}

/** A real (tiny) PNG: the panel decodes it like a camera photo. */
async function photo(name = 'card.png', type = 'image/png'): Promise<File> {
  const canvas = new OffscreenCanvas(40, 25);
  const ctx = canvas.getContext('2d')!;
  ctx.fillStyle = '#336699';
  ctx.fillRect(0, 0, 40, 25);
  return new File([await canvas.convertToBlob({ type: 'image/png' })], name, { type });
}

describe('AssistantPanelComponent', () => {
  let fixture: ComponentFixture<PersonFormComponent>;
  let assistant: FakeAssistantService;
  let submitter: jasmine.Spy<(value: PersonFormValue, key: string, retry: boolean) => Observable<unknown>>;

  const el = () => fixture.nativeElement as HTMLElement;
  const form = () => fixture.componentInstance;
  const panel = () => el().querySelector('app-assistant-panel .assistant');
  const box = () => el().querySelector('app-assistant-panel textarea') as HTMLTextAreaElement;
  const sendButton = () => el().querySelector('app-assistant-panel button.send') as HTMLButtonElement;
  const mic = () => el().querySelector('app-assistant-panel ag-voice-capture') as HTMLElement | null;
  const replyRegion = () => el().querySelector('app-assistant-panel .reply') as HTMLElement;
  const panelAlert = () => el().querySelector('app-assistant-panel [role=alert]')?.textContent?.trim() ?? '';
  const lastRequest = () => assistant.draft.calls.mostRecent().args[0];

  function create(inputs: Record<string, unknown> = {}): void {
    fixture = TestBed.createComponent(PersonFormComponent);
    fixture.componentRef.setInput('draftKey', 'add-person');
    fixture.componentRef.setInput('submitter', submitter);
    fixture.componentRef.setInput('assistant', true);
    for (const [key, value] of Object.entries(inputs)) fixture.componentRef.setInput(key, value);
    fixture.detectChanges();
  }

  function type(text: string): void {
    box().value = text;
    box().dispatchEvent(new Event('input'));
    fixture.detectChanges();
  }

  function send(): void {
    sendButton().click();
    fixture.detectChanges();
  }

  function setField(name: string, value: string): void {
    const input = el().querySelector(`[formcontrolname="${name}"]`) as HTMLInputElement;
    input.value = value;
    input.dispatchEvent(new Event('input'));
  }

  /** What the widget does when it starts or stops listening (the panel observes `data-state`). */
  async function micState(state: string): Promise<void> {
    mic()!.dataset['state'] = state;
    await new Promise((resolve) => setTimeout(resolve));
    fixture.detectChanges();
  }

  function emit(type: string, detail: unknown): void {
    mic()!.dispatchEvent(new CustomEvent(type, { detail, bubbles: true, composed: true }));
    fixture.detectChanges();
  }

  beforeEach(() => {
    localStorage.clear();
    assistant = new FakeAssistantService();
    submitter = jasmine.createSpy('submitter').and.returnValue(of({ ok: true }));
    TestBed.configureTestingModule({
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        provideTranslateService(),
        { provide: AuthService, useValue: fakeAuthService(fakeSession('aal2')) },
        { provide: AssistantService, useValue: assistant },
      ],
    });
    loadCatalogues();
    TestBed.inject(LocaleService).setLocale('en');
  });

  afterEach(() => localStorage.clear());

  it('renders nothing when status is unavailable', () => {
    assistant.nextStatus = of({ available: false, reason: 'not_configured' });
    create();

    expect(assistant.status).toHaveBeenCalledTimes(1);
    expect(panel()).toBeNull();
    expect(mic()).toBeNull();
  });

  it('renders nothing when the budget is used up, or the status call fails', () => {
    assistant.nextStatus = of({
      available: false,
      reason: null,
      speech: AVAILABLE.speech,
      budget: { used_usd: 5, cap_usd: 5, warning: true },
    });
    create();
    expect(panel()).toBeNull();

    assistant.nextStatus = throwError(() => new ApiError('assistant_unavailable', 'down', 503));
    create();
    expect(panel()).toBeNull();
  });

  it('is not offered in edit mode or to a contributor', () => {
    create({ mode: 'edit' });
    expect(el().querySelector('app-assistant-panel')).toBeNull();

    create({ contributor: true });
    expect(el().querySelector('app-assistant-panel')).toBeNull();
  });

  it('shows the panel with the widget configured from status', () => {
    create();

    expect(panel()).not.toBeNull();
    expect(box().getAttribute('dir')).toBe('auto');
    expect(box().maxLength).toBe(2000);
    expect(mic()?.getAttribute('mode')).toBe('browser');
    expect(mic()?.getAttribute('language')).toBe('ar-EG');
    expect(mic()?.getAttribute('max-seconds')).toBe('59');
    expect(mic()?.getAttribute('label-start')).toBe('Start voice input');
    expect(mic()?.getAttribute('label-stop')).toBe('Stop voice input');
    expect(replyRegion().getAttribute('aria-live')).toBe('polite');
    expect(el().querySelector('app-assistant-panel .budget')).toBeNull();
  });

  it('uses browser speech and 59 seconds when the status leaves speech out', () => {
    assistant.nextStatus = of({ available: true, reason: null, budget: BUDGET });
    create();

    expect(mic()?.getAttribute('mode')).toBe('browser');
    expect(mic()?.getAttribute('max-seconds')).toBe('59');
  });

  it('shows a quiet budget line when the budget warns', () => {
    assistant.nextStatus = of({ ...AVAILABLE, budget: { used_usd: 4.5, cap_usd: 5, warning: true } });
    create();

    const line = el().querySelector('app-assistant-panel .budget')?.textContent ?? '';
    expect(line).toContain('4.50');
    expect(line).toContain('5.00');
  });

  it('sends utterance, assistant form, history and declined; applies changes; shows reply', () => {
    assistant.draft.and.returnValue(
      of(
        reply({
          changes: { nameLatin: 'Ahmed Samir', organization: 'Vodafone' },
          reply: 'How close are you: strong, normal or weak?',
          declined: ['phone'],
        }),
      ),
    );
    create();
    setField('city', 'Cairo');
    type('  This is Ahmed Samir, an engineer at Vodafone  ');

    send();

    expect(assistant.draft).toHaveBeenCalledTimes(1);
    const request = lastRequest();
    expect(request.utterance).toBe('This is Ahmed Samir, an engineer at Vodafone');
    expect(request.form.city).toBe('Cairo');
    expect(request.form.connectedToAdmin).toBeTrue();
    expect('connectTo' in request.form).toBeFalse();
    expect(request.history).toEqual([]);
    expect(request.declined).toEqual([]);

    const value = form().assistantValue();
    expect(value.nameLatin).toBe('Ahmed Samir');
    expect(value.organization).toBe('Vodafone');
    expect(value.city).toBe('Cairo');
    expect(replyRegion().textContent?.trim()).toBe('How close are you: strong, normal or weak?');
    expect(replyRegion().getAttribute('dir')).toBe('auto');
    expect(box().value).toBe('');
  });

  it('drops the default empty whatsapp row from the request', () => {
    create();
    expect(form().assistantValue().contacts).toEqual([{ kind: 'whatsapp', value: '' }]);
    type('Sara');

    send();

    expect(lastRequest().form.contacts).toEqual([]);
  });

  it('on budget_exhausted shows the limit message and leaves the form untouched', () => {
    assistant.draft.and.returnValue(
      throwError(() => new ApiError('assistant_budget_exhausted', 'limit', 429)),
    );
    create();
    setField('nameLatin', 'Sara');
    const before = form().assistantValue();
    type('She works at Vodafone');

    send();

    expect(panelAlert()).toBe(LIMIT_MESSAGE);
    expect(form().assistantValue()).toEqual(before);
    expect(form().assistantMarked().size).toBe(0);
    expect(box().value).toBe('She works at Vodafone');
    expect(replyRegion().textContent?.trim()).toBe('');
  });

  it('on unavailable the manual Save still works', async () => {
    assistant.draft.and.returnValue(throwError(() => new ApiError('assistant_unavailable', 'down', 503)));
    create();
    type('Sara Ali');
    send();
    expect(panelAlert()).toBe("The assistant can't be reached right now. Try again in a moment.");

    setField('nameLatin', 'Sara Ali');
    (el().querySelector('mat-radio-button[value="weak"] input') as HTMLInputElement).click();
    el().querySelector('form')?.dispatchEvent(new Event('submit'));
    await fixture.whenStable();

    expect(submitter).toHaveBeenCalledTimes(1);
    expect(submitter.calls.mostRecent().args[0].nameLatin).toBe('Sara Ali');
  });

  it('shows a message for each error code, and a generic one for anything else', () => {
    const cases: [string, string][] = [
      ['assistant_failed', "Didn't catch that, try again."],
      ['assistant_rate_limited', 'Too many requests. Wait a moment and try again.'],
      ['assistant_not_configured', "The assistant isn't set up. You can fill the form by hand."],
      [
        'assistant_input_too_large',
        'That conversation got too long for the assistant. You can fill the rest of the form by hand.',
      ],
      ['network_error', 'Something went wrong with the assistant. Try again.'],
    ];
    create();
    for (const [code, message] of cases) {
      assistant.draft.and.returnValue(throwError(() => new ApiError(code, 'x', 500)));
      type('Sara');
      send();
      expect(panelAlert()).withContext(code).toBe(message);
    }
  });

  it('hides the mic when the widget reports unavailable; text + Send still work', () => {
    create();
    expect(mic()).not.toBeNull();

    emit('unavailable', { reason: 'unsupported' });

    expect(mic()).toBeNull();
    type('Sara Ali');
    expect(sendButton().disabled).toBeFalse();
    send();
    expect(assistant.draft).toHaveBeenCalledTimes(1);
    expect(lastRequest().utterance).toBe('Sara Ali');
  });

  describe('speech language switch', () => {
    const languageSwitch = () => el().querySelector('app-assistant-panel .speech-language') as HTMLElement | null;
    const option = (lang: string) =>
      el().querySelector(`app-assistant-panel .speech-language button[lang="${lang}"]`) as HTMLButtonElement;

    it('sits next to the mic, Arabic by default, the language from status', () => {
      create();

      expect(languageSwitch()?.getAttribute('role')).toBe('group');
      expect(languageSwitch()?.getAttribute('aria-label')).toBe('Speech language');
      expect(option('ar').textContent?.trim()).toBe('عربي');
      expect(option('en').textContent?.trim()).toBe('English');
      expect(option('ar').getAttribute('aria-pressed')).toBe('true');
      expect(option('en').getAttribute('aria-pressed')).toBe('false');
      expect(mic()?.getAttribute('language')).toBe('ar-EG');
    });

    it('English makes the mic listen in English, and back', () => {
      create();

      option('en').click();
      fixture.detectChanges();
      expect(mic()?.getAttribute('language')).toBe('en-US');
      expect(option('en').getAttribute('aria-pressed')).toBe('true');
      expect(option('ar').getAttribute('aria-pressed')).toBe('false');

      option('ar').click();
      fixture.detectChanges();
      expect(mic()?.getAttribute('language')).toBe('ar-EG');
    });

    it('Arabic is the Arabic locale the status names', () => {
      assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'browser', language: 'ar-SA', max_seconds: 59 } });
      create();

      expect(mic()?.getAttribute('language')).toBe('ar-SA');
    });

    it('Arabic is ar-EG when the status names no language, or one that is not Arabic', () => {
      for (const language of [null, 'en-US']) {
        assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'browser', language, max_seconds: 59 } });
        create();

        expect(mic()?.getAttribute('language')).withContext(String(language)).toBe('ar-EG');
        fixture.destroy();
      }
    });

    it('is remembered on this device for the next panel', () => {
      create();
      option('en').click();
      fixture.detectChanges();
      fixture.destroy();

      create();

      expect(mic()?.getAttribute('language')).toBe('en-US');
      expect(option('en').getAttribute('aria-pressed')).toBe('true');
    });

    it('ignores a stored value it does not know', () => {
      localStorage.setItem('assistant.speechLanguage', 'fr');
      create();

      expect(mic()?.getAttribute('language')).toBe('ar-EG');
    });

    it('still switches when storage is blocked', () => {
      spyOn(Storage.prototype, 'getItem').and.throwError('blocked');
      spyOn(Storage.prototype, 'setItem').and.throwError('blocked');
      create();

      option('en').click();
      fixture.detectChanges();

      expect(mic()?.getAttribute('language')).toBe('en-US');
    });

    it('cannot be changed while the mic is listening', async () => {
      create();

      await micState('listening');
      expect(option('en').disabled).toBeTrue();
      expect(option('ar').disabled).toBeTrue();

      await micState('idle');
      expect(option('en').disabled).toBeFalse();
    });

    it('is not shown for server speech, or when the mic goes away', () => {
      assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'server', language: null, max_seconds: 59 } });
      create();
      expect(mic()).not.toBeNull();
      expect(languageSwitch()).toBeNull();
      fixture.destroy();

      assistant.nextStatus = of(AVAILABLE);
      create();
      emit('unavailable', { reason: 'unsupported' });
      expect(languageSwitch()).toBeNull();
    });
  });

  it('says so in one line when the microphone was refused', () => {
    create();

    emit('unavailable', { reason: 'denied' });

    expect(mic()).toBeNull();
    expect(el().querySelector('app-assistant-panel .mic-hint')?.textContent?.trim()).toBe(
      'Microphone access was refused. You can type instead.',
    );
  });

  it('interim and transcript fill the text box; typed text is kept before them', () => {
    create();
    emit('interim', { text: 'ده' });
    expect(box().value).toBe('ده');
    emit('interim', { text: 'ده أحمد' });
    expect(box().value).toBe('ده أحمد');
    emit('transcript', { text: 'ده أحمد سمير' });
    expect(box().value).toBe('ده أحمد سمير');
    expect(assistant.draft).not.toHaveBeenCalled();

    type('Name:');
    emit('interim', { text: 'Ahmed' });
    expect(box().value).toBe('Name: Ahmed');
    emit('transcript', { text: 'Ahmed Samir' });
    expect(box().value).toBe('Name: Ahmed Samir');
  });

  it('server mode: an audio event is transcribed into the text box', () => {
    assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'server', language: null, max_seconds: 59 } });
    assistant.transcribe.and.returnValue(of({ text: 'ده أحمد سمير', budget: BUDGET }));
    create();
    expect(mic()?.getAttribute('mode')).toBe('server');
    expect(mic()?.hasAttribute('language')).toBeFalse();
    const blob = new Blob(['x'], { type: 'audio/webm' });

    emit('audio', { blob, mimeType: 'audio/webm', seconds: 3 });

    expect(assistant.transcribe).toHaveBeenCalledOnceWith(blob);
    expect(box().value).toBe('ده أحمد سمير');
    expect(assistant.draft).not.toHaveBeenCalled();
  });

  it('server mode: a failed transcription says why and keeps the box', () => {
    assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'server', language: null, max_seconds: 59 } });
    assistant.transcribe.and.returnValue(throwError(() => new ApiError('audio_too_long', 'long', 413)));
    create();
    type('Name:');

    emit('audio', { blob: new Blob(['x']), mimeType: 'audio/webm', seconds: 70 });

    expect(panelAlert()).toBe('That recording is too long. Try a shorter one.');
    expect(box().value).toBe('Name:');
  });

  it('keeps the last 10 turns and the declined set across sends', () => {
    let n = 0;
    assistant.draft.and.callFake(() => {
      n += 1;
      const declined = n === 1 ? ['phone', 'not-declinable'] : n === 2 ? ['skills', 'phone'] : ['skills'];
      return of(reply({ reply: `reply ${n}`, declined }));
    });
    create();

    type('turn 1');
    send();
    type('turn 2');
    send();
    expect(lastRequest().history).toEqual([{ utterance: 'turn 1', reply: 'reply 1' }]);
    expect(lastRequest().declined).toEqual(['phone']);

    for (let i = 3; i <= 12; i++) {
      type(`turn ${i}`);
      send();
    }

    const request = lastRequest();
    expect(request.history.length).toBe(10);
    expect(request.history[0]).toEqual({ utterance: 'turn 2', reply: 'reply 2' });
    expect(request.history[9]).toEqual({ utterance: 'turn 11', reply: 'reply 11' });
    expect(request.declined).toEqual(['skills']);
  });

  it('Send is disabled for an empty box and while busy', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    expect(sendButton().disabled).toBeTrue();
    type('   ');
    expect(sendButton().disabled).toBeTrue();

    type('Sara');
    expect(sendButton().disabled).toBeFalse();
    send();

    expect(sendButton().disabled).toBeTrue();
    expect(sendButton().getAttribute('aria-busy')).toBe('true');
    expect(sendButton().textContent?.trim()).toBe('Sending…');
    const name = el().querySelector('[formcontrolname="nameLatin"]') as HTMLInputElement;
    expect(name.disabled).toBeFalse();
    send();
    expect(assistant.draft).toHaveBeenCalledTimes(1);

    pending.next(reply({ reply: 'Got it.' }));
    pending.complete();
    fixture.detectChanges();
    expect(replyRegion().textContent?.trim()).toBe('Got it.');
    type('more');
    expect(sendButton().disabled).toBeFalse();
  });

  it('Send is disabled with a notice while the form is locked to a failed create', async () => {
    submitter.and.returnValue(throwError(() => new ApiError('network_error', 'offline', 0)));
    create();
    setField('nameLatin', 'Sara');
    (el().querySelector('mat-radio-button[value="weak"] input') as HTMLInputElement).click();
    el().querySelector('form')?.dispatchEvent(new Event('submit'));
    await fixture.whenStable();
    fixture.detectChanges();
    expect(form().assistantBlocked()).toBeTrue();

    type('She works at Vodafone');

    expect(sendButton().disabled).toBeTrue();
    expect(el().querySelector('app-assistant-panel .blocked')?.textContent?.trim()).toBe(
      'The form is waiting for you to press Try again or Start over.',
    );
  });

  it('a reply the form refused is not shown and not kept in the history', () => {
    assistant.draft.and.returnValue(of(reply({ changes: { city: 'Cairo' }, reply: 'Which city?' })));
    create();
    const apply = spyOn(form(), 'applyAssistantChanges').and.returnValue(false);
    type('He lives in Cairo');

    send();

    expect(apply).toHaveBeenCalledTimes(1);
    expect(replyRegion().textContent?.trim()).toBe('');
    expect(panelAlert()).toBe('Nothing was changed: the form is waiting for you to press Try again or Start over.');
    expect(box().value).toBe('He lives in Cairo');

    apply.and.callThrough();
    send();
    expect(lastRequest().history).toEqual([]);
  });

  it('never sends by itself when speech ends', () => {
    assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'server', language: null, max_seconds: 59 } });
    assistant.transcribe.and.returnValue(of({ text: 'Sara', budget: BUDGET }));
    create();
    emit('transcript', { text: 'Sara Ali' });
    emit('audio', { blob: new Blob(['x']), mimeType: 'audio/webm', seconds: 1 });

    expect(assistant.draft).not.toHaveBeenCalled();
  });

  it('typing while listening keeps the edit and adds only words heard after it', () => {
    create();
    emit('interim', { text: 'ده أحمد' });
    expect(box().value).toBe('ده أحمد');

    type('ده أحمد،');
    emit('interim', { text: 'ده أحمد سمير' });
    expect(box().value).toBe('ده أحمد، سمير');

    emit('transcript', { text: 'ده أحمد سمير مهندس' });
    expect(box().value).toBe('ده أحمد، سمير مهندس');

    type('Name: ده أحمد، سمير مهندس');
    emit('interim', { text: 'في فودافون' });
    expect(box().value).toBe('Name: ده أحمد، سمير مهندس في فودافون');
  });

  it('Send is disabled while the mic is listening or recording, and while words are still coming', async () => {
    create();
    type('Sara');
    expect(sendButton().disabled).toBeFalse();

    await micState('listening');
    expect(sendButton().disabled).toBeTrue();
    emit('interim', { text: 'Ali' });
    expect(sendButton().disabled).toBeTrue();
    emit('transcript', { text: 'Ali' });
    await micState('idle');
    expect(box().value).toBe('Sara Ali');
    expect(sendButton().disabled).toBeFalse();

    await micState('recording');
    expect(sendButton().disabled).toBeTrue();
    await micState('idle');
    expect(sendButton().disabled).toBeFalse();
  });

  it('a stretch of listening that ends without a final text ends the live text', async () => {
    create();
    await micState('listening');
    emit('interim', { text: 'Sara' });
    await micState('idle');
    expect(sendButton().disabled).toBeFalse();

    type('Omar');
    emit('interim', { text: 'Ali' });
    expect(box().value).toBe('Omar Ali');
  });

  it('on success only the sent words leave the box; words added meanwhile stay', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    type('Sara');
    send();

    type('Sara works at Vodafone');
    pending.next(reply());
    fixture.detectChanges();

    expect(lastRequest().utterance).toBe('Sara');
    expect(box().value).toBe('works at Vodafone');
  });

  it('on success a box edited into something else is left alone', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    type('Sara');
    send();

    type('Omar');
    pending.next(reply());
    fixture.detectChanges();

    expect(box().value).toBe('Omar');
  });

  it('speech that starts during a request is not brought back after the sent words leave', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    type('Sara');
    send();

    emit('interim', { text: 'Omar' });
    expect(box().value).toBe('Sara Omar');
    pending.next(reply());
    fixture.detectChanges();
    expect(box().value).toBe('Omar');

    emit('interim', { text: 'Omar Ali' });
    expect(box().value).toBe('Omar Ali');
    emit('transcript', { text: 'Omar Ali' });
    expect(box().value).toBe('Omar Ali');
  });

  it('server mode: overlapping transcriptions keep Send busy until both are back', () => {
    assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'server', language: null, max_seconds: 59 } });
    const first = new Subject<TranscribeResponse>();
    const second = new Subject<TranscribeResponse>();
    assistant.transcribe.and.returnValues(first, second);
    create();
    type('Name:');

    emit('audio', { blob: new Blob(['1']), mimeType: 'audio/webm', seconds: 1 });
    emit('audio', { blob: new Blob(['2']), mimeType: 'audio/webm', seconds: 1 });
    first.next({ text: 'Sara', budget: BUDGET });
    fixture.detectChanges();

    expect(box().value).toBe('Name: Sara');
    expect(sendButton().disabled).toBeTrue();
    expect(sendButton().textContent?.trim()).toBe('Transcribing…');

    second.next({ text: 'Ali', budget: BUDGET });
    fixture.detectChanges();
    expect(box().value).toBe('Name: Sara Ali');
    expect(sendButton().disabled).toBeFalse();
  });

  it('no Try again notice during a normal save', () => {
    const saving = new Subject<unknown>();
    submitter.and.returnValue(saving);
    create();
    setField('nameLatin', 'Sara');
    (el().querySelector('mat-radio-button[value="weak"] input') as HTMLInputElement).click();
    el().querySelector('form')?.dispatchEvent(new Event('submit'));
    fixture.detectChanges();
    type('more');

    expect(form().assistantBlocked()).toBeTrue();
    expect(sendButton().disabled).toBeTrue();
    expect(el().querySelector('app-assistant-panel .blocked')).toBeNull();
  });

  it('discarding the draft starts a new conversation', () => {
    TestBed.inject(DraftStore).save('add-person', { nameLatin: 'Sara Draft', strength: 'strong' });
    assistant.draft.and.returnValue(of(reply({ reply: 'Noted.', declined: ['phone'] })));
    create();
    type('turn 1');
    send();
    expect(replyRegion().textContent?.trim()).toBe('Noted.');

    (el().querySelector('button.discard') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(replyRegion().textContent?.trim()).toBe('');

    type('turn 2');
    send();
    expect(lastRequest().history).toEqual([]);
    expect(lastRequest().declined).toEqual([]);
  });

  it('an answer that arrives after the form was reset is dropped', () => {
    TestBed.inject(DraftStore).save('add-person', { nameLatin: 'Sara Draft', strength: 'strong' });
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    type('She lives in Cairo');
    send();

    (el().querySelector('button.discard') as HTMLButtonElement).click();
    fixture.detectChanges();
    pending.next(reply({ changes: { city: 'Cairo' }, reply: 'Noted.' }));
    fixture.detectChanges();

    expect(form().assistantValue().city).toBe('');
    expect(replyRegion().textContent?.trim()).toBe('');
    expect(box().value).toBe('She lives in Cairo');
  });

  it('a blank reply changes the form but is not kept in the history', () => {
    let n = 0;
    assistant.draft.and.callFake(() => {
      n += 1;
      return of(n === 1 ? reply({ changes: { city: 'Cairo' }, reply: '  ' }) : reply({ reply: 'Noted.' }));
    });
    create();

    type('um, Cairo');
    send();
    expect(form().assistantValue().city).toBe('Cairo');
    expect(replyRegion().textContent?.trim()).toBe('');
    expect(box().value).toBe('');

    type('Sara');
    send();
    expect(lastRequest().history).toEqual([]);

    type('more');
    send();
    expect(lastRequest().history).toEqual([{ utterance: 'Sara', reply: 'Noted.' }]);
  });

  it('applies the answer against the form as it was sent', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    setField('city', 'Giza');
    const sent = form().assistantValue();
    const apply = spyOn(form(), 'applyAssistantChanges').and.callThrough();
    type('Sara');
    send();

    setField('city', 'Cairo');
    pending.next(reply({ changes: { nameLatin: 'Sara' } }));
    fixture.detectChanges();

    expect(apply).toHaveBeenCalledOnceWith({ nameLatin: 'Sara' }, [], sent, 'add');
  });

  it('edits made while a request runs win over its answer; untouched fields still apply', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    type('Sara Ali works at Vodafone, she knows Go, email sara@vodafone.com');
    send();

    // The admin keeps typing while the assistant thinks: an email in the contact row, a skill
    // chip, and the organization.
    const contact = el().querySelector('fieldset.contacts input.contact-value') as HTMLInputElement;
    contact.value = 'sara@example.com';
    contact.dispatchEvent(new Event('input'));
    form()['form'].controls.skills.setValue([{ label: 'Rust', category: 'technical', level: null }]);
    setField('organization', 'Orange');
    fixture.detectChanges();

    pending.next(
      reply({
        changes: {
          nameLatin: 'Sara Ali',
          organization: 'Vodafone',
          skills: [{ label: 'Go', category: 'technical', level: null }],
          contacts: [{ kind: 'email', value: 'sara@vodafone.com' }],
        },
        new_skills: ['Go'],
      }),
    );
    fixture.detectChanges();

    const value = form().assistantValue();
    expect(value.nameLatin).toBe('Sara Ali');
    expect(value.organization).toBe('Orange');
    expect(value.skills).toEqual([{ label: 'Rust', category: 'technical', level: null }]);
    expect(value.contacts).toEqual([{ kind: 'whatsapp', value: 'sara@example.com' }]);
    expect([...form().assistantMarked()]).toEqual(['nameLatin']);
    expect(el().querySelector('app-tag-input .chip-new')).toBeNull();
  });

  it('a strength answered for the admin is not applied after Connected to changes meanwhile', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    type('Sara, a close friend from college');
    send();
    expect(lastRequest().form.connectedToAdmin).toBeTrue();

    form()['form'].controls.connectTo.setValue({ id: 'p-1', name: 'Ali' });
    pending.next(
      reply({ changes: { nameLatin: 'Sara', strength: 'strong', connectionNote: 'college friend' } }),
    );
    fixture.detectChanges();

    const value = form().assistantValue();
    expect(value.nameLatin).toBe('Sara');
    expect(value.strength).toBeNull();
    expect(value.connectionNote).toBe('');
    expect([...form().assistantMarked()]).toEqual(['nameLatin']);
  });

  it('on success a correction of the sent words is left alone', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.returnValue(pending);
    create();
    type('Sara');
    send();

    type('Sarah');
    pending.next(reply());
    fixture.detectChanges();

    expect(box().value).toBe('Sarah');
  });

  it('on success the sent words leave the box with only trailing space after them, or a separator', () => {
    const pending = new Subject<PersonDraftResponse>();
    assistant.draft.and.callFake(() => pending);
    create();
    type('Sara');
    send();
    type('Sara  ');
    pending.next(reply());
    fixture.detectChanges();
    expect(box().value).toBe('');

    type('Omar ');
    send();
    type('Omar and more');
    pending.next(reply());
    fixture.detectChanges();
    expect(box().value).toBe('and more');
  });

  it('keeps a 500-character reply whole, even when it ends in an emoji', () => {
    const long = 'a'.repeat(499) + '😀';
    let n = 0;
    assistant.draft.and.callFake(() => of(reply({ reply: (n += 1) === 1 ? long : 'Noted.' })));
    create();
    type('turn 1');
    send();
    expect(replyRegion().textContent).toBe(long);

    type('turn 2');
    send();

    const kept = lastRequest().history[0].reply;
    expect(kept).toBe(long);
    expect(wellFormed(kept)).toBeTrue();
  });

  it('cuts a too-long utterance at a whole character', () => {
    create();
    type('a'.repeat(1999) + '😀😀');

    send();

    const { utterance } = lastRequest();
    expect(wellFormed(utterance)).toBeTrue();
    expect(Array.from(utterance).length).toBe(2000);
    expect(utterance.endsWith('😀')).toBeTrue();
  });

  it('server mode: transcriptions enter the box in recording order, whichever comes back first', () => {
    assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'server', language: null, max_seconds: 59 } });
    const first = new Subject<TranscribeResponse>();
    const second = new Subject<TranscribeResponse>();
    assistant.transcribe.and.returnValues(first, second);
    create();

    emit('audio', { blob: new Blob(['1']), mimeType: 'audio/webm', seconds: 1 });
    emit('audio', { blob: new Blob(['2']), mimeType: 'audio/webm', seconds: 1 });
    second.next({ text: 'Actually, Cairo', budget: BUDGET });
    fixture.detectChanges();
    expect(box().value).toBe('');

    first.next({ text: 'She lives in Giza', budget: BUDGET });
    fixture.detectChanges();
    expect(box().value).toBe('She lives in Giza Actually, Cairo');
    expect(sendButton().disabled).toBeFalse();
  });

  it('server mode: a failed earlier transcription lets the later ones in', () => {
    assistant.nextStatus = of({ ...AVAILABLE, speech: { mode: 'server', language: null, max_seconds: 59 } });
    const first = new Subject<TranscribeResponse>();
    const second = new Subject<TranscribeResponse>();
    const third = new Subject<TranscribeResponse>();
    assistant.transcribe.and.returnValues(first, second, third);
    create();

    emit('audio', { blob: new Blob(['1']), mimeType: 'audio/webm', seconds: 1 });
    emit('audio', { blob: new Blob(['2']), mimeType: 'audio/webm', seconds: 1 });
    emit('audio', { blob: new Blob(['3']), mimeType: 'audio/webm', seconds: 1 });
    third.next({ text: 'Cairo', budget: BUDGET });
    second.next({ text: 'Sara', budget: BUDGET });
    fixture.detectChanges();
    expect(box().value).toBe('');

    first.error(new ApiError('unsupported_audio', 'x', 415));
    fixture.detectChanges();
    expect(box().value).toBe('Sara Cairo');
    expect(panelAlert()).not.toBe('');
  });

  it('shows the rate-limit message for the API rate limit too', () => {
    assistant.draft.and.returnValue(throwError(() => new ApiError('rate_limit.exceeded', 'x', 429)));
    create();
    type('Sara');

    send();

    expect(panelAlert()).toBe('Too many requests. Wait a moment and try again.');
  });

  describe('scan card', () => {
    const frontInput = () => el().querySelector('app-assistant-panel input.scan-front') as HTMLInputElement | null;
    const backInput = () => el().querySelector('app-assistant-panel input.scan-back') as HTMLInputElement | null;
    const readButton = () => el().querySelector('app-assistant-panel button.read-card') as HTMLButtonElement | null;
    const previews = () => Array.from(el().querySelectorAll<HTMLImageElement>('app-assistant-panel .scan-preview img'));

    async function choose(input: HTMLInputElement, file: File, shown = 1): Promise<void> {
      const files = new DataTransfer();
      files.items.add(file);
      input.files = files.files;
      input.dispatchEvent(new Event('change'));
      // The photo is decoded and re-encoded off the main thread: wait until the panel has shown it
      // (or its refusal).
      for (let i = 0; i < 200 && previews().length < shown && !panelAlert(); i++) {
        await new Promise((resolve) => setTimeout(resolve, 10));
        fixture.detectChanges();
      }
    }

    async function scanned(): Promise<void> {
      await choose(frontInput()!, await photo());
    }

    function read(): void {
      readButton()!.click();
      fixture.detectChanges();
    }

    it('offers a camera button next to the mic, wrapping a keyboard-reachable file input', () => {
      create();

      const input = frontInput()!;
      expect(input.type).toBe('file');
      expect(input.accept).toBe('image/*');
      expect(input.getAttribute('capture')).toBe('environment');
      const button = input.closest('label')!;
      expect(button.textContent).toContain('Scan card');
      expect(el().querySelector('app-assistant-panel .controls')!.contains(button)).toBeTrue();
      expect(input.hidden).toBeFalse();
    });

    it('is not offered when the assistant is not available', () => {
      assistant.nextStatus = of({ available: false, reason: 'not_configured' });
      create();

      expect(frontInput()).toBeNull();
    });

    it('is not offered when card storage is not set up; voice add still is', () => {
      assistant.nextStatus = of({ ...AVAILABLE, cards: false });
      create();

      expect(frontInput()).toBeNull();
      expect(el().querySelector('app-assistant-panel textarea')).not.toBeNull();
    });

    it('shows a preview of the chosen photo, with an x and "Add the back"', async () => {
      create();

      await scanned();

      expect(previews().length).toBe(1);
      expect(previews()[0].src).toMatch(/^data:image\/jpeg/);
      expect(el().querySelector('app-assistant-panel .scan-preview button.remove')).not.toBeNull();
      expect(el().textContent).toContain('Add the back');
      expect(readButton()!.textContent).toContain('Read card');
      expect(readButton()!.disabled).toBeFalse();
    });

    it('Read card sends the photos as an add-mode turn; the changes apply with marks', async () => {
      assistant.scanCard.and.returnValue(
        of({
          ...reply({
            changes: { nameLatin: 'Ahmed Samir', organization: 'Vodafone', strength: 'just_met' },
            reply: 'Read the card. Is he a friend?',
            declined: ['phone'],
          }),
          card_upload_id: 'up-1',
        }),
      );
      create();
      setField('city', 'Cairo');
      await scanned();

      read();

      expect(assistant.scanCard).toHaveBeenCalledTimes(1);
      const [request, front, back, thumb] = assistant.scanCard.calls.mostRecent().args;
      expect(request.mode).toBe('add');
      expect(request.form.city).toBe('Cairo');
      expect(request.form.connectedToAdmin).toBeTrue();
      expect(request.history).toEqual([]);
      expect(request.declined).toEqual([]);
      expect(front.type).toBe('image/jpeg');
      expect(back).toBeNull();
      expect(thumb.type).toBe('image/jpeg');
      expect(assistant.draft).not.toHaveBeenCalled();

      const value = form().assistantValue();
      expect(value.nameLatin).toBe('Ahmed Samir');
      expect(value.organization).toBe('Vodafone');
      expect(value.strength).toBe('just_met');
      expect(value.city).toBe('Cairo');
      expect(form().assistantMarked().has('organization')).toBeTrue();
      expect(form().assistantMarked().has('strength')).toBeTrue();
      expect(replyRegion().textContent?.trim()).toBe('Read the card. Is he a friend?');
      // The photos are done with, and the id is kept for Save.
      expect(previews().length).toBe(0);
      expect(readButton()).toBeNull();
      expect(form().cardUploads()).toEqual(['up-1']);
    });

    it('a back still being prepared when the front is taken away is dropped, not kept for the next front', async () => {
      create();
      await scanned();

      const files = new DataTransfer();
      files.items.add(await photo('back.png'));
      backInput()!.files = files.files;
      backInput()!.dispatchEvent(new Event('change'));
      (el().querySelector('app-assistant-panel .scan-preview button.remove') as HTMLButtonElement).click();
      fixture.detectChanges();
      // The scan button stays disabled until the back's preparation has finished.
      expect(frontInput()!.disabled).toBeTrue();
      for (let i = 0; i < 200 && frontInput()!.disabled; i++) {
        await new Promise((resolve) => setTimeout(resolve, 10));
        fixture.detectChanges();
      }
      expect(previews().length).toBe(0);

      await scanned();
      expect(previews().length).toBe(1);
      read();
      expect(assistant.scanCard.calls.mostRecent().args[2]).toBeNull();
    });

    it('names each x by its side, so a screen reader can tell them apart', async () => {
      create();
      await scanned();
      await choose(backInput()!, await photo('back.png'), 2);

      const labels = [...el().querySelectorAll('app-assistant-panel .scan-preview button.remove')].map((b) =>
        b.getAttribute('aria-label'),
      );
      expect(labels).toEqual(['Remove front photo', 'Remove back photo']);

      TestBed.inject(LocaleService).setLocale('ar');
      fixture.detectChanges();
      const arabic = [...el().querySelectorAll('app-assistant-panel .scan-preview button.remove')].map((b) =>
        b.getAttribute('aria-label'),
      );
      expect(arabic).toEqual(['احذف صورة الوش', 'احذف صورة الضهر']);
    });

    it('sends the back too once added, and an x takes a photo away', async () => {
      create();
      await scanned();

      expect(backInput()).not.toBeNull();
      await choose(backInput()!, await photo('back.png'), 2);
      expect(previews().length).toBe(2);
      expect(backInput()).toBeNull();

      (el().querySelectorAll('app-assistant-panel .scan-preview button.remove')[1] as HTMLButtonElement).click();
      fixture.detectChanges();
      expect(previews().length).toBe(1);
      expect(backInput()).not.toBeNull();

      await choose(backInput()!, await photo('back.png'), 2);
      read();
      const back = assistant.scanCard.calls.mostRecent().args[2];
      expect(back).not.toBeNull();
      expect(back!.type).toBe('image/jpeg');
    });

    it('removing the front leaves the back as the front', async () => {
      create();
      await scanned();
      await choose(backInput()!, await photo('back.png'), 2);
      const backSrc = previews()[1].src;

      (el().querySelector('app-assistant-panel .scan-preview button.remove') as HTMLButtonElement).click();
      fixture.detectChanges();

      expect(previews().length).toBe(1);
      expect(previews()[0].src).toBe(backSrc);
      expect(backInput()).not.toBeNull();
    });

    it('a photo the browser cannot read says so and sends nothing', async () => {
      create();

      await choose(frontInput()!, new File(['not a picture'], 'card.heic', { type: 'image/heic' }));

      expect(panelAlert()).toBe("This photo format isn't supported");
      expect(previews().length).toBe(0);
      expect(readButton()).toBeNull();
      expect(assistant.scanCard).not.toHaveBeenCalled();
      expect(assistant.draft).not.toHaveBeenCalled();
    });

    it('is busy while reading: Send and Read card are disabled', async () => {
      const pending = new Subject<CardDraftResponse>();
      assistant.scanCard.and.returnValue(pending);
      create();
      type('Sara');
      await scanned();

      read();

      expect(readButton()!.disabled).toBeTrue();
      expect(sendButton().disabled).toBeTrue();
      expect(sendButton().getAttribute('aria-busy')).toBe('true');

      pending.next({ ...reply(), card_upload_id: 'up-1' });
      fixture.detectChanges();
      expect(sendButton().disabled).toBeFalse();
    });

    it('a failed read says why and keeps the photos to try again', async () => {
      assistant.scanCard.and.returnValue(throwError(() => new ApiError('cards_unavailable', 'x', 503)));
      create();
      await scanned();

      read();

      expect(panelAlert()).toBe("Card scanning isn't available right now.");
      expect(previews().length).toBe(1);
      expect(form().cardUploads()).toEqual([]);
      expect(readButton()!.disabled).toBeFalse();
    });

    it('shows a message for each card error code', async () => {
      const cases: [string, string][] = [
        ['image_too_large', 'That card photo is too large. Take it again.'],
        ['request_too_large', 'That card photo is too large. Take it again.'],
        ['unsupported_image', "This photo format isn't supported"],
        ['cards_not_configured', "Card scanning isn't available right now."],
        ['assistant_budget_exhausted', "The assistant has reached this month's limit. You can still fill the form by hand."],
      ];
      create();
      await scanned();
      for (const [code, message] of cases) {
        assistant.scanCard.and.returnValue(throwError(() => new ApiError(code, 'x', 500)));
        read();
        expect(panelAlert()).withContext(code).toBe(message);
      }
    });

    it('a voice or typed Send after a scan carries the [card] turn and what was declined', async () => {
      assistant.scanCard.and.returnValue(
        of({ ...reply({ reply: 'Read the card.', declined: ['phone'] }), card_upload_id: 'up-1' }),
      );
      create();
      await scanned();
      read();

      type('He is a friend');
      send();
      expect(lastRequest().history).toEqual([{ utterance: '[card]', reply: 'Read the card.' }]);
      expect(lastRequest().declined).toEqual(['phone']);

      emit('transcript', { text: 'and he lives in Giza' });
      send();
      expect(lastRequest().history).toEqual([
        { utterance: '[card]', reply: 'Read the card.' },
        { utterance: 'He is a friend', reply: 'Noted.' },
      ]);
    });

    it('a scan after a conversation sends the turns so far', async () => {
      create();
      type('Sara');
      send();

      await scanned();
      read();

      expect(assistant.scanCard.calls.mostRecent().args[0].history).toEqual([{ utterance: 'Sara', reply: 'Noted.' }]);
    });

    it('keeps the id of every card read, and forgets them when the form is discarded', async () => {
      TestBed.inject(DraftStore).save('add-person', { nameLatin: 'Sara Draft', strength: 'strong' });
      assistant.scanCard.and.returnValues(
        of({ ...reply(), card_upload_id: 'up-1' }),
        of({ ...reply(), card_upload_id: 'up-2' }),
      );
      create();
      await scanned();
      read();
      await scanned();
      read();
      expect(form().cardUploads()).toEqual(['up-1', 'up-2']);

      (el().querySelector('button.discard') as HTMLButtonElement).click();
      fixture.detectChanges();

      expect(form().cardUploads()).toEqual([]);
    });

    it('Clear all, once confirmed after a card read, leaves no Clear all on the empty form', async () => {
      assistant.scanCard.and.returnValue(of({ ...reply(), card_upload_id: 'up-1' }));
      create();
      await scanned();
      read();
      fixture.detectChanges();

      (el().querySelector('button.clear-all') as HTMLButtonElement).click();
      fixture.detectChanges();
      await fixture.whenStable();
      (document.querySelector('.dialog-confirm') as HTMLButtonElement).click();
      for (let i = 0; i < 50 && document.querySelector('mat-dialog-container'); i++) {
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      await fixture.whenStable();
      fixture.detectChanges();

      expect(form().cardUploads()).toEqual([]);
      expect(el().querySelector('button.clear-all')).toBeNull();
    });

    it('an answer that arrives after the form was reset is dropped, with its upload', async () => {
      TestBed.inject(DraftStore).save('add-person', { nameLatin: 'Sara Draft', strength: 'strong' });
      const pending = new Subject<CardDraftResponse>();
      assistant.scanCard.and.returnValue(pending);
      create();
      await scanned();
      read();

      (el().querySelector('button.discard') as HTMLButtonElement).click();
      fixture.detectChanges();
      pending.next({ ...reply({ changes: { organization: 'Vodafone' } }), card_upload_id: 'up-9' });
      fixture.detectChanges();

      expect(form().assistantValue().organization).toBe('');
      expect(form().cardUploads()).toEqual([]);
    });

    it('Read card is disabled while the form is locked to a failed create', async () => {
      create();
      await scanned();
      submitter.and.returnValue(throwError(() => new ApiError('network_error', 'x', 0)));
      setField('nameLatin', 'Sara');
      (el().querySelector('mat-radio-button[value="weak"] input') as HTMLInputElement).click();
      el().querySelector('form')?.dispatchEvent(new Event('submit'));
      await fixture.whenStable();
      fixture.detectChanges();

      expect(form().assistantBlocked()).toBeTrue();
      expect(readButton()!.disabled).toBeTrue();
    });

    describe('scan only (Edit person)', () => {
      const EXISTING: Partial<PersonFormValue> = {
        nameLatin: 'Omar Said',
        organization: 'Acme',
        contacts: [{ kind: 'phone', value: '01012345678' }],
      };

      function createScanOnly(): void {
        create({ mode: 'edit', draftKey: 'edit-person:p-7', initial: EXISTING, assistantScanOnly: true });
      }

      it('shows the camera button without a text box, mic, language switch or Send', () => {
        createScanOnly();

        expect(panel()).not.toBeNull();
        expect(frontInput()).not.toBeNull();
        expect(box()).toBeNull();
        expect(el().querySelector('app-assistant-panel label.box-label')).toBeNull();
        expect(mic()).toBeNull();
        expect(el().querySelector('app-assistant-panel .speech-language')).toBeNull();
        expect(sendButton()).toBeNull();
      });

      it('reads the card as an update-mode turn: a new phone is added, the old one kept, strength left alone', async () => {
        assistant.scanCard.and.returnValue(
          of({
            ...reply({
              changes: {
                contacts: [{ kind: 'phone', value: '01198765432' }],
                organization: 'Vodafone',
                strength: 'strong',
              },
              reply: 'Updated from the card.',
            }),
            card_upload_id: 'up-5',
          }),
        );
        createScanOnly();
        await scanned();

        read();

        const [request] = assistant.scanCard.calls.mostRecent().args;
        expect(request.mode).toBe('update');
        expect(request.form.organization).toBe('Acme');
        const value = form().assistantValue();
        expect(value.contacts).toEqual([
          { kind: 'phone', value: '01012345678' },
          { kind: 'phone', value: '01198765432' },
        ]);
        expect(value.organization).toBe('Vodafone');
        expect(value.strength).toBeNull();
        expect(form().assistantMarked().has('organization')).toBeTrue();
        expect(replyRegion().textContent?.trim()).toBe('Updated from the card.');
        expect(form().cardUploads()).toEqual(['up-5']);
      });

      it('is not shown on Edit person unless scan only is asked for', () => {
        create({ mode: 'edit', draftKey: 'edit-person:p-7', initial: EXISTING });

        expect(el().querySelector('app-assistant-panel')).toBeNull();
      });
    });
  });
});
