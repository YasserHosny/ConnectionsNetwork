import { ChangeDetectionStrategy, Component, DestroyRef, inject, signal, viewChild } from '@angular/core';
import { MatButtonModule } from '@angular/material/button';
import { Router, RouterLink } from '@angular/router';
import { TranslatePipe } from '@ngx-translate/core';
import type { CreatePersonResponse, DuplicateCheckRequest, DuplicateHint } from '@connections/domain-types';
import { type Observable, catchError, concatMap, from, map, of, switchMap, throwError, toArray } from 'rxjs';

import { ApiClient, ApiError, toApiError } from '../../core/api.client';
import { AuthService } from '../../core/auth.service';
import { IsolatePipe } from '../../core/bidi';
import { MATCHED_ON_KEYS, type PersonFormValue, toNewPersonRequest } from './person-form.model';
import { CardsService } from './cards/cards.service';
import { PersonFormComponent } from './person-form.component';

/**
 * Quick add (spec 8.1, 8.3): name and connection strength are required; saving creates the person
 * and a connection to the admin, or to whoever "Connected to" names.
 *
 * Before saving, typed numbers, emails and links are checked against the network: when someone
 * already has one, nothing is saved yet and the page lists them; pressing Save again with the same
 * values saves anyway. A check that fails never blocks the save. When the create response still
 * reports possible duplicates the page stays, listing them; otherwise it goes to the new person,
 * which then offers to add another.
 *
 * Cards the assistant read are attached to the person after the save, one after the other. The
 * save never fails because of a card: one that cannot be attached is reported (here, or on the
 * person's page) and the admin goes on.
 */
@Component({
  selector: 'app-add-person-page',
  imports: [MatButtonModule, RouterLink, TranslatePipe, IsolatePipe, PersonFormComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <h1>{{ 'pages.add.title' | translate }}</h1>

    @if (precheckHints().length && !created()) {
      <section class="precheck" role="alert">
        <h2>{{ 'person.precheck.title' | translate }}</h2>
        <p>{{ 'person.precheck.intro' | translate }}</p>
        <ul>
          @for (hint of precheckHints(); track hint.person_id) {
            <li>
              <a dir="auto" [routerLink]="['/people', hint.person_id]">{{ hint.display_name }}</a>
              <span class="matched-on">{{ matchedOnKey(hint.matched_on) | translate }}</span>
            </li>
          }
        </ul>
      </section>
    }

    @if (created(); as result) {
      <section class="saved">
        <p role="status">{{ 'person.saved' | translate: { name: (result.person.display_name | isolate) } }}</p>
        @if (attachFailed()) {
          <p class="attach-failed" role="alert">{{ 'person.assistant.scan.attachFailed' | translate }}</p>
        }

        <div class="duplicates">
          <h2>{{ 'person.duplicates.title' | translate }}</h2>
          <p>{{ 'person.duplicates.intro' | translate }}</p>
          <ul>
            @for (hint of result.possible_duplicates; track hint.person_id) {
              <li>
                <a dir="auto" [routerLink]="['/people', hint.person_id]">{{ hint.display_name }}</a>
                <span class="matched-on">{{ matchedOnKey(hint.matched_on) | translate }}</span>
              </li>
            }
          </ul>
        </div>

        <div class="actions">
          <a mat-flat-button class="open-person" [routerLink]="['/people', result.person.id]">
            {{ 'person.duplicates.openPerson' | translate }}
          </a>
          <button mat-stroked-button type="button" class="add-another" (click)="startAnother()">
            {{ 'person.duplicates.addAnother' | translate }}
          </button>
        </div>
      </section>
    } @else {
      <app-person-form draftKey="add-person" [assistant]="true" [submitter]="submit" (saved)="onSaved($event)" />
    }
  `,
  styles: `
    .saved {
      display: flex;
      flex-direction: column;
      gap: 16px;
      max-inline-size: 640px;
    }
    .attach-failed {
      margin: 0;
      color: var(--mat-sys-error);
    }
    .precheck {
      max-inline-size: 640px;
      margin-block-end: 16px;
      padding-block: 12px;
      padding-inline: 16px;
      border: 1px solid var(--mat-sys-outline-variant);
      border-inline-start: 4px solid var(--mat-sys-primary);
      border-radius: 12px;
      /* A neutral surface with an accent edge: the theme's tertiary is cyan, which glared here. */
      background: var(--mat-sys-surface-container-high);
      color: var(--mat-sys-on-surface);
    }
    .precheck h2 {
      margin-block: 0 4px;
      font-size: 1rem;
    }
    .precheck ul,
    .duplicates ul {
      margin: 0;
      padding-inline-start: 20px;
    }
    .matched-on {
      margin-inline-start: 8px;
      color: var(--mat-sys-on-surface-variant);
    }
    .actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
  `,
})
export class AddPersonPage {
  private readonly api = inject(ApiClient);
  private readonly auth = inject(AuthService);
  private readonly router = inject(Router);
  private readonly cards = inject(CardsService);
  private readonly form = viewChild(PersonFormComponent);
  /** The page was left while cards were still being attached: it does not move on afterwards. */
  private left = false;

  constructor() {
    inject(DestroyRef).onDestroy(() => (this.left = true));
  }

  protected readonly created = signal<CreatePersonResponse | null>(null);
  /** People who already have a typed number, email or link: shown before anything is saved. */
  protected readonly precheckHints = signal<DuplicateHint[]>([]);
  /** A scanned card could not be attached to the person just saved (the person was saved). */
  protected readonly attachFailed = signal(false);
  /** The values those hints were shown for: Save with the same values again means "save anyway". */
  private warnedFor: string | null = null;

  protected readonly submit = (
    value: PersonFormValue,
    idempotencyKey: string,
    retry: boolean,
  ): Observable<CreatePersonResponse> => {
    // The admin's own person comes from the session's `person_id` claim.
    const adminPersonId = this.auth.personId();
    if (!adminPersonId) {
      return throwError(() => new ApiError('no_person_claim', 'No signed-in person.', 401));
    }
    const request = toNewPersonRequest(value, adminPersonId);
    const create = () => this.api.post<CreatePersonResponse>('/people', request, { idempotencyKey });
    const typed: DuplicateCheckRequest = {
      contacts: request.person.contacts ?? [],
      social_links: request.person.social_links ?? [],
    };
    const signature = JSON.stringify(typed);
    // A retry resends a create that may already exist under its key: checking again would only find
    // that person. Nothing typed to check, or the same values already warned about: save.
    if (retry || (!typed.contacts.length && !typed.social_links.length) || signature === this.warnedFor) {
      return create();
    }
    return this.api.post<DuplicateHint[]>('/duplicates/check', typed).pipe(
      // A check that fails never blocks the save, except when the session ended or its MFA step
      // lapsed: then the form must keep the entry while ApiClient sends the admin to sign in.
      catchError((failure: unknown) => {
        const error = toApiError(failure);
        if (error.status === 401 || error.code === 'mfa_required') return throwError(() => failure);
        return of<DuplicateHint[]>([]);
      }),
      switchMap((hints) => {
        this.precheckHints.set(hints);
        if (!hints.length) return create();
        this.warnedFor = signature;
        return throwError(() => new ApiError('possible_duplicates', 'Possible duplicates', 409));
      }),
    );
  };

  /** A fresh form for the next person: the last one's warning and its confirmation do not carry over. */
  protected startAnother(): void {
    this.created.set(null);
    this.attachFailed.set(false);
    this.precheckHints.set([]);
    this.warnedFor = null;
  }

  protected matchedOnKey(matchedOn: string): string {
    return MATCHED_ON_KEYS[matchedOn] ?? 'person.duplicates.matchedOn.phone';
  }

  protected onSaved(result: unknown): void {
    const response = result as CreatePersonResponse;
    const uploads = this.form()?.cardUploads() ?? [];
    if (!uploads.length) {
      this.finish(response, false);
      return;
    }
    // One after the other, each attempt on its own: a card that fails does not stop the next.
    // Not cancelled when the page goes: the person is saved, and an upload left unattached is
    // swept after a day.
    from(uploads)
      .pipe(
        concatMap((uploadId) =>
          this.cards.attach(response.person.id, uploadId).pipe(
            map(() => true),
            catchError(() => of(false)),
          ),
        ),
        toArray(),
      )
      .subscribe((attached) => this.finish(response, attached.includes(false)));
  }

  private finish(response: CreatePersonResponse, attachFailed: boolean): void {
    if (this.left) return;
    if (response.possible_duplicates.length) {
      this.attachFailed.set(attachFailed);
      this.created.set(response);
    } else {
      void this.router.navigateByUrl(`/people/${encodeURIComponent(response.person.id)}`, {
        state: attachFailed ? { justAdded: true, cardAttachFailed: true } : { justAdded: true },
      });
    }
  }
}
