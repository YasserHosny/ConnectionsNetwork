import '@assistant-gateway/voice-capture';
import {
  CUSTOM_ELEMENTS_SCHEMA,
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  OnInit,
  afterRenderEffect,
  computed,
  inject,
  input,
  signal,
  viewChild,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { TranslatePipe } from '@ngx-translate/core';
import { catchError, of } from 'rxjs';

import { toApiError } from '../../../core/api.client';
import {
  type AssistantFormHost,
  type AssistantSpeech,
  type AssistantStatus,
  type AssistantTurn,
  type Budget,
  DECLINABLE_FIELDS,
  type DeclinableField,
  type PersonDraftRequest,
  toAssistantForm,
} from './assistant.model';
import { AssistantService } from './assistant.service';

/** The API's limits on what one turn may carry. */
const MAX_UTTERANCE = 2000;
const MAX_REPLY = 500;
const MAX_TURNS = 10;
/** The gateway's 60 s audio limit, less one (its length check rounds up). */
const DEFAULT_MAX_SECONDS = 59;
/** When the status leaves out how speech is captured: the browser's recogniser. */
const DEFAULT_SPEECH: AssistantSpeech = { mode: 'browser', language: null, max_seconds: DEFAULT_MAX_SECONDS };

/** The message for each error code the assistant routes answer with (literal keys for check-i18n-keys). */
const ERROR_KEYS: Readonly<Record<string, string>> = {
  assistant_budget_exhausted: 'person.assistant.errors.budgetExhausted',
  assistant_unavailable: 'person.assistant.errors.unavailable',
  assistant_failed: 'person.assistant.errors.failed',
  assistant_rate_limited: 'person.assistant.errors.rateLimited',
  assistant_not_configured: 'person.assistant.errors.notConfigured',
  audio_too_long: 'person.assistant.errors.audioTooLong',
  audio_too_large: 'person.assistant.errors.audioTooLarge',
  unsupported_audio: 'person.assistant.errors.unsupportedAudio',
};
const GENERIC_ERROR_KEY = 'person.assistant.errors.generic';
const NOT_APPLIED_KEY = 'person.assistant.notApplied';

const isDeclinable = (field: string): field is DeclinableField =>
  (DECLINABLE_FIELDS as readonly string[]).includes(field);

/** `base` then `text`, with one space between: what was typed before speaking is kept. */
function joinText(base: string, text: string): string {
  const kept = base.trimEnd();
  return (kept ? `${kept} ${text}` : text).slice(0, MAX_UTTERANCE);
}

/**
 * The voice-add assistant on Add person (spec 8.1). The admin speaks or types into the box and
 * presses Send (never sent by itself, so a misheard sentence can be fixed first); the reply shows
 * under the box and the changes go into the form, which marks them. A failed turn leaves the form
 * untouched and the words in the box, and says why.
 *
 * It renders nothing until `status` says the assistant is available. The conversation (the last
 * turns and what the admin declined to give) lives here only: a new panel starts a new one.
 */
@Component({
  selector: 'app-assistant-panel',
  imports: [MatButtonModule, TranslatePipe],
  schemas: [CUSTOM_ELEMENTS_SCHEMA],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (status()?.speech; as speech) {
      <section class="assistant" [attr.aria-label]="'person.assistant.title' | translate">
        @if (budget()?.warning) {
          <p class="budget">{{ 'person.assistant.budgetWarning' | translate: budgetParams() }}</p>
        }
        <label class="box-label" [for]="boxId">{{ 'person.assistant.boxLabel' | translate }}</label>
        <textarea
          [id]="boxId"
          dir="auto"
          rows="3"
          maxlength="2000"
          [value]="text()"
          (input)="onTyped($event)"
        ></textarea>
        <div class="controls">
          @if (!micOff()) {
            <ag-voice-capture
              #mic
              [attr.mode]="speech.mode"
              [attr.language]="speech.language"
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
          <button
            mat-flat-button
            type="button"
            class="send"
            [disabled]="!canSend()"
            [attr.aria-busy]="sending() || transcribing()"
            (click)="send()"
          >
            {{ sendLabel() | translate }}
          </button>
        </div>
        @if (micDenied()) {
          <p class="mic-hint">{{ 'person.assistant.micDenied' | translate }}</p>
        }
        @if (form().assistantBlocked()) {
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
    .controls {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: flex-end;
      gap: 8px;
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

  private readonly service = inject(AssistantService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly mic = viewChild<ElementRef<HTMLElement & { state?: string }>>('mic');

  private static nextId = 0;
  protected readonly boxId = `assistant-box-${AssistantPanelComponent.nextId++}`;
  protected readonly defaultMaxSeconds = DEFAULT_MAX_SECONDS;

  /** Null until `status` answers; the panel shows only for an available assistant. */
  protected readonly status = signal<AssistantStatus | null>(null);
  protected readonly budget = signal<Budget | null>(null);
  protected readonly text = signal('');
  protected readonly sending = signal(false);
  protected readonly transcribing = signal(false);
  protected readonly reply = signal('');
  protected readonly errorKey = signal<string | null>(null);
  /** The widget cannot be used (no speech support, refused, or the budget ran out): no mic. */
  protected readonly micOff = signal(false);
  protected readonly micDenied = signal(false);

  protected readonly canSend = computed(
    () =>
      this.text().trim() !== '' && !this.sending() && !this.transcribing() && !this.form().assistantBlocked(),
  );
  protected readonly sendLabel = computed(() =>
    this.sending()
      ? 'person.assistant.sending'
      : this.transcribing()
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
  /** The box's text when speaking started: live text goes after it. Null when not speaking. */
  private speechBase: string | null = null;

  constructor() {
    // The widget reports "unsupported" as it connects; read its state too, in case that was missed.
    afterRenderEffect({
      read: () => {
        if (this.mic()?.nativeElement.state === 'unavailable') this.micOff.set(true);
      },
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
    this.speechBase = null;
    this.text.set((event.target as HTMLTextAreaElement).value);
  }

  /** Browser mode: live text while speaking, then the final text; both after what was typed. */
  protected onSpeech(event: Event, final: boolean): void {
    const spoken = (event as CustomEvent<{ text: string }>).detail.text;
    this.speechBase ??= this.text();
    this.text.set(joinText(this.speechBase, spoken));
    if (final) this.speechBase = null;
  }

  /** Server mode: the recording goes to the API, and its text after what was typed. */
  protected onAudio(event: Event): void {
    const { blob } = (event as CustomEvent<{ blob: Blob }>).detail;
    this.transcribing.set(true);
    this.errorKey.set(null);
    this.service
      .transcribe(blob)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => {
          this.transcribing.set(false);
          this.budget.set(result.budget);
          this.speechBase = null;
          if (result.text.trim()) this.text.set(joinText(this.text(), result.text.trim()));
        },
        error: (failure: unknown) => {
          this.transcribing.set(false);
          this.fail(failure);
        },
      });
  }

  protected onMicUnavailable(event: Event): void {
    const reason = (event as CustomEvent<{ reason: string }>).detail?.reason;
    this.speechBase = null;
    this.micOff.set(true);
    this.micDenied.set(reason === 'denied');
  }

  protected send(): void {
    if (!this.canSend()) return;
    const form = this.form();
    const utterance = this.text().trim().slice(0, MAX_UTTERANCE);
    const request: PersonDraftRequest = {
      utterance,
      form: toAssistantForm(form.assistantValue()),
      history: [...this.history],
      declined: [...this.declined],
    };
    this.sending.set(true);
    this.errorKey.set(null);
    this.service
      .draft(request)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (response) => {
          this.sending.set(false);
          this.budget.set(response.budget);
          // The form may have locked or started saving meanwhile: then nothing was applied, so
          // the turn did not happen. The words stay in the box for later.
          if (!form.applyAssistantChanges(response.changes, response.new_skills)) {
            this.errorKey.set(NOT_APPLIED_KEY);
            return;
          }
          const reply = response.reply.slice(0, MAX_REPLY);
          this.history = [...this.history, { utterance, reply }].slice(-MAX_TURNS);
          this.declined = response.declined.filter(isDeclinable);
          this.reply.set(reply);
          this.speechBase = null;
          this.text.set('');
        },
        error: (failure: unknown) => {
          this.sending.set(false);
          this.fail(failure);
        },
      });
  }

  /** Says why; the form and the box are left as they were. */
  private fail(failure: unknown): void {
    const code = toApiError(failure).code;
    this.errorKey.set(ERROR_KEYS[code] ?? GENERIC_ERROR_KEY);
    // Spent until the status says otherwise: typing still works, the mic goes.
    if (code === 'assistant_budget_exhausted') this.micOff.set(true);
  }
}
