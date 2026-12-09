import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  DestroyRef,
  ElementRef,
  computed,
  effect,
  Injector,
  OnInit,
  inject,
  input,
  output,
  signal,
  untracked,
  viewChild,
  viewChildren,
} from '@angular/core';
import {
  AbstractControl,
  FormBuilder,
  FormControl,
  FormGroup,
  ReactiveFormsModule,
  ValidationErrors,
  Validators,
} from '@angular/forms';
import { NgTemplateOutlet } from '@angular/common';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatIconModule } from '@angular/material/icon';
import { MatDialog } from '@angular/material/dialog';
import { MatInputModule } from '@angular/material/input';
import { MatRadioModule } from '@angular/material/radio';
import { TranslatePipe } from '@ngx-translate/core';
import type {
  AvailableFor,
  ContactInput,
  ContactKind,
  Seniority,
  SkillInput,
  SocialLinkInput,
  SocialLinkKind,
  Strength,
  TagKind,
  TagOut,
} from '@connections/domain-types';
import { type Observable, debounceTime, map, tap } from 'rxjs';

import { ApiClient, toApiError } from '../../core/api.client';
import { IsolatePipe } from '../../core/bidi';
import { type ContactCard, readContactCard } from '../../core/contact-card';
import { isContactPickerSupported, pickContact } from '../../core/contact-picker';
import { DraftStore } from '../../core/draft.store';
import { IDEMPOTENCY_KEY_PATTERN, newIdempotencyKey } from '../../core/idempotency';
import { ConfirmDialog, type ConfirmDialogData } from '../../layout/confirm.dialog';
import { AssistantPanelComponent } from './assistant/assistant-panel.component';
import type { AssistantChanges, AssistantFormHost, AssistantMode } from './assistant/assistant.model';
import { type PersonErrorMessage, personErrorMessage } from './person-errors';
import {
  AVAILABLE_FOR_OPTIONS,
  CONTACT_KIND_OPTIONS,
  type ConnectTarget,
  type PersonFormValue,
  SENIORITY_OPTIONS,
  SOCIAL_KIND_OPTIONS,
  STRENGTH_OPTIONS,
  type TagSuggest,
  type TagSuggestion,
  type TagValue,
  emptyPersonFormValue,
  hasName,
  hasOptionalValues,
  parseFormValue,
} from './person-form.model';
import { PersonPickerComponent } from './person-picker.component';
import { TagInputComponent } from './tag-input.component';

const ARABIC_SCRIPT = /[؀-ۿ]/;

/** A contact card is a few KB, or a few hundred with a photo; anything bigger is not one. */
const MAX_CARD_BYTES = 5 * 1024 * 1024;

/**
 * The same email in any case, or the same number however it is spaced: "0101 234-5678" is
 * "01012345678". An email keeps its dots: sara.ali@ and saraali@ are two addresses.
 */
const sameContact = (email: boolean, a: string, b: string): boolean => {
  const plain = (value: string) => (email ? value.trim() : value.replace(/[\s().-]/g, '')).toLowerCase();
  return plain(a) === plain(b);
};

const DAY_MS = 24 * 60 * 60 * 1000;
/** The value field says what goes in it ("WhatsApp number"), following the row's type. */
const CONTACT_VALUE_LABEL: Readonly<Record<ContactKind, string>> = {
  whatsapp: 'person.form.contactValue.whatsapp',
  phone: 'person.form.contactValue.phone',
  email: 'person.form.contactValue.email',
};
/** How long typing pauses before the entry is kept as a draft (not on every keystroke). */
const TYPING_DRAFT_DELAY_MS = 800;

/** The fields the assistant may change: every form field but who the person is connected to. */
type AssistantField = keyof AssistantChanges;
const ASSISTANT_FIELDS = (Object.keys(emptyPersonFormValue()) as (keyof PersonFormValue)[]).filter(
  (field): field is AssistantField => field !== 'connectTo',
);
/** Shown above "More details"; a change to any other field opens it, so its marker can be seen. */
const ALWAYS_SHOWN: ReadonlySet<AssistantField> = new Set(['nameAr', 'nameLatin', 'strength', 'contacts']);
/** Fields that describe the connection to `connectTo`, not the person: an answer about another target misses. */
const CONNECTION_FIELDS: ReadonlySet<AssistantField> = new Set(['strength', 'connectionNote']);

/** Spaces and letter case do not count ("010 1234" is "0101234", "Sara@X.com" is "sara@x.com"). */
const looseText = (text: string): string => text.replace(/\s+/g, '').toLowerCase();
/**
 * A link as typed, apart from surrounding spaces and the case of its scheme and host: the path is
 * the person's handle, and `/@Omar` and `/@omar` may be two accounts.
 */
const linkText = (url: string): string =>
  url.trim().replace(/^([a-z][a-z\d+.-]*:\/\/)?([^/?#]*)/i, (head) => head.toLowerCase());

/** One part of what tells two list items apart: the property, and how to compare it. */
type IdentityPart = readonly [string, (text: string) => string];

/**
 * The lists update mode adds to, and what tells two of their items apart: contacts by kind and
 * value, social links by kind and url, skills and industries by label. The last part of each is
 * the one a blank row leaves empty.
 */
const LIST_IDENTITY = {
  contacts: [['kind', looseText], ['value', looseText]],
  socialLinks: [['kind', looseText], ['url', linkText]],
  skills: [['label', looseText]],
  industries: [['label', looseText]],
} as const satisfies Partial<Record<keyof PersonFormValue, readonly IdentityPart[]>>;
type ListField = keyof typeof LIST_IDENTITY;
type ListItem = Readonly<Record<string, unknown>>;
const isListField = (field: string): field is ListField => field in LIST_IDENTITY;
const identityPart = (item: ListItem, [name, normalise]: IdentityPart): string => {
  const value = item[name];
  return typeof value === 'string' ? normalise(value) : '';
};

/**
 * `current` plus each item of `given` it does not have yet, in the field's control shape. Nothing
 * is ever removed. With nothing new it is `current` itself (blank rows too), so it is not marked.
 */
function unionList(field: ListField, current: readonly ListItem[], given: readonly ListItem[]): readonly ListItem[] {
  const parts: readonly IdentityPart[] = LIST_IDENTITY[field];
  const key = (item: ListItem) => parts.map((part) => identityPart(item, part)).join('\u0000');
  const blank = (item: ListItem) => identityPart(item, parts[parts.length - 1]) === '';
  const seen = new Set(current.filter((item) => !blank(item)).map(key));
  const added = given.filter((item) => {
    if (blank(item) || seen.has(key(item))) return false;
    seen.add(key(item));
    return true;
  });
  return added.length ? [...current.filter((item) => !blank(item)), ...added] : current;
}

const toSkillTags = (skills: readonly SkillInput[]): TagValue[] =>
  skills.map((s) => ({ label: s.label, category: s.category, level: s.level ?? null }));
const toIndustryTags = (industries: readonly string[]): TagValue[] =>
  industries.map((label) => ({ label, category: null, level: null }));

/** A field's value in the shape its form control holds it (tags, and plain rows for the arrays). */
function toControlValue(field: AssistantField, value: PersonFormValue[AssistantField]): unknown {
  switch (field) {
    case 'skills':
      return toSkillTags(value as SkillInput[]);
    case 'industries':
      return toIndustryTags(value as string[]);
    case 'socialLinks':
      return (value as SocialLinkInput[]).map((l) => ({ kind: l.kind, url: l.url }));
    case 'contacts':
      return (value as ContactInput[]).map((c) => ({ kind: c.kind, value: c.value }));
    default:
      return value;
  }
}

let nextFormId = 0;

/** What a draft stores besides the form value. */
interface DraftMeta {
  /**
   * The Idempotency-Key of the submission that failed, so its retry is the same submission. A
   * create's draft with a key is that exact submission: it is restored locked. A draft kept while
   * typing (nothing sent yet) has none and is restored editable.
   */
  idempotencyKey?: string;
  /** Whose draft it is (the contributor link's token digest), when the form is given a `draftOwner`. */
  draftOwner?: string;
  savedAt?: string;
  /**
   * The card uploads read but not attached yet, so a Save or Retry after a reload still attaches
   * them; `cardUploadsFor` is the draft key they were read under (they are dropped elsewhere).
   */
  cardUploads?: string[];
  cardUploadsFor?: string;
}

/** What a stored card upload id may look like (the API's are UUIDs). */
const UPLOAD_ID_PATTERN = /^[\w-]{1,64}$/;

const nameRequired = (group: AbstractControl): ValidationErrors | null =>
  hasName({ nameAr: group.get('nameAr')?.value ?? '', nameLatin: group.get('nameLatin')?.value ?? '' })
    ? null
    : { nameRequired: true };

/**
 * The person form shared by "Add person" and "Edit person".
 *
 * Required: a name (Arabic or Latin) and, when adding, a connection strength. Everything else sits
 * under "More details". The form sends nothing itself: it hands its value to `submitter` and
 * reports what that returns through `saved`.
 *
 * Drafts (online-only app): nothing is stored while typing. When `submitter` fails with a network
 * or server error, or because the session ended (401, `mfa_required`), the value is kept on this
 * device under `draftKey` and a retry is offered; a draft found on open is restored; a successful
 * save clears it. A draft given a `draftOwner` is restored only for that owner, and one older than
 * `draftMaxAgeDays` is dropped. A card read is kept at once, with the ids of its pending uploads,
 * so Save or Retry after a reload still attaches it.
 *
 * Every submission carries an Idempotency-Key (the submitter's second argument): the same key on
 * a retry, and in the draft, so resubmitting after a lost answer never creates the person twice.
 *
 * A create that failed that way may still have been saved (only its answer was lost), and the
 * server answers a reused key with the person it created, never with edits made since. So the form
 * is then locked: every field is read-only, Retry resends exactly the payload that failed with its
 * key, and "Start over" (after a confirmation) drops the draft and the key and makes the same
 * values editable again under a new key. A create's draft that carries a key is restored locked.
 * An edit (a PUT, which needs no key) is never locked.
 *
 * Text typed into a skill or industry field but not added yet is added on save when it needs
 * nothing more; a skill still missing its category stops the save and says so.
 */
@Component({
  selector: 'app-person-form',
  imports: [
    ReactiveFormsModule,
    MatButtonModule,
    MatCheckboxModule,
    MatFormFieldModule,
    MatIconModule,
    MatInputModule,
    MatRadioModule,
    TranslatePipe,
    TagInputComponent,
    PersonPickerComponent,
    IsolatePipe,
    NgTemplateOutlet,
    AssistantPanelComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <!-- A field the assistant changed, until the admin edits it (spec 8.1, "Marking changes"). -->
    <ng-template #mark let-field>
      @if (assistantMarked().has(field)) {
        <span
          class="assistant-mark"
          role="note"
          [id]="markId(field)"
          [attr.aria-label]="'person.form.assistantMarkLabel' | translate"
        >
          {{ 'person.form.assistantMark' | translate }}
        </span>
      }
    </ng-template>

    <!-- Adding: the full assistant. Editing: only scanning a card, and only when asked for. -->
    @if (assistant() && !contributor() && (mode() === 'add' || assistantScanOnly())) {
      <app-assistant-panel [form]="this" [scanOnly]="assistantScanOnly()" />
    }

    <form [formGroup]="form" (ngSubmit)="submit()" novalidate>
      @if (draftRestored()) {
        <div class="draft-note" role="status">
          <span>{{ 'person.form.draftRestored' | translate }}</span>
          @if (!locked()) {
            <button mat-button type="button" class="discard" (click)="discardDraft()">
              {{ 'person.form.discardDraft' | translate }}
            </button>
          }
        </div>
      }

      <!-- Android Chrome opens the phone's contacts; elsewhere (iPhone) a shared contact card is read. -->
      <ng-template #importContact>
        @if (pickerSupported) {
          <button
            mat-stroked-button
            type="button"
            class="pick-contact"
            [disabled]="locked()"
            (click)="pickFromContacts()"
          >
            <mat-icon aria-hidden="true">contacts</mat-icon>
            {{ 'person.form.pickFromContacts' | translate }}
          </button>
        } @else {
          <button mat-stroked-button type="button" class="import-card" [disabled]="locked()" (click)="chooseCard()">
            <mat-icon aria-hidden="true">contacts</mat-icon>
            {{ 'person.form.importCard' | translate }}
          </button>
        }
      </ng-template>
      @if (!pickerSupported) {
        <input
          #cardFile
          type="file"
          class="card-file"
          accept=".vcf,text/vcard,text/x-vcard"
          hidden
          [disabled]="locked()"
          (change)="importCard($event)"
        />
      }
      <div class="top-actions">
        <ng-container *ngTemplateOutlet="importContact" />
        @if (mode() === 'add' && (filled() || pendingTags()) && !locked() && !done()) {
          <button mat-button type="button" class="clear-all" [disabled]="busy()" (click)="clearAll()">
            {{ 'person.form.clearAll' | translate }}
          </button>
        }
      </div>

      <section class="names">
        <mat-form-field appearance="outline" subscriptSizing="dynamic">
          <mat-label>{{ 'person.form.nameAr' | translate }}</mat-label>
          <input matInput dir="rtl" formControlName="nameAr" [aria-describedby]="markId('nameAr') ?? ''" autocomplete="off" />
        </mat-form-field>
        <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'nameAr' }" />
        <mat-form-field appearance="outline" subscriptSizing="dynamic">
          <mat-label>{{ 'person.form.nameLatin' | translate }}</mat-label>
          <input matInput dir="ltr" formControlName="nameLatin" [aria-describedby]="markId('nameLatin') ?? ''" autocomplete="off" />
        </mat-form-field>
        <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'nameLatin' }" />
        @if (submitAttempted() && form.hasError('nameRequired')) {
          <p class="field-error" role="alert">{{ 'person.errors.nameRequired' | translate }}</p>
        } @else {
          <p class="hint">{{ 'person.form.nameHint' | translate }}</p>
        }
      </section>

      <!-- The number is what most people know about someone they just met: not under More details. -->
      <fieldset class="rows contacts" formArrayName="contacts" [attr.aria-describedby]="markId('contacts')">
        <legend>{{ 'person.form.contacts' | translate }}</legend>
        <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'contacts' }" />
        @for (row of contacts.controls; track row; let i = $index) {
          <div class="row" [formGroupName]="i">
            <mat-form-field appearance="outline" subscriptSizing="dynamic" class="kind">
              <mat-label>{{ 'person.form.kind' | translate }}</mat-label>
              <select matNativeControl formControlName="kind">
                @for (option of contactKinds; track option.value) {
                  <option [value]="option.value">{{ option.labelKey | translate }}</option>
                }
              </select>
            </mat-form-field>
            <mat-form-field appearance="outline" subscriptSizing="dynamic" class="grow">
              <mat-label>{{ contactValueLabel[row.controls.kind.value] | translate }}</mat-label>
              <input matInput dir="ltr" formControlName="value" autocomplete="off" class="contact-value" />
            </mat-form-field>
            <button
              mat-icon-button
              type="button"
              [attr.aria-label]="'person.form.removeRow' | translate"
              [disabled]="locked()"
              (click)="contacts.removeAt(i)"
            >
              <mat-icon aria-hidden="true">delete</mat-icon>
            </button>
          </div>
        }
        <div class="row-actions">
          <button mat-stroked-button type="button" class="add-row" [disabled]="locked()" (click)="addContact()">
            {{ 'person.form.addContact' | translate }}
          </button>
          <ng-container *ngTemplateOutlet="importContact" />
        </div>
        @if (cardProblem(); as problem) {
          <p class="field-error" role="alert">
            {{ (problem === 'unreadable' ? 'person.form.cardUnreadable' : 'person.form.cardEmpty') | translate }}
          </p>
        }
      </fieldset>

      @if (mode() === 'add') {
        <fieldset class="strength">
          <legend>
            {{ (contributor() ? 'contribute.strengthLabel' : 'person.strength.label') | translate }}
          </legend>
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'strength' }" />
          <mat-radio-group
            formControlName="strength"
            class="strength-options"
            [attr.aria-describedby]="markId('strength')"
          >
            @for (option of strengths; track option.value) {
              <mat-radio-button [value]="option.value" [attr.value]="option.value">
                {{ option.labelKey | translate }}
              </mat-radio-button>
            }
          </mat-radio-group>
          <p class="strength-help hint">{{ 'person.strength.help' | translate }}</p>
          @if (submitAttempted() && form.controls.strength.invalid) {
            <p class="field-error" role="alert">{{ 'person.errors.strengthRequired' | translate }}</p>
          }
        </fieldset>

        @if (!contributor()) {
          <app-person-picker
            [value]="form.controls.connectTo.value"
            [disabled]="locked()"
            (valueChange)="form.controls.connectTo.setValue($event)"
          />
        }
      }

      <details class="more" [open]="moreOpen()" (toggle)="onToggle($event)">
        <summary>{{ 'person.form.moreDetails' | translate }}</summary>

        <div class="more-fields">
          @if (mode() === 'add' && !contributor()) {
            <mat-form-field appearance="outline" subscriptSizing="dynamic">
              <mat-label>{{ 'person.form.connectionNote' | translate }}</mat-label>
              <input matInput formControlName="connectionNote" [aria-describedby]="markId('connectionNote') ?? ''" autocomplete="off" />
            </mat-form-field>
            <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'connectionNote' }" />
          }

          <mat-form-field appearance="outline" subscriptSizing="dynamic">
            <mat-label>{{ 'person.form.headline' | translate }}</mat-label>
            <input matInput formControlName="headline" [aria-describedby]="markId('headline') ?? ''" autocomplete="off" />
          </mat-form-field>
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'headline' }" />
          <mat-form-field appearance="outline" subscriptSizing="dynamic">
            <mat-label>{{ 'person.form.organization' | translate }}</mat-label>
            <input matInput formControlName="organization" [aria-describedby]="markId('organization') ?? ''" autocomplete="off" />
          </mat-form-field>
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'organization' }" />
          <mat-form-field appearance="outline" subscriptSizing="dynamic">
            <mat-label>{{ 'person.form.profession' | translate }}</mat-label>
            <input matInput formControlName="profession" [aria-describedby]="markId('profession') ?? ''" autocomplete="off" />
          </mat-form-field>
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'profession' }" />

          <mat-form-field appearance="outline" subscriptSizing="dynamic">
            <mat-label>{{ 'person.form.seniority' | translate }}</mat-label>
            <select matNativeControl formControlName="seniority" [aria-describedby]="markId('seniority') ?? ''">
              <option [ngValue]="null">{{ 'person.form.seniorityNone' | translate }}</option>
              @for (option of seniorities; track option.value) {
                <option [ngValue]="option.value">{{ option.labelKey | translate }}</option>
              }
            </select>
          </mat-form-field>
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'seniority' }" />

          <fieldset class="available" [attr.aria-describedby]="markId('availableFor')">
            <legend>{{ 'person.form.availableFor' | translate }}</legend>
            <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'availableFor' }" />
            @for (option of availableFor; track option.value) {
              <mat-checkbox
                [checked]="form.controls.availableFor.value.includes(option.value)"
                [disabled]="locked()"
                (change)="toggleAvailableFor(option.value, $event.checked)"
              >
                {{ option.labelKey | translate }}
              </mat-checkbox>
            }
          </fieldset>

          <mat-form-field appearance="outline" subscriptSizing="dynamic">
            <mat-label>{{ 'person.form.city' | translate }}</mat-label>
            <input matInput formControlName="city" [aria-describedby]="markId('city') ?? ''" autocomplete="off" />
          </mat-form-field>
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'city' }" />
          <mat-form-field appearance="outline" subscriptSizing="dynamic">
            <mat-label>{{ 'person.form.country' | translate }}</mat-label>
            <input matInput formControlName="country" [aria-describedby]="markId('country') ?? ''" autocomplete="off" />
          </mat-form-field>
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'country' }" />

          <app-tag-input
            kind="skill"
            labelKey="person.form.skills"
            [suggest]="suggest"
            [disabled]="locked()"
            [value]="form.controls.skills.value"
            [markNew]="newSkills()"
            [describedBy]="markId('skills')"
            (valueChange)="form.controls.skills.setValue($event)"
          />
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'skills' }" />
          <app-tag-input
            kind="industry"
            labelKey="person.form.industries"
            [suggest]="suggest"
            [disabled]="locked()"
            [value]="form.controls.industries.value"
            [describedBy]="markId('industries')"
            (valueChange)="form.controls.industries.setValue($event)"
          />
          <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'industries' }" />

          <fieldset class="rows social-links" formArrayName="socialLinks" [attr.aria-describedby]="markId('socialLinks')">
            <legend>{{ 'person.form.socialLinks' | translate }}</legend>
            <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'socialLinks' }" />
            @for (row of socialLinks.controls; track row; let i = $index) {
              <div class="row" [formGroupName]="i">
                <mat-form-field appearance="outline" subscriptSizing="dynamic" class="kind">
                  <mat-label>{{ 'person.form.kind' | translate }}</mat-label>
                  <select matNativeControl formControlName="kind">
                    @for (option of socialKinds; track option.value) {
                      <option [value]="option.value">{{ option.labelKey | translate }}</option>
                    }
                  </select>
                </mat-form-field>
                <mat-form-field appearance="outline" subscriptSizing="dynamic" class="grow">
                  <mat-label>{{ 'person.form.socialUrl' | translate }}</mat-label>
                  <input matInput type="url" dir="ltr" formControlName="url" autocomplete="off" class="social-url" />
                </mat-form-field>
                <button
                  mat-icon-button
                  type="button"
                  [attr.aria-label]="'person.form.removeRow' | translate"
                  [disabled]="locked()"
                  (click)="socialLinks.removeAt(i)"
                >
                  <mat-icon aria-hidden="true">delete</mat-icon>
                </button>
              </div>
            }
            <button mat-stroked-button type="button" class="add-row" [disabled]="locked()" (click)="addSocialLink()">
              {{ 'person.form.addSocialLink' | translate }}
            </button>
          </fieldset>


          @if (!contributor()) {
            <mat-form-field appearance="outline" subscriptSizing="dynamic">
              <mat-label>{{ 'person.form.adminNotes' | translate }}</mat-label>
              <textarea matInput rows="3" formControlName="adminNotes" [aria-describedby]="markId('adminNotes') ?? ''"></textarea>
              <mat-hint>{{ 'person.form.adminNotesHint' | translate }}</mat-hint>
            </mat-form-field>
            <ng-container *ngTemplateOutlet="mark; context: { $implicit: 'adminNotes' }" />
          }
        </div>
      </details>

      @if (pendingTag(); as label) {
        <p class="pending-tag field-error" role="alert">
          {{ 'person.tags.pendingNotAdded' | translate: { label: (label | isolate) } }}
        </p>
      }

      @if (error(); as failure) {
        <div class="error" role="alert">
          <p>{{ failure.key | translate: { field: failure.fieldKey ? (failure.fieldKey | translate) : '' } }}</p>
          @if (failure.retryable && !locked()) {
            <button mat-stroked-button type="button" class="retry" [disabled]="busy()" (click)="retry()">
              {{ 'common.retry' | translate }}
            </button>
          }
        </div>
      }

      @if (locked()) {
        <div class="locked-note" role="status">
          <p>{{ 'person.form.locked' | translate }}</p>
          <div class="locked-actions">
            <button mat-stroked-button type="button" class="retry" [disabled]="busy()" (click)="retry()">
              {{ 'common.retry' | translate }}
            </button>
            <button mat-button type="button" class="start-over" [disabled]="busy()" (click)="startOver()">
              {{ 'person.form.startOver' | translate }}
            </button>
          </div>
        </div>
      }

      <button mat-flat-button type="submit" class="save" [disabled]="busy() || done() || locked() || readingCard()">
        {{ (busy() ? 'person.form.saving' : 'person.form.save') | translate }}
      </button>
    </form>
  `,
  styles: `
    form {
      display: flex;
      flex-direction: column;
      gap: 16px;
      max-inline-size: 640px;
    }
    mat-form-field {
      inline-size: 100%;
    }
    fieldset {
      margin: 0;
      padding: 0;
      border: 0;
      min-inline-size: 0;
    }
    legend {
      padding: 0;
      font: var(--mat-sys-title-small);
    }
    .names {
      display: flex;
      flex-direction: column;
      gap: 12px;
    }
    .hint {
      margin: 0;
      color: var(--mat-sys-on-surface-variant);
      font: var(--mat-sys-body-small);
    }
    .field-error,
    .error {
      color: var(--mat-sys-error);
    }
    .field-error {
      margin: 0;
    }
    .assistant-mark {
      align-self: flex-start;
      display: inline-block;
      padding-block: 2px;
      padding-inline: 8px;
      border-radius: 8px;
      background: var(--mat-sys-primary-container);
      color: var(--mat-sys-on-primary-container);
      font: var(--mat-sys-label-small);
    }
    .strength-options {
      display: flex;
      flex-wrap: wrap;
      gap: 4px 16px;
    }
    .draft-note {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding-block: 8px;
      padding-inline: 12px;
      border-radius: 8px;
      background: var(--mat-sys-secondary-container);
      color: var(--mat-sys-on-secondary-container);
    }
    .locked-note {
      padding-block: 8px;
      padding-inline: 12px;
      border-radius: 8px;
      background: var(--mat-sys-secondary-container);
      color: var(--mat-sys-on-secondary-container);
    }
    .locked-note p {
      margin-block: 0 8px;
    }
    .locked-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    .more {
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 12px;
      padding-inline: 12px;
    }
    .more summary {
      padding-block: 14px;
      font: var(--mat-sys-title-small);
      cursor: pointer;
    }
    .more-fields {
      display: flex;
      flex-direction: column;
      gap: 16px;
      padding-block-end: 16px;
    }
    .available {
      display: flex;
      flex-direction: column;
    }
    .rows .row {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      margin-block-start: 8px;
    }
    .rows .kind {
      flex: 0 0 9rem;
    }
    .rows .grow {
      flex: 1 1 12rem;
    }
    .add-row {
      margin-block-start: 8px;
    }
    .top-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    .top-actions .pick-contact,
    .top-actions .import-card {
      flex: 1 1 12rem;
    }
    .row-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    .row-actions .pick-contact,
    .row-actions .import-card {
      margin-block-start: 8px;
    }
    .error p {
      margin-block: 0 8px;
    }
    .save {
      align-self: stretch;
      min-block-size: 48px;
    }
    @media (min-width: 720px) {
      .save {
        align-self: flex-start;
        min-inline-size: 12rem;
      }
    }
  `,
})
export class PersonFormComponent implements OnInit, AssistantFormHost {
  readonly mode = input<'add' | 'edit'>('add');
  /** Where a failed save keeps its draft: "add-person" or "edit-person:<id>". */
  readonly draftKey = input.required<string>();
  /** Starting values for an edit; anything left out starts empty. */
  readonly initial = input<Partial<PersonFormValue> | null>(null);
  /**
   * Saves the value (the API call); its result is passed on through `saved`. The second argument
   * is the submission's Idempotency-Key, for a create (an edit may ignore it); the third is true
   * when this resends a submission that may already have reached the server (Retry, or one
   * restored after a reload), so the page can skip anything it does only before a first attempt.
   */
  readonly submitter =
    input.required<(value: PersonFormValue, idempotencyKey: string, retry: boolean) => Observable<unknown>>();
  readonly saved = output<unknown>();
  /**
   * A contributor adding people from their link (Task 16), not the admin: no private notes, no
   * connection note and no "Connected to" picker (the connection is always to the contributor).
   * The strength is still required.
   */
  readonly contributor = input(false);
  /** Where tag suggestions come from; the admin's `/tags` when not given. */
  readonly suggestSource = input<TagSuggest | null>(null);
  /** Whose draft this is (the contributor link's token digest): another owner's draft is dropped, not shown. */
  readonly draftOwner = input<string | null>(null);
  /** A draft older than this is dropped on open; drafts do not expire when not given. */
  readonly draftMaxAgeDays = input<number | null>(null);
  /**
   * The admin's add page offers the assistant here (spec 8.1). Its panel fills the form through
   * `applyAssistantChanges`, which marks what it changed.
   */
  readonly assistant = input(false);
  /**
   * With `assistant`: only the card controls (Edit person's "Scan card"). Its reads update the
   * person: lists only grow and the strength is never changed. On edit this is the only way the
   * assistant shows.
   */
  readonly assistantScanOnly = input(false);

  private readonly fb = inject(FormBuilder).nonNullable;
  // Looked up on first use: a contributor's form never needs the admin client (or its session).
  private readonly injector = inject(Injector);
  private readonly drafts = inject(DraftStore);
  private readonly cdr = inject(ChangeDetectorRef);
  private readonly destroyRef = inject(DestroyRef);
  private readonly dialog = inject(MatDialog);
  private readonly tagInputs = viewChildren(TagInputComponent);
  /** A tag field holds text not yet added (not in the form's value, but Save adds it). */
  protected readonly pendingTags = computed(() => this.tagInputs().some((tagInput) => tagInput.hasPending()));
  private readonly assistantPanel = viewChild(AssistantPanelComponent);
  /** This submission's Idempotency-Key, from the first attempt until it succeeds. */
  private idempotencyKey: string | null = null;
  /** The create that failed, exactly as it was sent: what Retry resends while `locked`. */
  private failedCreate: { value: PersonFormValue; idempotencyKey: string } | null = null;
  /** The drafts' generation when the form opened: an explicit sign-out since then bumps it. */
  private readonly openedGeneration = this.drafts.generation;
  /** An edit not yet kept as a draft (the pause has not passed). */
  private typedPending = false;
  /** Card uploads a restored draft carried (read before a reload): attached like the panel's. */
  private readonly restoredCardUploads = signal<readonly string[]>([]);
  /** True while the assistant's own patch runs: its changes are not the admin's edits. */
  private assistantPatching = false;
  private readonly marked = signal<ReadonlySet<string>>(new Set());
  /** The fields the assistant changed that the admin has not edited since; each shows a marker. */
  readonly assistantMarked = this.marked.asReadonly();
  /**
   * The assistant may not change the form now: a save is in flight or done, or a failed create is
   * locked to what it sent (Retry must resend exactly that). The panel shows this instead of sending.
   */
  readonly assistantBlocked = computed(() => this.locked() || this.busy() || this.done());
  /** A failed create locked to what it sent: the panel says the form waits for Try again or Start over. */
  readonly assistantLocked = computed(() => this.locked());
  private readonly resets = signal(0);
  /** Bumped when the entry is reset (Discard, Start over), so the assistant starts a new conversation. */
  readonly assistantResets = this.resets.asReadonly();
  /** Makes the marker ids unique when two forms are on one page. */
  protected readonly uid = `person-form-${nextFormId++}`;
  /** Skill labels the assistant added that the network does not have yet: their chips say "(new)". */
  protected readonly newSkills = signal<readonly string[]>([]);

  protected readonly strengths = STRENGTH_OPTIONS;
  protected readonly seniorities = SENIORITY_OPTIONS;
  protected readonly availableFor = AVAILABLE_FOR_OPTIONS;
  protected readonly socialKinds = SOCIAL_KIND_OPTIONS;
  protected readonly contactKinds = CONTACT_KIND_OPTIONS;
  protected readonly contactValueLabel = CONTACT_VALUE_LABEL;
  protected readonly pickerSupported = isContactPickerSupported();
  private readonly cardFile = viewChild<ElementRef<HTMLInputElement>>('cardFile');
  /** The chosen file held no name, number or email, or could not be read. */
  protected readonly cardProblem = signal<'empty' | 'unreadable' | null>(null);
  /** A chosen card is being read: Save waits for it, so the save has what it held. */
  protected readonly readingCard = signal(false);
  /** Counts card choices, so a read that a newer choice overtook is dropped. */
  private cardChoices = 0;

  protected readonly form = this.fb.group(
    {
      nameAr: [''],
      nameLatin: [''],
      strength: this.fb.control<Strength | null>(null),
      connectTo: this.fb.control<ConnectTarget | null>(null),
      connectionNote: [''],
      headline: [''],
      organization: [''],
      profession: [''],
      seniority: this.fb.control<Seniority | null>(null),
      availableFor: this.fb.control<AvailableFor[]>([]),
      city: [''],
      country: [''],
      adminNotes: [''],
      skills: this.fb.control<TagValue[]>([]),
      industries: this.fb.control<TagValue[]>([]),
      socialLinks: this.fb.array<FormGroup<{ kind: FormControl<SocialLinkKind>; url: FormControl<string> }>>([]),
      contacts: this.fb.array<FormGroup<{ kind: FormControl<ContactKind>; value: FormControl<string> }>>([]),
    },
    { validators: nameRequired },
  );

  protected readonly busy = signal(false);
  protected readonly submitAttempted = signal(false);
  protected readonly error = signal<PersonErrorMessage | null>(null);
  protected readonly draftRestored = signal(false);
  protected readonly moreOpen = signal(false);
  /** A new person has something in it (Clear all is offered). */
  protected readonly filled = signal(false);
  /** Saved: Save stays disabled until the page moves on, so a second press adds nobody twice. */
  protected readonly done = signal(false);
  /** Text in a tag field that could not be added on save. */
  protected readonly pendingTag = signal<string | null>(null);
  /** A create that may have been saved already: read-only until Retry succeeds or Start over. */
  protected readonly locked = signal(false);

  protected get socialLinks() {
    return this.form.controls.socialLinks;
  }

  protected get contacts() {
    return this.form.controls.contacts;
  }

  /** Autocomplete for skills and industries: `suggestSource`, else the admin's `/tags`. */
  protected readonly suggest = (kind: TagKind, q: string): Observable<TagSuggestion[]> => {
    const source = this.suggestSource();
    if (source) return source(kind, q);
    return this.injector
      .get(ApiClient)
      .get<TagOut[]>('/tags', { kind, q })
      .pipe(map((tags) => tags.map((t) => ({ label: t.label, category: t.category }))));
  };

  ngOnInit(): void {
    if (this.mode() === 'add') {
      this.form.controls.strength.addValidators(Validators.required);
      this.form.controls.strength.updateValueAndValidity();
    }
    const draft = this.loadDraft();
    if (draft) {
      this.apply(draft.value);
      this.draftRestored.set(true);
      if (this.mode() === 'add' && draft.idempotencyKey) this.lock(draft.value, draft.idempotencyKey);
    } else {
      this.apply(this.startingValue());
    }
    this.moreOpen.set(hasOptionalValues(this.currentValue()));
    this.refreshFilled();
    this.form.valueChanges.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(() => this.refreshFilled());
    // Leaving the page or reloading mid-entry (a call, a switch to copy a number) must not lose it:
    // kept after a pause, and at once when the form goes away or the page unloads.
    this.form.valueChanges
      .pipe(
        tap(() => (this.typedPending = true)),
        debounceTime(TYPING_DRAFT_DELAY_MS),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe(() => this.keepTypedDraft());
    // The admin's first edit to a field the assistant changed takes its marker away; for a list
    // (contacts, links), any change inside it does.
    for (const field of ASSISTANT_FIELDS) {
      (this.form.controls[field] as AbstractControl).valueChanges
        .pipe(takeUntilDestroyed(this.destroyRef))
        .subscribe(() => {
          if (!this.assistantPatching) this.unmark(field);
        });
    }
    // A card read is kept at once, even when it changed no field: Save must still attach it.
    effect(
      () => {
        const read = this.assistantPanel()?.cardUploadIds().length ?? 0;
        untracked(() => {
          if (read) this.keepTypedDraft();
          this.refreshFilled();
        });
      },
      { injector: this.injector },
    );
    const flush = () => {
      if (this.typedPending) this.keepTypedDraft();
    };
    window.addEventListener('pagehide', flush);
    this.destroyRef.onDestroy(() => {
      window.removeEventListener('pagehide', flush);
      flush();
    });
  }

  /**
   * The card uploads the assistant read, for the page to attach once the save succeeds: the
   * panel's, and those a restored draft carried (read before a reload). They are kept with the
   * draft and dropped with it (Discard, Start over) and after a successful save.
   */
  cardUploads(): readonly string[] {
    const read = this.assistantPanel()?.cardUploadIds() ?? [];
    return [...new Set([...this.restoredCardUploads(), ...read])];
  }

  /** The form as it stands, for the assistant (blank rows included: the panel drops them). */
  assistantValue(): PersonFormValue {
    return this.currentValue();
  }

  /**
   * Applies the assistant's changes: only the fields given, and never `connectTo`. A `null` clears
   * the field; a list replaces the whole field. Each field changed is marked until the admin edits
   * it. The patch goes through the form like typing does, so a draft is kept the same way.
   * Only a field whose value really changes is set and marked, so an echo of what the admin typed
   * leaves it alone. `newSkills` are labels not yet in the network, shown as "(new)".
   *
   * `sent` is the form as it was when the turn was sent. The admin may keep typing while the
   * assistant answers: a field whose value is no longer what was sent keeps the admin's edit, and
   * only the fields left as they were take the answer. When "Connected to" changed meanwhile, the
   * answer described the old connection, so its strength and connection note are not applied. A
   * strength is never applied while the person is connected to someone other than the admin (the
   * API drops it too).
   *
   * `update` mode (a card scanned for a person who exists; the API merges the same way, this is a
   * second guard): contacts, social links, skills and industries keep every item they have and
   * take only the new ones; the strength and connection note are never applied. Other fields are
   * filled or replaced as in `add`.
   *
   * Returns false, changing nothing, while `assistantBlocked()`; true once applied.
   */
  applyAssistantChanges(
    changes: AssistantChanges,
    newSkills: readonly string[],
    sent?: PersonFormValue,
    mode: AssistantMode = 'add',
  ): boolean {
    if (this.assistantBlocked()) return false;
    const empty = emptyPersonFormValue();
    const given = <K extends AssistantField>(field: K): PersonFormValue[K] =>
      (changes[field] ?? empty[field]) as PersonFormValue[K];
    const current = this.form.getRawValue();
    const now = this.currentValue();
    const editedSinceSent = (field: AssistantField): boolean =>
      sent !== undefined && JSON.stringify(now[field]) !== JSON.stringify(sent[field]);
    const targetChanged = sent !== undefined && JSON.stringify(now.connectTo) !== JSON.stringify(sent.connectTo);
    // Update mode fills or replaces, never removes (spec 4.1): a cleared or blank field is skipped.
    const blank = (field: AssistantField): boolean => {
      const value = changes[field];
      return value === null || (typeof value === 'string' && value.trim() === '');
    };
    const skipped = (field: AssistantField): boolean =>
      (mode === 'update' && (CONNECTION_FIELDS.has(field) || blank(field))) ||
      editedSinceSent(field) ||
      (targetChanged && CONNECTION_FIELDS.has(field)) ||
      (field === 'strength' && now.connectTo !== null);
    const changed: AssistantField[] = [];
    this.assistantPatching = true;
    try {
      for (const field of ASSISTANT_FIELDS) {
        if (changes[field] === undefined || skipped(field)) continue;
        const answer = toControlValue(field, given(field));
        const next =
          mode === 'update' && isListField(field)
            ? unionList(field, current[field] as unknown as readonly ListItem[], answer as readonly ListItem[])
            : answer;
        if (JSON.stringify(next) === JSON.stringify(current[field])) continue;
        if (field === 'socialLinks') this.setSocialLinks(next as SocialLinkInput[]);
        else if (field === 'contacts') this.setContacts(next as ContactInput[]);
        else (this.form.controls[field] as AbstractControl).setValue(next);
        changed.push(field);
      }
    } finally {
      this.assistantPatching = false;
    }
    if (changed.length) {
      this.form.markAsDirty();
      this.marked.update((marked) => new Set([...marked, ...changed]));
      if (changed.some((field) => !ALWAYS_SHOWN.has(field))) this.moreOpen.set(true);
    }
    // Skills the admin changed meanwhile were not applied: their "(new)" labels do not apply either.
    if (newSkills.length && !editedSinceSent('skills')) this.newSkills.update((known) => [...known, ...newSkills]);
    this.cdr.markForCheck();
    return true;
  }

  /** The id of a field's assistant marker, while it has one: what the field is described by. */
  protected markId(field: string): string | null {
    return this.assistantMarked().has(field) ? `${this.uid}-mark-${field}` : null;
  }

  protected onToggle(event: Event): void {
    this.moreOpen.set((event.target as HTMLDetailsElement).open);
  }

  protected toggleAvailableFor(option: AvailableFor, checked: boolean): void {
    if (this.locked()) return;
    const control = this.form.controls.availableFor;
    const rest = control.value.filter((v) => v !== option);
    control.setValue(checked ? [...rest, option] : rest);
  }

  protected addSocialLink(kind: SocialLinkKind = 'facebook', url = ''): void {
    if (this.locked()) return;
    this.socialLinks.push(this.fb.group({ kind: this.fb.control(kind), url: this.fb.control(url) }));
  }

  protected addContact(kind: ContactKind = 'phone', value = ''): void {
    if (this.locked()) return;
    this.contacts.push(this.fb.group({ kind: this.fb.control(kind), value: this.fb.control(value) }));
  }

  protected async pickFromContacts(): Promise<void> {
    if (this.locked()) return;
    const picked = await pickContact();
    if (!picked || this.locked()) return;
    this.fillFromContact(picked);
  }

  protected chooseCard(): void {
    if (this.locked()) return;
    this.cardFile()?.nativeElement.click();
  }

  /** A contact card (.vcf) chosen from Files, as Contacts on iPhone saves one with Share Contact. */
  protected async importCard(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = ''; // so choosing the same file again reads it again
    if (!file || this.locked()) return;
    const choice = ++this.cardChoices;
    this.readingCard.set(true);
    let text: string | null;
    try {
      text = file.size <= MAX_CARD_BYTES ? await file.text() : '';
    } catch {
      text = null;
    }
    if (choice !== this.cardChoices) return;
    this.readingCard.set(false);
    this.cdr.markForCheck();
    if (this.locked()) return;
    const card = text === null ? null : readContactCard(text);
    if (!card || (!card.name && !card.tels.length && !card.emails.length)) {
      this.cardProblem.set(card ? 'empty' : 'unreadable');
      return;
    }
    this.fillFromContact(card);
  }

  /** Fills an empty name and adds the contact's numbers and emails the form does not have yet. */
  private fillFromContact(contact: ContactCard): void {
    const { nameAr, nameLatin } = this.form.controls;
    if (contact.name && !hasName({ nameAr: nameAr.value, nameLatin: nameLatin.value })) {
      (ARABIC_SCRIPT.test(contact.name) ? nameAr : nameLatin).setValue(contact.name);
    }
    contact.tels.forEach((tel) => this.addContactOnce('phone', tel));
    contact.emails.forEach((email) => this.addContactOnce('email', email));
    this.cardProblem.set(null);
    this.moreOpen.set(true);
    this.cdr.markForCheck();
  }

  /** After a confirmation: the new person as it was opened, with nothing kept on this device. */
  protected clearAll(): void {
    const data: ConfirmDialogData = {
      titleKey: 'person.form.clearAllDialog.title',
      bodyKey: 'person.form.clearAllDialog.body',
      confirmKey: 'person.form.clearAllDialog.confirm',
    };
    this.dialog
      .open(ConfirmDialog, { data })
      .afterClosed()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((confirmed: boolean | undefined) => {
        if (confirmed !== true || this.busy() || this.locked() || this.done()) return;
        this.discardDraft();
        this.refreshFilled();
        this.cdr.markForCheck();
      });
  }

  private refreshFilled(): void {
    const changed = JSON.stringify(this.currentValue()) !== JSON.stringify(this.startingValue());
    this.filled.set(this.mode() === 'add' && (changed || this.cardUploads().length > 0));
  }

  protected discardDraft(): void {
    this.drafts.clear(this.draftKey());
    this.idempotencyKey = null;
    // A tag typed but not added, or a contact card still being read, belongs to the entry going away.
    this.tagInputs().forEach((tagInput) => tagInput.clearPending());
    this.cardChoices++;
    this.readingCard.set(false);
    this.cardProblem.set(null);
    this.restoredCardUploads.set([]);
    this.apply(this.startingValue());
    this.clearAssistantMarks();
    this.resets.update((n) => n + 1);
    this.draftRestored.set(false);
    this.error.set(null);
    this.moreOpen.set(hasOptionalValues(this.currentValue()));
  }

  protected submit(): void {
    if (this.busy() || this.done() || this.readingCard()) return;
    // Save is disabled while locked; a submit that still arrives (Enter) is the retry.
    if (this.locked()) {
      this.retry();
      return;
    }
    this.submitAttempted.set(true);
    if (!this.commitPendingTags()) return;
    if (this.form.invalid) return;
    this.idempotencyKey ??= newIdempotencyKey();
    this.send(this.currentValue(), this.idempotencyKey, false);
  }

  /**
   * A locked create: resend the payload that failed, with its key, exactly as it was (the fields
   * are read-only, so there is nothing new to check or add). An edit: save the form again.
   */
  protected retry(): void {
    const failed = this.failedCreate;
    if (!failed) {
      this.submit();
      return;
    }
    if (this.busy() || this.done()) return;
    this.send(failed.value, failed.idempotencyKey, true);
  }

  /**
   * After a confirmation: forget the locked submission (its draft and key) and make the same values
   * editable again; the next save is a new submission with a new key. If the first attempt did
   * reach the server, that save adds the person a second time, which the dialog says.
   */
  protected startOver(): void {
    const data: ConfirmDialogData = {
      titleKey: 'person.form.startOverDialog.title',
      bodyKey: 'person.form.startOverDialog.body',
      confirmKey: 'person.form.startOverDialog.confirm',
    };
    this.dialog
      .open(ConfirmDialog, { data })
      .afterClosed()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((confirmed: boolean | undefined) => {
        const failed = this.failedCreate;
        if (confirmed !== true || !failed || this.busy()) return;
        this.drafts.clear(this.draftKey());
        this.idempotencyKey = null;
        this.restoredCardUploads.set([]);
        // Unlock first: apply() rebuilds the contact and social-link rows, and the add-row
        // helpers refuse to add rows to a locked form.
        this.unlock();
        this.apply(failed.value);
        this.clearAssistantMarks();
        this.resets.update((n) => n + 1);
        this.draftRestored.set(false);
        this.error.set(null);
        this.cdr.markForCheck();
      });
  }

  /** Adds typed-but-not-added tags; false (and the message) when one cannot be added. */
  private commitPendingTags(): boolean {
    const blocked = this.tagInputs()
      .map((input) => input.commitPending())
      .find((label) => label !== null);
    this.pendingTag.set(blocked ?? null);
    if (blocked) this.moreOpen.set(true);
    return !blocked;
  }

  private send(value: PersonFormValue, key: string, retry: boolean): void {
    const generation = this.drafts.generation;
    this.busy.set(true);
    this.error.set(null);
    // Kept before it leaves: if the page reloads while it is in flight, a create comes back as that
    // same submission (locked, retried with its key), an edit as what was being saved.
    this.typedPending = false;
    if (generation === this.openedGeneration) this.saveDraft(value, key);
    // Cancelled with the form: a save still pending when the page goes away must not write a
    // draft or emit afterwards.
    this.submitter()(value, key, retry)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (result) => {
          this.busy.set(false);
          this.done.set(true);
          this.idempotencyKey = null;
          this.unlock();
          this.drafts.clear(this.draftKey());
          this.saved.emit(result);
          // The page took them while handling `saved`; the next entry starts without them.
          this.restoredCardUploads.set([]);
        },
        error: (failure: unknown) => this.onFailure(failure, value, key, generation),
      });
  }

  /** Read-only, with `value` and its key kept for Retry. */
  private lock(value: PersonFormValue, idempotencyKey: string): void {
    this.failedCreate = { value, idempotencyKey };
    this.locked.set(true);
    this.form.disable({ emitEvent: false });
  }

  private unlock(): void {
    this.failedCreate = null;
    this.locked.set(false);
    this.form.enable({ emitEvent: false });
  }

  private onFailure(
    failure: unknown,
    value: PersonFormValue,
    idempotencyKey: string,
    generation: number,
  ): void {
    const apiError = toApiError(failure);
    this.busy.set(false);
    // Keep the entry for a network or server failure (nothing about the data was refused), and
    // when the session ended or its MFA step lapsed: ApiClient sends the admin to /login or /mfa,
    // and they must find their input on return. Any other rejection (a 4xx about the data) never
    // saves a draft. The message is shown either way (it says why, until the page moves on).
    const sessionEnded = apiError.code === 'mfa_required' || apiError.status === 401;
    const message = personErrorMessage(apiError);
    // An explicit sign-out while this save was pending cleared every draft (the next person at
    // this browser must not find this one); a session that merely ended keeps them.
    const clearedSince = this.drafts.generation !== generation;
    const maybeSaved = message.retryable || sessionEnded;
    if (maybeSaved && !clearedSince) this.saveDraft(value, idempotencyKey);
    // Refused, so nothing was created: the submission kept before sending becomes what was typed,
    // editable, under no key. A draft the page removed meanwhile (a dead link) stays removed.
    const keptBeforeSending = this.drafts.load<unknown>(this.draftKey()) !== null;
    if (!maybeSaved && !clearedSince && !this.locked() && keptBeforeSending) this.saveDraft(value, null);
    // A create that may have gone through is locked to what was sent (once locked, it stays so
    // until it succeeds or the user starts over, whatever a later attempt answers).
    if (maybeSaved && this.mode() === 'add' && !this.locked()) this.lock(value, idempotencyKey);
    this.error.set(message);
    this.cdr.markForCheck();
  }

  /**
   * The entry as typed, kept under no key (restored editable). Not while a save is in flight, done
   * or locked: those keep the draft of the submission itself. Typing back to the starting values
   * leaves nothing to keep.
   */
  private keepTypedDraft(): void {
    this.typedPending = false;
    const signedOutSince = this.drafts.generation !== this.openedGeneration;
    if (signedOutSince || this.busy() || this.done() || this.locked()) return;
    const value = this.currentValue();
    if (JSON.stringify(value) === JSON.stringify(this.startingValue()) && !this.cardUploads().length) {
      this.drafts.clear(this.draftKey());
      return;
    }
    this.saveDraft(value, null);
  }

  private saveDraft(value: PersonFormValue, idempotencyKey: string | null): void {
    const meta: DraftMeta = { savedAt: new Date().toISOString() };
    if (idempotencyKey !== null) meta.idempotencyKey = idempotencyKey;
    const owner = this.draftOwner();
    if (owner !== null) meta.draftOwner = owner;
    const uploads = this.cardUploads();
    if (uploads.length) {
      meta.cardUploads = [...uploads];
      meta.cardUploadsFor = this.draftKey();
    }
    this.drafts.save(this.draftKey(), { ...value, ...meta });
  }

  /**
   * The stored draft and the key it was sent with, when there is one for this owner and it is not
   * too old; else null.
   */
  private loadDraft(): { value: PersonFormValue; idempotencyKey: string | null } | null {
    const raw = this.drafts.load<unknown>(this.draftKey());
    const value = parseFormValue(raw);
    if (!value) return null;
    const meta = raw as DraftMeta;
    const owner = this.draftOwner();
    const maxAgeDays = this.draftMaxAgeDays();
    const savedAt = typeof meta.savedAt === 'string' ? Date.parse(meta.savedAt) : NaN;
    const wrongOwner = owner !== null && meta.draftOwner !== owner;
    const tooOld = maxAgeDays !== null && !(Date.now() - savedAt <= maxAgeDays * DAY_MS);
    if (wrongOwner || tooOld) {
      this.drafts.clear(this.draftKey());
      return null;
    }
    const key = meta.idempotencyKey;
    this.idempotencyKey = typeof key === 'string' && IDEMPOTENCY_KEY_PATTERN.test(key) ? key : null;
    // Cards read for another page or person are never attached here.
    const uploads = meta.cardUploadsFor === this.draftKey() && Array.isArray(meta.cardUploads) ? meta.cardUploads : [];
    this.restoredCardUploads.set(uploads.filter((id) => typeof id === 'string' && UPLOAD_ID_PATTERN.test(id)));
    return { value, idempotencyKey: this.idempotencyKey };
  }

  /** Back to a form the assistant has not touched: no markers, no "(new)" labels. */
  private clearAssistantMarks(): void {
    this.marked.set(new Set());
    this.newSkills.set([]);
  }

  private unmark(field: string): void {
    if (!this.marked().has(field)) return;
    this.marked.update((marked) => new Set([...marked].filter((f) => f !== field)));
  }

  private setSocialLinks(links: readonly SocialLinkInput[]): void {
    this.socialLinks.clear();
    links.forEach((l) => this.addSocialLink(l.kind, l.url));
  }

  private setContacts(contacts: readonly ContactInput[]): void {
    this.contacts.clear();
    contacts.forEach((c) => this.addContact(c.kind, c.value));
  }

  /** Adds a contact unless the form has it: a number under any number kind, written any way. */
  private addContactOnce(kind: ContactKind, value: string): void {
    const exists = this.contacts.controls.some(
      (row) =>
        (row.controls.kind.value === 'email') === (kind === 'email') &&
        sameContact(kind === 'email', row.controls.value.value, value),
    );
    if (exists) return;
    const empty = this.contacts.controls.find((row) => row.controls.value.value.trim() === '');
    if (empty) empty.setValue({ kind, value });
    else this.addContact(kind, value);
  }

  /** An add starts with one empty WhatsApp row (dropped on save when left blank). */
  private startingValue(): PersonFormValue {
    const value = { ...emptyPersonFormValue(), ...(this.initial() ?? {}) };
    if (this.mode() === 'add' && value.contacts.length === 0) value.contacts = [{ kind: 'whatsapp', value: '' }];
    return value;
  }

  /** The form as plain data: what a draft stores and what `submitter` receives. */
  private currentValue(): PersonFormValue {
    const raw = this.form.getRawValue();
    return {
      ...raw,
      skills: raw.skills.flatMap((t) =>
        t.category ? [{ label: t.label, category: t.category, level: t.level }] : [],
      ),
      industries: raw.industries.map((t) => t.label),
    };
  }

  private apply(value: PersonFormValue): void {
    this.form.patchValue({
      nameAr: value.nameAr,
      nameLatin: value.nameLatin,
      strength: value.strength,
      connectTo: value.connectTo,
      connectionNote: value.connectionNote,
      headline: value.headline,
      organization: value.organization,
      profession: value.profession,
      seniority: value.seniority,
      availableFor: value.availableFor,
      city: value.city,
      country: value.country,
      adminNotes: value.adminNotes,
      skills: toSkillTags(value.skills),
      industries: toIndustryTags(value.industries),
    });
    this.setSocialLinks(value.socialLinks);
    this.setContacts(value.contacts);
  }
}
