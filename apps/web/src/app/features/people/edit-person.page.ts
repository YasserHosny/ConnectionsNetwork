import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal, viewChild } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { ActivatedRoute, Router } from '@angular/router';
import { TranslatePipe } from '@ngx-translate/core';
import type { PersonOut } from '@connections/domain-types';
import { type Observable, catchError, concatMap, from, map, of, toArray } from 'rxjs';

import { ApiClient, toApiError } from '../../core/api.client';
import { AssistantService } from './assistant/assistant.service';
import { CardsService } from './cards/cards.service';
import { PersonFormComponent } from './person-form.component';
import { type PersonFormValue, personFormValueFrom, toPersonInput } from './person-form.model';

type LoadState = 'loading' | 'ready' | 'notFound' | 'failed';

/**
 * Edit a person (`/people/:id/edit`). The API replaces the whole profile on save, so the form
 * starts from everything it holds and sends everything back. After saving it goes to the person.
 *
 * `?scan=1` (the person page's "Scan card") adds the assistant's card controls, and nothing else of
 * it: a card read fills empty fields, replaces differing ones (marked), adds new numbers and links
 * and never removes one, and leaves the strength alone. Once the save succeeds each card read is
 * attached to the person, one after the other ("Attaching the card…" meanwhile); one that cannot
 * be is reported on the person's page, and the save stands. When the assistant is not available
 * the page says card scanning is not, above the plain form.
 */
@Component({
  selector: 'app-edit-person-page',
  imports: [MatButtonModule, TranslatePipe, PersonFormComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <h1>{{ 'pages.edit.title' | translate }}</h1>

    @switch (state()) {
      @case ('loading') {
        <p role="status">{{ 'common.loading' | translate }}</p>
      }
      @case ('notFound') {
        <p class="error" role="alert">{{ 'person.errors.notFound' | translate }}</p>
      }
      @case ('failed') {
        <p class="error" role="alert">{{ 'person.edit.loadFailed' | translate }}</p>
        <button mat-stroked-button type="button" class="retry" (click)="load()">
          {{ 'common.retry' | translate }}
        </button>
      }
      @case ('ready') {
        @if (scanUnavailable()) {
          <p class="scan-unavailable" role="status">{{ 'person.assistant.errors.cardsUnavailable' | translate }}</p>
        }
        <app-person-form
          mode="edit"
          [draftKey]="'edit-person:' + id"
          [initial]="initial()"
          [assistant]="scan"
          [assistantScanOnly]="scan"
          [submitter]="submit"
          (saved)="onSaved()"
        />
        <p class="attaching" role="status" aria-live="polite">
          @if (attaching()) {
            {{ 'person.edit.attaching' | translate }}
          }
        </p>
      }
    }
  `,
  styles: `
    .error {
      color: var(--mat-sys-error);
    }
    .scan-unavailable {
      margin-block: 0 16px;
      color: var(--mat-sys-on-surface-variant);
    }
    .attaching {
      margin-block: 8px 0;
      color: var(--mat-sys-on-surface-variant);
    }
    /* Kept in the page while empty (a live region must exist before it speaks), taking no room. */
    .attaching:empty {
      margin: 0;
    }
  `,
})
export class EditPersonPage {
  private readonly api = inject(ApiClient);
  private readonly router = inject(Router);
  private readonly cards = inject(CardsService);
  private readonly form = viewChild(PersonFormComponent);
  /** The page was left while cards were still being attached: it does not move on afterwards. */
  private left = false;

  private readonly route = inject(ActivatedRoute).snapshot;
  protected readonly id = this.route.paramMap.get('id') ?? '';
  /** Came from "Scan card": the form offers scanning a card (only that). */
  protected readonly scan = this.route.queryParamMap.get('scan') === '1';
  protected readonly state = signal<LoadState>('loading');
  /** With `scan`: the assistant is not available (or its status failed), so no card can be read. */
  protected readonly scanUnavailable = signal(false);
  /** Saved; the cards read are being attached before the page moves on. */
  protected readonly attaching = signal(false);
  private readonly person = signal<PersonOut | null>(null);
  protected readonly initial = computed(() => {
    const person = this.person();
    return person ? personFormValueFrom(person) : null;
  });

  protected readonly submit = (value: PersonFormValue): Observable<PersonOut> =>
    this.api.put<PersonOut>(this.path(), toPersonInput(value));

  constructor() {
    inject(DestroyRef).onDestroy(() => (this.left = true));
    if (this.scan) {
      // The panel asks too and shows nothing when unavailable: this says why the controls are missing.
      inject(AssistantService)
        .status()
        .pipe(
          catchError(() => of(null)),
          takeUntilDestroyed(),
        )
        .subscribe((status) => this.scanUnavailable.set(status?.available !== true));
    }
    this.load();
  }

  protected load(): void {
    this.state.set('loading');
    this.api.get<PersonOut>(this.path()).subscribe({
      next: (person) => {
        this.person.set(person);
        this.state.set('ready');
      },
      error: (failure: unknown) =>
        this.state.set(toApiError(failure).code === 'not_found' ? 'notFound' : 'failed'),
    });
  }

  protected onSaved(): void {
    const uploads = this.form()?.cardUploads() ?? [];
    if (!uploads.length) {
      this.finish(false);
      return;
    }
    this.attaching.set(true);
    // As on Add person: one after the other, each on its own, and not cancelled when the page goes
    // (the person is saved; an upload left unattached is swept after a day).
    from(uploads)
      .pipe(
        concatMap((uploadId) =>
          this.cards.attach(this.id, uploadId).pipe(
            map(() => true),
            catchError(() => of(false)),
          ),
        ),
        toArray(),
      )
      .subscribe((attached) => this.finish(attached.includes(false)));
  }

  private finish(attachFailed: boolean): void {
    this.attaching.set(false);
    if (this.left) return;
    const url = `/people/${encodeURIComponent(this.id)}`;
    if (attachFailed) void this.router.navigateByUrl(url, { state: { cardAttachFailedAfterEdit: true } });
    else void this.router.navigateByUrl(url);
  }

  private path(): string {
    return `/people/${encodeURIComponent(this.id)}`;
  }
}
