import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, DestroyRef, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MAT_DIALOG_DATA, MatDialogModule } from '@angular/material/dialog';
import { TranslatePipe } from '@ngx-translate/core';
import type { CardOut, CardSide } from '@connections/domain-types';
import { catchError, of } from 'rxjs';

import { formatDate } from '../../../core/format-date';
import { LocaleService } from '../../../core/locale.service';
import { CardsService } from './cards.service';

export interface CardViewerDialogData {
  personId: string;
  /** The person's cards, newest first (as the API lists them); never empty. */
  cards: readonly CardOut[];
}

type FullSide = Exclude<CardSide, 'thumb'>;

/** The alt text of each side (literal keys for check-i18n-keys). */
const SIDE_ALT: Readonly<Record<FullSide, string>> = {
  front: 'person.assistant.scan.front',
  back: 'person.assistant.scan.back',
};

/**
 * A person's scanned cards, from the thumbnail on their page: the newest card's front and its back
 * (when it has one), then the older cards, each under its scanned date. Pictures come through the
 * API as `data:` URLs, each only when it is shown: an older card's when it is opened. One that is
 * gone, or could not be loaded, says "Image unavailable".
 */
@Component({
  selector: 'app-card-viewer-dialog',
  imports: [NgTemplateOutlet, MatButtonModule, MatDialogModule, TranslatePipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <ng-template #sides let-card>
      <div class="sides">
        @for (side of sidesOf(card); track side) {
          <figure class="side">
            @switch (pictureState(card, side)) {
              @case ('loading') {
                <p class="loading">{{ 'common.loading' | translate }}</p>
              }
              @case ('missing') {
                <p class="unavailable">{{ 'person.cards.unavailable' | translate }}</p>
              }
              @default {
                <img [src]="picture(card, side)" [alt]="sideAlt[side] | translate" />
              }
            }
          </figure>
        }
      </div>
    </ng-template>

    <h2 mat-dialog-title>{{ 'person.cards.title' | translate }}</h2>
    <mat-dialog-content class="card-viewer">
      <p class="scanned">{{ 'person.cards.scanned' | translate: { date: scannedOn(newest) } }}</p>
      <ng-container *ngTemplateOutlet="sides; context: { $implicit: newest }" />

      @if (older.length) {
        <h3>{{ 'person.cards.older' | translate }}</h3>
        <ul class="older">
          @for (card of older; track card.id) {
            <li>
              <details (toggle)="onToggle(card, $event)">
                <summary>{{ 'person.cards.scanned' | translate: { date: scannedOn(card) } }}</summary>
                @if (opened().has(card.id)) {
                  <ng-container *ngTemplateOutlet="sides; context: { $implicit: card }" />
                }
              </details>
            </li>
          }
        </ul>
      }
    </mat-dialog-content>
    <mat-dialog-actions align="end">
      <button mat-button type="button" class="dialog-close" mat-dialog-close cdkFocusInitial>
        {{ 'person.cards.close' | translate }}
      </button>
    </mat-dialog-actions>
  `,
  styles: `
    .scanned,
    summary {
      color: var(--mat-sys-on-surface-variant);
    }
    p {
      margin: 0;
    }
    h3 {
      margin-block: 16px 4px;
      font: var(--mat-sys-title-small);
    }
    .sides {
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      margin-block: 8px;
    }
    .side {
      flex: 1 1 240px;
      margin: 0;
    }
    .side img {
      display: block;
      inline-size: 100%;
      block-size: auto;
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 8px;
    }
    .unavailable,
    .loading {
      padding-block: 24px;
      padding-inline: 12px;
      border: 1px dashed var(--mat-sys-outline-variant);
      border-radius: 8px;
      color: var(--mat-sys-on-surface-variant);
      text-align: center;
    }
    .older {
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .older li {
      padding-block: 4px;
    }
    summary {
      cursor: pointer;
    }
  `,
})
export class CardViewerDialog {
  protected readonly data = inject<CardViewerDialogData>(MAT_DIALOG_DATA);
  private readonly cards = inject(CardsService);
  private readonly locale = inject(LocaleService);
  private readonly destroyRef = inject(DestroyRef);

  protected readonly sideAlt = SIDE_ALT;
  protected readonly newest = this.data.cards[0];
  protected readonly older = this.data.cards.slice(1);
  /** The older cards opened so far: their pictures are asked for once, on first opening. */
  protected readonly opened = signal<ReadonlySet<string>>(new Set());
  /** Each picture asked for, by `cardId/side`: its `data:` URL, or null when it is not there. */
  private readonly pictures = signal<ReadonlyMap<string, string | null>>(new Map());

  constructor() {
    this.load(this.newest);
  }

  protected sidesOf(card: CardOut): FullSide[] {
    return card.has_back ? ['front', 'back'] : ['front'];
  }

  protected pictureState(card: CardOut, side: FullSide): 'loading' | 'missing' | 'ready' {
    const key = `${card.id}/${side}`;
    const pictures = this.pictures();
    if (!pictures.has(key)) return 'loading';
    return pictures.get(key) === null ? 'missing' : 'ready';
  }

  protected picture(card: CardOut, side: FullSide): string {
    return this.pictures().get(`${card.id}/${side}`) ?? '';
  }

  protected scannedOn(card: CardOut): string {
    return formatDate(card.scanned_at, this.locale.locale());
  }

  protected onToggle(card: CardOut, event: Event): void {
    if (!(event.target as HTMLDetailsElement).open || this.opened().has(card.id)) return;
    this.opened.update((opened) => new Set([...opened, card.id]));
    this.load(card);
  }

  private load(card: CardOut): void {
    for (const side of this.sidesOf(card)) {
      this.cards
        .image(this.data.personId, card.id, side)
        .pipe(
          // Not loaded for any reason: shown as unavailable, like a picture that is gone.
          catchError(() => of(null)),
          takeUntilDestroyed(this.destroyRef),
        )
        .subscribe((url) => this.pictures.update((pictures) => new Map(pictures).set(`${card.id}/${side}`, url)));
    }
  }
}
