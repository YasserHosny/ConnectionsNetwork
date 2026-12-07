import type { Signal } from '@angular/core';

import type { PersonFormValue } from '../person-form.model';

/** Gateway spend, as the API reports it after a call. */
export interface Budget {
  used_usd: number;
  cap_usd: number;
  warning: boolean;
}

/** Where speech is turned into text: the browser's own recogniser, or our server (a recording). */
export interface AssistantSpeech {
  mode: 'browser' | 'server';
  language: string | null;
  max_seconds: number;
}

/**
 * `GET /assistant/status`. Unavailable (`available: false`) carries a `reason`
 * (`not_configured` or `unavailable`) and nothing else; a used-up budget is available: false with
 * `speech` and `budget` still present.
 */
export interface AssistantStatus {
  available: boolean;
  reason: 'not_configured' | 'unavailable' | null;
  speech?: AssistantSpeech;
  budget?: Budget;
  /** Card scan can be offered: the assistant is available and card storage is set up. */
  cards?: boolean;
}

/** The form as the assistant sees it: the person form, with who it is connected to reduced to a flag. */
export type AssistantForm = Omit<PersonFormValue, 'connectTo'> & { connectedToAdmin: boolean };

/**
 * What the assistant may change: any form field except who the person is connected to. A field
 * left out is unchanged; `null` clears it (`''` for text, `null` for a choice, `[]` for a list).
 */
export type AssistantChanges = {
  [K in keyof Omit<PersonFormValue, 'connectTo'>]?: PersonFormValue[K] | null;
};

/** One earlier exchange, sent back so the next turn has the conversation so far. */
export interface AssistantTurn {
  utterance: string;
  reply: string;
}

/** The tier names the admin may answer "don't know" to. */
export type DeclinableField = 'profession' | 'skills' | 'phone';
export const DECLINABLE_FIELDS: readonly DeclinableField[] = ['profession', 'skills', 'phone'];

/**
 * What the assistant panel needs from the form it fills (the person form implements it). The
 * panel depends on this, not on the form component, so neither imports the other.
 */
export interface AssistantFormHost {
  /** The form as it stands, blank rows included. */
  assistantValue(): PersonFormValue;
  /**
   * Applies a turn's changes; false (nothing applied) while `assistantBlocked()`. `sent` is the
   * form as it was when the turn was sent: a field the admin has changed since keeps their edit.
   * `update` (a card scanned for a person who exists) adds to the lists instead of replacing them
   * and never changes the strength.
   */
  applyAssistantChanges(
    changes: AssistantChanges,
    newSkills: readonly string[],
    sent?: PersonFormValue,
    mode?: AssistantMode,
  ): boolean;
  /** The form may not be changed now (a save in flight or done, or a locked create). */
  readonly assistantBlocked: Signal<boolean>;
  /** A failed create is locked: the form waits for Try again or Start over. */
  readonly assistantLocked: Signal<boolean>;
  /** Bumped each time the form is reset (Discard, Start over): the conversation starts again. */
  readonly assistantResets: Signal<number>;
  /**
   * The ids of the card uploads the assistant has read (`card_upload_id`), in order, for the page
   * to attach to the person once Save succeeds. Empty after a reset.
   */
  cardUploads(): readonly string[];
}

export interface PersonDraftRequest {
  utterance: string;
  form: AssistantForm;
  history: AssistantTurn[];
  declined: DeclinableField[];
}

export interface PersonDraftResponse {
  changes: AssistantChanges;
  reply: string;
  declined: string[];
  new_skills: string[];
  budget: Budget;
}

/** `add`: a new person; `update`: a person that exists (lists only grow, strength never changes). */
export type AssistantMode = 'add' | 'update';

/** `POST /assistant/card-draft`: the JSON part (`payload`) sent beside the photos. */
export interface CardDraftRequest {
  form: AssistantForm;
  history: AssistantTurn[];
  declined: DeclinableField[];
  mode: AssistantMode;
}

/** A person-draft answer plus the id of the stored upload, which Save attaches to the person. */
export interface CardDraftResponse extends PersonDraftResponse {
  card_upload_id: string;
}

export interface TranscribeResponse {
  text: string;
  budget: Budget;
}

/**
 * The form in the shape the API accepts. Rows with nothing in them (a contact whose value is
 * blank, a social link whose url is blank) are dropped: the API refuses them. Text is passed as
 * typed, never trimmed, and `connectTo` becomes `connectedToAdmin`.
 */
export function toAssistantForm(value: PersonFormValue): AssistantForm {
  const { connectTo, contacts, socialLinks, ...rest } = value;
  return {
    ...rest,
    contacts: contacts.filter((c) => c.value.trim() !== ''),
    socialLinks: socialLinks.filter((l) => l.url.trim() !== ''),
    connectedToAdmin: connectTo === null,
  };
}
