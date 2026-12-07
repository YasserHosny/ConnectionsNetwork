import '@assistant-gateway/voice-capture';
import {
  CUSTOM_ELEMENTS_SCHEMA,
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  OnInit,
  computed,
  effect,
  inject,
  input,
  signal,
  untracked,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { TranslatePipe } from '@ngx-translate/core';
import { catchError, of } from 'rxjs';

import { toApiError } from '../../../core/api.client';
import { CardPhotoError, type PreparedCardPhoto, prepareCardPhoto } from '../cards/card-image';
import type { PersonFormValue } from '../person-form.model';
import {
  type AssistantFormHost,
  type AssistantMode,
  type AssistantSpeech,
  type AssistantStatus,
  type AssistantTurn,
  type Budget,
  type CardDraftRequest,
  type CardDraftResponse,
  DECLINABLE_FIELDS,
  type DeclinableField,
  type PersonDraftRequest,
  type PersonDraftResponse,
  toAssistantForm,
} from './assistant.model';
import { AssistantService } from './assistant.service';

/** The API's limits on what one turn may carry (the reply arrives within its own limit). */
const MAX_UTTERANCE = 2000;
const MAX_TURNS = 10;
/** The gateway's 60 s audio limit, less one (its length check rounds up). */
const DEFAULT_MAX_SECONDS = 59;
/** When the status leaves out how speech is captured: the browser's recogniser. */
const DEFAULT_SPEECH: AssistantSpeech = { mode: 'browser', language: null, max_seconds: DEFAULT_MAX_SECONDS };

/**
 * Browser speech hears one language at a time, so the admin picks it next to the mic. Arabic is the
 * status's language when that is an Arabic locale (the gateway's config), else ar-EG; English is
 * fixed. The choice stays on this device.
 */
type SpeechLanguage = 'ar' | 'en';
const ARABIC_SPEECH = 'ar-EG';
const ENGLISH_SPEECH = 'en-US';
const SPEECH_LANGUAGE_KEY = 'assistant.speechLanguage';

function arabicSpeech(configured: string | null | undefined): string {
  return configured && /^ar(-|$)/i.test(configured) ? configured : ARABIC_SPEECH;
}

function storedSpeechLanguage(): SpeechLanguage {
  try {
    return localStorage.getItem(SPEECH_LANGUAGE_KEY) === 'en' ? 'en' : 'ar';
  } catch {
    return 'ar'; // storage blocked: Arabic, as the default
  }
}

/** The message for each error code the assistant routes answer with (literal keys for check-i18n-keys). */
const ERROR_KEYS: Readonly<Record<string, string>> = {
  assistant_budget_exhausted: 'person.assistant.errors.budgetExhausted',
  assistant_unavailable: 'person.assistant.errors.unavailable',
  assistant_failed: 'person.assistant.errors.failed',
  assistant_rate_limited: 'person.assistant.errors.rateLimited',
  'rate_limit.exceeded': 'person.assistant.errors.rateLimited',
  assistant_not_configured: 'person.assistant.errors.notConfigured',
  assistant_input_too_large: 'person.assistant.errors.inputTooLarge',
  audio_too_long: 'person.assistant.errors.audioTooLong',
  audio_too_large: 'person.assistant.errors.audioTooLarge',
  unsupported_audio: 'person.assistant.errors.unsupportedAudio',
  image_too_large: 'person.assistant.errors.cardTooLarge',
  request_too_large: 'person.assistant.errors.cardTooLarge',
  unsupported_image: 'person.assistant.scan.unsupported',
  cards_not_configured: 'person.assistant.errors.cardsUnavailable',
  cards_unavailable: 'person.assistant.errors.cardsUnavailable',
};
const CARD_TOO_LARGE_KEY = 'person.assistant.errors.cardTooLarge';
const PHOTO_UNSUPPORTED_KEY = 'person.assistant.scan.unsupported';
/** What a card read is called in the history sent back with later turns. */
const CARD_TURN = '[card]';
const GENERIC_ERROR_KEY = 'person.assistant.errors.generic';
const NOT_APPLIED_KEY = 'person.assistant.notApplied';

const isDeclinable = (field: string): field is DeclinableField =>
  (DECLINABLE_FIELDS as readonly string[]).includes(field);

/**
 * `text` cut to `max` characters as the API counts them (code points), never inside one: half an
 * emoji is a lone surrogate, which the API rejects.
 */
function cut(text: string, max: number): string {
  const chars = Array.from(text);
  return chars.length > max ? chars.slice(0, max).join('') : text;
}

/** `base` then `text`, with one space between: what was typed before speaking is kept. */
function joinText(base: string, text: string): string {
  const kept = base.trimEnd();
  return cut(kept ? `${kept} ${text}` : text, MAX_UTTERANCE);
}

/** `base` then `part` as is (it carries its own leading space), never two spaces at the seam. */
function appendText(base: string, part: string): string {
  const joined = base === '' || /\s$/.test(base) ? base + part.trimStart() : base + part;
  return cut(joined, MAX_UTTERANCE);
}

function commonPrefixLength(a: string, b: string): number {
  let i = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i++;
  return i;
}

/**
 * `text` without the `sent` words it starts with: '' when it is just them, the rest when they are
 * followed by a space or line break. Null otherwise: a box edited into something else (a
 * correction such as "Sara" to "Sarah") is not the sent words plus more.
 */
function withoutSent(text: string, sent: string): string | null {
  const words = sent.trimEnd();
  if (text.trimEnd() === words) return '';
  if (!text.startsWith(words)) return null;
  const rest = text.slice(words.length);
  return /^\s/.test(rest) ? rest.trimStart() : null;
}

/**
 * One stretch of browser speech. The widget's text is cumulative (all heard so far), so the box is
 * `base` plus the spoken text. `consumed` is spoken text already part of `base`: when the admin
 * edits the box mid-speech, the edit becomes the base and only words heard after it are added.
 */
interface SpeechSession {
  base: string;
  consumed: string;
  last: string;
}

/**
 * The voice-add assistant on Add person (spec 8.1). The admin speaks or types into the box and
 * presses Send (never sent by itself, so a misheard sentence can be fixed first); the reply shows
 * under the box and the changes go into the form, which marks them. A failed turn leaves the form
 * untouched and the words in the box, and says why.
 *
 * It renders nothing until `status` says the assistant is available. The conversation (the last
 * turns and what the admin declined to give) lives here only: a new panel starts a new one.
 *
 * `scanOnly` (Edit person) keeps only the card controls: no text box, no mic, no language switch,
 * no Send. Its card reads are update-mode turns for the person as they are. The card controls
 * show only when `status.cards` says card storage is set up; a scan-only panel without them
 * renders nothing.
 */
@Component({
  selector: 'app-assistant-panel',
  imports: [MatButtonModule, TranslatePipe],
  schemas: [CUSTOM_ELEMENTS_SCHEMA],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if ((!scanOnly() || cardsOn()) && status()?.speech; as speech) {
      <section class="assistant" [attr.aria-label]="'person.assistant.title' | translate">
        @if (budget()?.warning) {
          <p class="budget">{{ 'person.assistant.budgetWarning' | translate: budgetParams() }}</p>
        }
        @if (!scanOnly()) {
          <label class="box-label" [for]="boxId">{{ 'person.assistant.boxLabel' | translate }}</label>
          <textarea
            [id]="boxId"
            dir="auto"
            rows="3"
            maxlength="2000"
            [value]="text()"
            (input)="onTyped($event)"
          ></textarea>
        }
        <div class="controls">
          @if (!scanOnly() && !micOff() && speech.mode === 'browser') {
            <div class="speech-language" role="group" [attr.aria-label]="'person.assistant.speechLanguage' | translate">
              <button
                type="button"
                lang="ar"
                [attr.aria-pressed]="speechLanguage() === 'ar'"
                [disabled]="micActive()"
                (click)="setSpeechLanguage('ar')"
              >
                عربي
              </button>
              <button
                type="button"
                lang="en"
                [attr.aria-pressed]="speechLanguage() === 'en'"
                [disabled]="micActive()"
                (click)="setSpeechLanguage('en')"
              >
                English
              </button>
            </div>
          }
          @if (!scanOnly() && !micOff()) {
            <ag-voice-capture
              [attr.mode]="speech.mode"
              [attr.language]="speech.mode === 'browser' ? browserLanguage() : speech.language"
              [attr.max-seconds]="speech.max_seconds || defaultMaxSeconds"
              [attr.label-start]="'person.assistant.micStart' | translate"
              [attr.label-stop]="'person.assistant.micStop' | translate"
              [attr.label-unavailable]="'person.assistant.micUnavailable' | translate"
              (interim)="onSpeech($event, false)"
              (transcript)="onSpeech($event, true)"
              (audio)="onAudio($event)"
              (unavailable)="onMicUnavailable($event)"
            ></ag-voice-capture>
          }
          @if (cardsOn() && !front()) {
            <label class="scan-button" [class.disabled]="!canScan()">
              <input
                type="file"
                class="scan-input scan-front"
                accept="image/*"
                capture="environment"
                [disabled]="!canScan()"
                (change)="onPhoto($event, 'front')"
              />
              <span aria-hidden="true">📷</span>
              {{ 'person.assistant.scan.button' | translate }}
            </label>
          }
          @if (!scanOnly()) {
            <button
              mat-flat-button
              type="button"
              class="send"
              [disabled]="!canSend()"
              [attr.aria-busy]="sending() || transcribing() > 0"
              (click)="send()"
            >
              {{ sendLabel() | translate }}
            </button>
          }
        </div>
        @if (cardsOn() && front(); as frontPhoto) {
          <div class="scan">
            <figure class="scan-preview">
              <img [src]="frontPhoto.preview" [alt]="'person.assistant.scan.front' | translate" />
              <button
                type="button"
                class="remove"
                [attr.aria-label]="'person.assistant.scan.removeFront' | translate"
                [disabled]="sending()"
                (click)="removePhoto('front')"
              >
                ×
              </button>
            </figure>
            @if (back(); as backPhoto) {
              <figure class="scan-preview">
                <img [src]="backPhoto.preview" [alt]="'person.assistant.scan.back' | translate" />
                <button
                  type="button"
                  class="remove"
                  [attr.aria-label]="'person.assistant.scan.removeBack' | translate"
                  [disabled]="sending()"
                  (click)="removePhoto('back')"
                >
                  ×
                </button>
              </figure>
            } @else {
              <label class="scan-button add-back" [class.disabled]="!canScan()">
                <input
                  type="file"
                  class="scan-input scan-back"
                  accept="image/*"
                  capture="environment"
                  [disabled]="!canScan()"
                  (change)="onPhoto($event, 'back')"
                />
                {{ 'person.assistant.scan.addBack' | translate }}
              </label>
            }
            <button
              mat-flat-button
              type="button"
              class="read-card"
              [disabled]="!canRead()"
              [attr.aria-busy]="sending()"
              (click)="readCard()"
            >
              {{ (sending() ? 'person.assistant.scan.reading' : 'person.assistant.scan.read') | translate }}
            </button>
          </div>
        }
        @if (micDenied()) {
          <p class="mic-hint">{{ 'person.assistant.micDenied' | translate }}</p>
        }
        @if (form().assistantLocked()) {
          <p class="blocked" role="status">{{ 'person.assistant.blocked' | translate }}</p>
        }
        @if (errorKey(); as key) {
          <p class="error" role="alert">{{ key | translate }}</p>
        }
        <p class="reply" dir="auto" aria-live="polite">{{ reply() }}</p>
      </section>
    }
  `,
  styles: `
    .assistant {
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-inline-size: 640px;
      margin-block-end: 16px;
      padding-block: 12px;
      padding-inline: 16px;
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 12px;
      background: var(--mat-sys-surface-container-low);
      color: var(--mat-sys-on-surface);
    }
    .box-label {
      font-weight: 500;
    }
    textarea {
      box-sizing: border-box;
      inline-size: 100%;
      min-block-size: 4.5em;
      padding-block: 8px;
      padding-inline: 12px;
      border: 1px solid var(--mat-sys-outline);
      border-radius: 8px;
      background: var(--mat-sys-surface);
      color: inherit;
      font: inherit;
      resize: vertical;
    }
    .speech-language {
      display: inline-flex;
      border: 1px solid var(--mat-sys-outline);
      border-radius: 999px;
      overflow: hidden;
    }
    .speech-language button {
      padding-block: 6px;
      padding-inline: 12px;
      border: 0;
      background: transparent;
      color: inherit;
      font: inherit;
      font-size: 0.875rem;
      cursor: pointer;
    }
    .speech-language button[aria-pressed='true'] {
      background: var(--mat-sys-secondary-container);
      color: var(--mat-sys-on-secondary-container);
    }
    .speech-language button:disabled {
      cursor: default;
      opacity: 0.6;
    }
    .controls {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: flex-end;
      gap: 8px;
    }
    .scan-button {
      position: relative;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding-block: 6px;
      padding-inline: 12px;
      border: 1px solid var(--mat-sys-outline);
      border-radius: 999px;
      font-size: 0.875rem;
      cursor: pointer;
    }
    .scan-button:focus-within {
      outline: 2px solid var(--mat-sys-primary);
      outline-offset: 2px;
    }
    .scan-button.disabled {
      cursor: default;
      opacity: 0.6;
    }
    /* Out of sight but still focusable and clickable through its label. */
    .scan-input {
      position: absolute;
      inline-size: 1px;
      block-size: 1px;
      opacity: 0;
      overflow: hidden;
    }
    .scan {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 12px;
    }
    .scan-preview {
      position: relative;
      margin: 0;
    }
    .scan-preview img {
      display: block;
      block-size: 64px;
      inline-size: auto;
      max-inline-size: 120px;
      object-fit: cover;
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 6px;
    }
    .scan-preview .remove {
      position: absolute;
      inset-block-start: -8px;
      inset-inline-end: -8px;
      inline-size: 24px;
      block-size: 24px;
      padding: 0;
      border: 1px solid var(--mat-sys-outline);
      border-radius: 50%;
      background: var(--mat-sys-surface);
      color: inherit;
      font: inherit;
      line-height: 1;
      cursor: pointer;
    }
    .scan-preview .remove:disabled {
      cursor: default;
      opacity: 0.6;
    }
    p {
      margin: 0;
    }
    .budget,
    .mic-hint,
    .blocked {
      color: var(--mat-sys-on-surface-variant);
      font-size: 0.875rem;
    }
    .error {
      color: var(--mat-sys-error);
    }
    .reply {
      white-space: pre-line;
    }
    .reply:empty {
      display: none;
    }
  `,
})
export class AssistantPanelComponent implements OnInit {
  /** The form this panel fills. */
  readonly form = input.required<AssistantFormHost>();
  /** Edit person: only the card controls, and each read updates the person (never their strength). */
  readonly scanOnly = input(false);

  private readonly service = inject(AssistantService);
  private readonly destroyRef = inject(DestroyRef);

  private static nextId = 0;
  protected readonly boxId = `assistant-box-${AssistantPanelComponent.nextId++}`;
  protected readonly defaultMaxSeconds = DEFAULT_MAX_SECONDS;

  /** Null until `status` answers; the panel shows only for an available assistant. */
  protected readonly status = signal<AssistantStatus | null>(null);
  protected readonly budget = signal<Budget | null>(null);
  protected readonly text = signal('');
  protected readonly sending = signal(false);
  /** Recordings sent for transcription whose text has not come back yet. */
  protected readonly transcribing = signal(0);
  protected readonly reply = signal('');
  protected readonly errorKey = signal<string | null>(null);
  /** The widget cannot be used (no speech support, refused, or the budget ran out): no mic. */
  protected readonly micOff = signal(false);
  protected readonly micDenied = signal(false);
  /** The widget is listening or recording (its `data-state`). */
  protected readonly micActive = signal(false);
  /** What browser speech listens for; it applies from the next press of the mic. */
  protected readonly speechLanguage = signal<SpeechLanguage>(storedSpeechLanguage());
  protected readonly browserLanguage = computed(() =>
    this.speechLanguage() === 'en' ? ENGLISH_SPEECH : arabicSpeech(this.status()?.speech?.language),
  );
  /** The card photos chosen, ready to read (the front first; the back is optional). */
  protected readonly front = signal<PreparedCardPhoto | null>(null);
  protected readonly back = signal<PreparedCardPhoto | null>(null);
  /** A chosen photo is being resized. */
  private readonly preparing = signal(false);
  /** Counts the photos taken away: a photo still being prepared when one is, is dropped. */
  private removals = 0;
  /** The uploads of the cards read so far: Save attaches each to the person (`cardUploads` on the form). */
  readonly cardUploadIds = signal<readonly string[]>([]);
  /** Card scan is offered: the assistant is available and card storage is set up. */
  protected readonly cardsOn = computed(() => this.status()?.cards === true);
  protected readonly canScan = computed(
    () => !this.sending() && !this.preparing() && !this.form().assistantBlocked(),
  );
  protected readonly canRead = computed(() => this.front() !== null && this.canScan());
  /** Browser speech heard but not final yet; null when not speaking. */
  private readonly speech = signal<SpeechSession | null>(null);

  /**
   * Not while speaking or recording: the words are not all in the box yet, and what is still to
   * come would bring back words already sent.
   */
  protected readonly canSend = computed(
    () =>
      this.text().trim() !== '' &&
      !this.sending() &&
      this.transcribing() === 0 &&
      !this.micActive() &&
      this.speech() === null &&
      !this.form().assistantBlocked(),
  );
  protected readonly sendLabel = computed(() =>
    this.sending()
      ? 'person.assistant.sending'
      : this.transcribing() > 0
        ? 'person.assistant.transcribing'
        : 'person.assistant.send',
  );
  protected readonly budgetParams = computed(() => {
    const budget = this.budget();
    return { used: budget?.used_usd.toFixed(2) ?? '', cap: budget?.cap_usd.toFixed(2) ?? '' };
  });

  /** The turns so far (the last ten), sent back with each new one. */
  private history: AssistantTurn[] = [];
  /** What the admin said they do not know, as the last reply reported it. */
  private declined: DeclinableField[] = [];
  /** Bumped when the form is reset: an answer to a turn sent before that is dropped. */
  private conversation = 0;
  /**
   * Server transcriptions enter the box in the order they were recorded, whichever comes back
   * first: each recording takes the next number, and a result waits in `transcribed` until those
   * before it are in (a failed one counts as in, with no text).
   */
  private recordings = 0;
  private nextToAdd = 0;
  private readonly transcribed = new Map<number, string>();

  constructor() {
    // Follow the widget's state (it mirrors it in `data-state`): listening or recording, and
    // "unavailable", which it may report as it connects, before or without the event being heard.
    const host = inject<ElementRef<HTMLElement>>(ElementRef).nativeElement;
    const observer = new MutationObserver((records) => {
      for (const { target } of records) {
        if (target instanceof HTMLElement && target.localName === 'ag-voice-capture') {
          this.onMicState(target.dataset['state']);
        }
      }
    });
    observer.observe(host, { subtree: true, attributes: true, attributeFilter: ['data-state'] });
    this.destroyRef.onDestroy(() => observer.disconnect());

    // The form was reset (Discard, Start over): a new conversation, with the words in the box kept.
    let seenResets: number | null = null;
    effect(() => {
      const resets = this.form().assistantResets();
      untracked(() => {
        if (seenResets !== null && resets !== seenResets) this.resetConversation();
        seenResets = resets;
      });
    });
  }

  ngOnInit(): void {
    this.service
      .status()
      .pipe(
        catchError(() => of<AssistantStatus | null>(null)),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe((status) => {
        if (!status?.available) return;
        this.status.set({ ...status, speech: status.speech ?? DEFAULT_SPEECH });
        this.budget.set(status.budget ?? null);
      });
  }

  protected onTyped(event: Event): void {
    this.text.set((event.target as HTMLTextAreaElement).value);
    this.rebaseSpeech();
  }

  /**
   * Browser mode: live text while speaking, then the final text; both after what was typed. The
   * widget's text is everything heard so far, so each event replaces the spoken part.
   */
  protected onSpeech(event: Event, final: boolean): void {
    const spoken = (event as CustomEvent<{ text: string }>).detail.text;
    const session = this.speech() ?? { base: this.text(), consumed: '', last: '' };
    const kept = commonPrefixLength(spoken, session.consumed);
    const fresh = spoken.slice(kept);
    // Words that extend what was heard carry their own spacing; a revised or new stretch does not.
    const continues = session.consumed !== '' && kept === session.consumed.length;
    this.text.set(
      continues ? appendText(session.base, fresh) : joinText(session.base, session.consumed ? fresh.trimStart() : spoken),
    );
    this.speech.set(final ? null : { ...session, last: spoken });
  }

  /** Server mode: the recording goes to the API, and its text after what is in the box then. */
  protected onAudio(event: Event): void {
    const { blob } = (event as CustomEvent<{ blob: Blob }>).detail;
    const recording = this.recordings++;
    this.transcribing.update((n) => n + 1);
    this.errorKey.set(null);
    this.service
      .transcribe(blob)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => {
          this.transcribing.update((n) => n - 1);
          this.budget.set(result.budget);
          this.addTranscribed(recording, result.text.trim());
        },
        error: (failure: unknown) => {
          this.transcribing.update((n) => n - 1);
          this.fail(failure);
          this.addTranscribed(recording, '');
        },
      });
  }

  /** The recording's text, then any later ones that came back first, each after the box. */
  private addTranscribed(recording: number, text: string): void {
    this.transcribed.set(recording, text);
    while (this.transcribed.has(this.nextToAdd)) {
      const next = this.transcribed.get(this.nextToAdd)!;
      this.transcribed.delete(this.nextToAdd++);
      if (next) this.text.set(joinText(this.text(), next));
    }
  }

  protected setSpeechLanguage(language: SpeechLanguage): void {
    this.speechLanguage.set(language);
    try {
      localStorage.setItem(SPEECH_LANGUAGE_KEY, language);
    } catch {
      // Storage blocked: the choice holds for this panel only.
    }
  }

  protected onMicUnavailable(event: Event): void {
    const reason = (event as CustomEvent<{ reason: string }>).detail?.reason;
    this.turnMicOff();
    this.micDenied.set(reason === 'denied');
  }

  protected send(): void {
    if (!this.canSend()) return;
    const form = this.form();
    const sent = this.text();
    const utterance = cut(sent.trim(), MAX_UTTERANCE);
    // The form as sent: the answer is applied against it, so edits made meanwhile are kept.
    const sentForm = form.assistantValue();
    const request: PersonDraftRequest = {
      utterance,
      form: toAssistantForm(sentForm),
      history: [...this.history],
      declined: [...this.declined],
    };
    const conversation = this.conversation;
    this.sending.set(true);
    this.errorKey.set(null);
    this.service
      .draft(request)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (response) => {
          this.sending.set(false);
          this.budget.set(response.budget);
          if (!this.takeTurn(form, response, sentForm, utterance, conversation)) return;
          // Only what was sent leaves the box: words typed or spoken since stay. A box edited
          // into something else is left alone.
          const rest = withoutSent(this.text(), sent);
          if (rest !== null) {
            this.text.set(rest);
            this.rebaseSpeech();
          }
        },
        error: (failure: unknown) => {
          this.sending.set(false);
          if (conversation === this.conversation) this.fail(failure);
        },
      });
  }

  /**
   * A photo chosen with the camera button: resized, then shown. One the browser cannot read (HEIC)
   * or that stays too large says so and leaves the choice as it was.
   */
  protected onPhoto(event: Event, side: 'front' | 'back'): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    // Cleared so the same photo can be chosen again (after taking it away).
    input.value = '';
    if (!file || !this.canScan()) return;
    this.errorKey.set(null);
    this.preparing.set(true);
    const conversation = this.conversation;
    const removals = this.removals;
    prepareCardPhoto(file).then(
      (photo) => {
        this.preparing.set(false);
        // A photo taken away meanwhile makes this one stale: a back would land on the next front.
        if (conversation !== this.conversation || removals !== this.removals) return;
        (side === 'front' ? this.front : this.back).set(photo);
      },
      (failure: unknown) => {
        this.preparing.set(false);
        if (conversation !== this.conversation) return;
        this.errorKey.set(
          failure instanceof CardPhotoError && failure.code === 'too_large' ? CARD_TOO_LARGE_KEY : PHOTO_UNSUPPORTED_KEY,
        );
      },
    );
  }

  /**
   * Takes a photo away; taking the front away leaves the back (if any) as the front. A photo still
   * being prepared is dropped when it arrives (`removals`), so it never joins a later front.
   */
  protected removePhoto(side: 'front' | 'back'): void {
    this.removals++;
    if (side === 'front') {
      this.front.set(this.back());
      this.back.set(null);
    } else {
      this.back.set(null);
    }
  }

  /**
   * Sends the photos as one turn, like Send does for words: the answer fills the form (marked),
   * its reply shows, and the turn goes into the history as "[card]". The upload's id is kept for
   * Save to attach. A failed read leaves the photos for another try.
   */
  protected readCard(): void {
    const front = this.front();
    if (!front || !this.canRead()) return;
    const form = this.form();
    const sentForm = form.assistantValue();
    const request: CardDraftRequest = {
      form: toAssistantForm(sentForm),
      history: [...this.history],
      declined: [...this.declined],
      mode: this.cardMode(),
    };
    const conversation = this.conversation;
    this.sending.set(true);
    this.errorKey.set(null);
    this.service
      .scanCard(request, front.full, this.back()?.full ?? null, front.thumb)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (response: CardDraftResponse) => {
          this.sending.set(false);
          this.budget.set(response.budget);
          if (!this.takeTurn(form, response, sentForm, CARD_TURN, conversation, request.mode)) return;
          this.cardUploadIds.update((ids) => [...ids, response.card_upload_id]);
          this.front.set(null);
          this.back.set(null);
        },
        error: (failure: unknown) => {
          this.sending.set(false);
          if (conversation === this.conversation) this.fail(failure);
        },
      });
  }

  /**
   * Applies an answer to the form and records the turn (Send's and Read card's alike). False when
   * nothing was applied: the form was reset meanwhile (the answer was for the form as it was), or
   * it locked or started saving (the turn did not happen, so the input is kept for later).
   */
  private takeTurn(
    form: AssistantFormHost,
    response: PersonDraftResponse,
    sentForm: PersonFormValue,
    utterance: string,
    conversation: number,
    mode: AssistantMode = 'add',
  ): boolean {
    if (conversation !== this.conversation) return false;
    if (!form.applyAssistantChanges(response.changes, response.new_skills, sentForm, mode)) {
      this.errorKey.set(NOT_APPLIED_KEY);
      return false;
    }
    // As the API returned it: it is within the API's limit, and a cut here could split a
    // character and make every later turn that sends it back fail.
    const reply = response.reply;
    // A blank reply (filler answered with nothing) is not a turn worth sending back.
    if (reply.trim()) this.history = [...this.history, { utterance, reply }].slice(-MAX_TURNS);
    this.declined = response.declined.filter(isDeclinable);
    this.reply.set(reply);
    return true;
  }

  /** A card read on Edit person updates the person who exists; anywhere else it is a new person. */
  private cardMode(): AssistantMode {
    return this.scanOnly() ? 'update' : 'add';
  }

  private onMicState(state: string | undefined): void {
    if (state === 'unavailable') {
      this.turnMicOff();
      return;
    }
    const active = state === 'listening' || state === 'recording';
    this.micActive.set(active);
    // Listening ended without a final text (nothing more was heard): the stretch is over.
    if (!active) this.speech.set(null);
  }

  /** The mic goes away; typing and Send keep working. */
  private turnMicOff(): void {
    this.micOff.set(true);
    this.micActive.set(false);
    this.speech.set(null);
  }

  /** The box changed under live speech: it becomes the base, and only later words are added. */
  private rebaseSpeech(): void {
    const session = this.speech();
    if (session) this.speech.set({ base: this.text(), consumed: session.last, last: session.last });
  }

  private resetConversation(): void {
    this.conversation++;
    this.history = [];
    this.declined = [];
    this.reply.set('');
    this.errorKey.set(null);
    this.cardUploadIds.set([]);
    this.front.set(null);
    this.back.set(null);
  }

  /** Says why; the form and the box are left as they were. */
  private fail(failure: unknown): void {
    const code = toApiError(failure).code;
    this.errorKey.set(ERROR_KEYS[code] ?? GENERIC_ERROR_KEY);
    // Spent until the status says otherwise: typing still works, the mic goes.
    if (code === 'assistant_budget_exhausted') this.turnMicOff();
  }
}
