import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatDialog } from '@angular/material/dialog';
import { MatIconModule } from '@angular/material/icon';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { TranslatePipe } from '@ngx-translate/core';
import type {
  AlternativePath,
  AvailableFor,
  CardOut,
  ConnectionOut,
  ConnectionPatch,
  PersonOut,
  Seniority,
  SkillOut,
  SocialLinkOut,
  Strength,
} from '@connections/domain-types';
import { catchError, distinctUntilChanged, map, of } from 'rxjs';

import { ApiClient, toApiError } from '../../core/api.client';
import { AuthService } from '../../core/auth.service';
import { IsolatePipe, isolate } from '../../core/bidi';
import { LocaleService } from '../../core/locale.service';
import { relativeTime } from '../../core/relative-time';
import { ConfirmDialog, type ConfirmDialogData } from '../../layout/confirm.dialog';
import { ConnectDialog, type ConnectDialogData } from '../review/connect.dialog';
import { PathLineComponent } from '../search/path-line.component';
import { webHref } from './social-links';
import { AssistantService } from './assistant/assistant.service';
import { CardViewerDialog, type CardViewerDialogData } from './cards/card-viewer.dialog';
import { CardsService } from './cards/cards.service';
import { ContactListComponent } from './contact-list.component';
import { DeletePersonDialog } from './delete-person.dialog';
import { actionErrorKey } from './person-errors';
import {
  AVAILABLE_FOR_OPTIONS,
  SENIORITY_OPTIONS,
  SKILL_LEVEL_OPTIONS,
  SOCIAL_KIND_OPTIONS,
  STRENGTH_OPTIONS,
  labelKeyOf,
} from './person-form.model';

type LoadState = 'loading' | 'ready' | 'notFound' | 'failed';
type PathsState = 'loading' | 'ready' | 'failed';
type Busy = 'confirm' | 'delete' | 'connection';

/** The best path plus up to three alternatives: one request answers both. */
const PATH_COUNT = 4;

/**
 * A person (`/people/:id`, spec 8.7): the profile, their one-hop connections (each leads to that
 * person), the path from the admin, and edit, confirm and delete. The component is reused when
 * the admin follows a connection, so it reloads whenever the id in the route changes.
 *
 * Connections are managed here too: add one to anyone already in the network (the admin unless
 * someone else is chosen), change a connection's strength, or remove one after a confirmation.
 * After each change the person and the paths are fetched again, since paths may have moved.
 *
 * The newest scanned business card shows as a thumbnail beside the contact details (admins only,
 * like the API); it opens the card viewer. "Scan card" goes to Edit person with only the card
 * controls, offered only while the assistant is available. Cards that cannot be listed leave the
 * page as it is, without a card area.
 */
@Component({
  selector: 'app-person-page',
  imports: [
    MatButtonModule,
    MatIconModule,
    RouterLink,
    TranslatePipe,
    IsolatePipe,
    PathLineComponent,
    ContactListComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @switch (state()) {
      @case ('loading') {
        <p role="status">{{ 'common.loading' | translate }}</p>
      }
      @case ('notFound') {
        <p class="error" role="alert">{{ 'person.errors.notFound' | translate }}</p>
        <a mat-stroked-button class="back-to-search" routerLink="/search">{{ 'person.view.backToSearch' | translate }}</a>
      }
      @case ('failed') {
        <p class="error" role="alert">{{ 'person.view.loadFailed' | translate }}</p>
        <button mat-stroked-button type="button" class="retry" (click)="load()">
          {{ 'common.retry' | translate }}
        </button>
      }
      @case ('ready') {
        @if (person(); as p) {
          @if (justAdded()) {
            <p class="just-added" role="status">
              <span>{{ 'person.saved' | translate: { name: (p.display_name | isolate) } }}</span>
              <a mat-stroked-button routerLink="/add">{{ 'person.duplicates.addAnother' | translate }}</a>
            </p>
          }
          <!-- After a quick add, or a save on Edit person, that scanned a card it could not attach. -->
          @if (cardAttachFailedKey(); as key) {
            <p class="card-attach-failed" role="alert">{{ key | translate }}</p>
          }
          <header class="header">
            <h1 dir="auto">{{ p.display_name }}</h1>
            @if (p.name_ar && p.name_latin) {
              <p class="other-name" dir="auto">{{ p.name_latin }}</p>
            }
            @if (p.is_stale) {
              <span class="stale-badge">{{ 'person.stale' | translate }}</span>
            }
          </header>

          <p class="summary">{{ summary() }}</p>
          <p class="confirmed-ago">{{ 'person.lastConfirmed' | translate: { when: confirmedAgo() } }}</p>

          <div class="actions">
            <a mat-stroked-button class="edit" [routerLink]="['/people', p.id, 'edit']">
              {{ 'person.view.edit' | translate }}
            </a>
            @if (scanAvailable()) {
              <a mat-stroked-button class="scan-card" [routerLink]="['/people', p.id, 'edit']" [queryParams]="{ scan: 1 }">
                {{ 'person.cards.scan' | translate }}
              </a>
            }
            <button mat-stroked-button type="button" class="confirm" [disabled]="busy()" (click)="confirm()">
              {{ (busy() === 'confirm' ? 'person.view.confirming' : 'person.view.confirm') | translate }}
            </button>
            <button mat-stroked-button type="button" class="delete danger" [disabled]="busy()" (click)="remove()">
              {{ (busy() === 'delete' ? 'person.view.deleting' : 'person.view.delete') | translate }}
            </button>
          </div>
          @if (confirmed()) {
            <p class="confirmed" role="status">{{ 'person.view.confirmed' | translate }}</p>
          }
          @if (actionError(); as key) {
            <p class="action-error error" role="alert">{{ key | translate }}</p>
          }

          <div class="columns">
            <section class="profile">
              @if (p.seniority; as seniority) {
                <h2>{{ 'person.form.seniority' | translate }}</h2>
                <p class="seniority">{{ seniorityKey(seniority) | translate }}</p>
              }

              @if (p.available_for.length) {
                <h2>{{ 'person.form.availableFor' | translate }}</h2>
                <ul class="chips">
                  @for (item of p.available_for; track item) {
                    <li class="chip">{{ availableKey(item) | translate }}</li>
                  }
                </ul>
              }

              @if (p.skills.length) {
                <h2>{{ 'person.form.skills' | translate }}</h2>
                <ul class="chips">
                  @for (skill of p.skills; track skill.tag_id) {
                    <li class="chip">
                      {{ skill.label }}
                      @if (levelKey(skill); as key) {
                        <span>({{ key | translate }})</span>
                      }
                    </li>
                  }
                </ul>
              }

              @if (p.industries.length) {
                <h2>{{ 'person.form.industries' | translate }}</h2>
                <ul class="chips">
                  @for (industry of p.industries; track industry.tag_id) {
                    <li class="chip">{{ industry.label }}</li>
                  }
                </ul>
              }

              <h2>{{ 'person.form.contacts' | translate }}</h2>
              <app-contact-list class="contacts" [contacts]="p.contacts" />

              @if (cards()[0]; as card) {
                <div class="cards">
                  <h2>{{ 'person.cards.title' | translate }}</h2>
                  <!-- Named for what it does; while there is no picture, its state is its description. -->
                  <button
                    type="button"
                    class="card-thumb"
                    [attr.aria-label]="'person.cards.open' | translate"
                    [attr.aria-describedby]="thumb() ? null : 'card-thumb-status'"
                    (click)="openCards()"
                  >
                    @if (thumb(); as src) {
                      <img [src]="src" [alt]="'person.cards.thumbAlt' | translate" />
                    } @else if (thumb() === null) {
                      <span id="card-thumb-status" class="card-unavailable">{{ 'person.cards.unavailable' | translate }}</span>
                    } @else {
                      <span id="card-thumb-status" class="card-loading">{{ 'common.loading' | translate }}</span>
                    }
                  </button>
                </div>
              }

              @if (p.social_links.length) {
                <h2>{{ 'person.form.socialLinks' | translate }}</h2>
                <ul class="links">
                  @for (link of p.social_links; track link.id) {
                    <li>
                      <span class="kind">{{ socialKey(link) | translate }}</span>
                      <a dir="ltr" [attr.href]="href(link)" target="_blank" rel="noopener noreferrer">{{ link.url }}</a>
                    </li>
                  }
                </ul>
              }

              @if (p.admin_notes) {
                <h2>{{ 'person.form.adminNotes' | translate }}</h2>
                <p class="notes" dir="auto">{{ p.admin_notes }}</p>
              }
            </section>

            <section class="network">
              <h2>{{ 'person.view.pathTitle' | translate }}</h2>
              @if (isSelf()) {
                <p class="is-you">{{ 'person.view.isYou' | translate }}</p>
              } @else {
                @switch (pathsState()) {
                  @case ('loading') {
                    <p>{{ 'common.loading' | translate }}</p>
                  }
                  @case ('failed') {
                    <p class="paths-error error" role="alert">{{ 'person.view.pathsFailed' | translate }}</p>
                  }
                  @case ('ready') {
                    @if (bestPath(); as best) {
                      <div class="best-path">
                        <app-path-line [path]="best.path" />
                        <span class="steps">{{ 'search.path.steps' | translate: { count: best.path.length - 1 } }}</span>
                      </div>
                      @if (alternatives().length) {
                        <button
                          mat-button
                          type="button"
                          class="toggle-alternatives"
                          [attr.aria-expanded]="showAlternatives()"
                          (click)="showAlternatives.set(!showAlternatives())"
                        >
                          {{ (showAlternatives() ? 'person.view.hideAlternatives' : 'person.view.alternatives') | translate }}
                        </button>
                        @if (showAlternatives()) {
                          <ul class="alternatives">
                            @for (alt of alternatives(); track $index) {
                              <li><app-path-line [path]="alt.path" /></li>
                            }
                          </ul>
                        }
                      }
                    } @else {
                      <p class="no-path">{{ 'person.view.noPath' | translate }}</p>
                    }
                  }
                }
              }

              <div class="connections-head">
                <h2>{{ 'person.view.connections' | translate }}</h2>
                <button
                  mat-stroked-button
                  type="button"
                  class="add-connection"
                  [disabled]="busy()"
                  (click)="addConnection()"
                >
                  {{ 'person.view.addConnection' | translate }}
                </button>
              </div>
              @if (connectionNotice(); as key) {
                <p class="connection-notice" role="status">{{ key | translate }}</p>
              }
              @if (p.connections.length) {
                <ul class="connections">
                  @for (connection of p.connections; track connection.id) {
                    <li>
                      <a [routerLink]="['/people', connection.person_id]" dir="auto">{{
                        isMine(connection) ? ('search.path.you' | translate) : connection.display_name
                      }}</a>
                      <select
                        class="connection-strength"
                        [disabled]="busy()"
                        [attr.aria-label]="
                          isMine(connection)
                            ? ('person.view.connectionStrengthOwn' | translate)
                            : ('person.view.connectionStrength' | translate: { name: (connection.display_name | isolate) })
                        "
                        (change)="changeStrength(connection, $event)"
                      >
                        @for (option of strengths; track option.value) {
                          <option [value]="option.value" [selected]="option.value === connection.strength">
                            {{ option.labelKey | translate }}
                          </option>
                        }
                      </select>
                      @if (connection.note) {
                        <span class="note" dir="auto">{{ connection.note }}</span>
                      }
                      <button
                        mat-icon-button
                        type="button"
                        class="remove-connection"
                        [disabled]="busy()"
                        [attr.aria-label]="
                          isMine(connection)
                            ? ('person.view.removeOwnConnection' | translate)
                            : ('person.view.removeConnection' | translate: { name: (connection.display_name | isolate) })
                        "
                        (click)="removeConnection(connection)"
                      >
                        <mat-icon aria-hidden="true">link_off</mat-icon>
                      </button>
                    </li>
                  }
                </ul>
              } @else {
                <p class="none">{{ 'person.view.noConnections' | translate }}</p>
              }
            </section>
          </div>
        }
      }
    }
  `,
  styles: `
    .card-thumb {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-inline-size: 120px;
      min-block-size: 72px;
      padding: 0;
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 8px;
      background: var(--mat-sys-surface-container-low);
      color: var(--mat-sys-on-surface-variant);
      font: var(--mat-sys-body-small);
      cursor: pointer;
      overflow: hidden;
    }
    .card-thumb:focus-visible {
      outline: 2px solid var(--mat-sys-primary);
      outline-offset: 2px;
    }
    .card-thumb img {
      display: block;
      block-size: 96px;
      inline-size: auto;
      max-inline-size: 200px;
    }
    .card-unavailable,
    .card-loading {
      padding-inline: 12px;
    }
    .card-attach-failed {
      margin-block: 0 16px;
      color: var(--mat-sys-error);
    }
    .just-added {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px 16px;
      margin-block: 0 16px;
      padding: 8px 16px;
      border-radius: 12px;
      background: var(--mat-sys-secondary-container);
      color: var(--mat-sys-on-secondary-container);
    }
    :host {
      display: block;
      max-inline-size: 1100px;
    }
    .header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 4px 12px;
    }
    h1 {
      margin: 0;
    }
    h2 {
      margin-block: 16px 6px;
      font: var(--mat-sys-title-small);
    }
    p {
      margin: 0;
    }
    .other-name,
    .summary,
    .confirmed-ago,
    .kind,
    .note,
    .none,
    .steps {
      color: var(--mat-sys-on-surface-variant);
    }
    .stale-badge {
      padding-block: 2px;
      padding-inline: 8px;
      border-radius: 8px;
      background: var(--mat-sys-error-container);
      color: var(--mat-sys-on-error-container);
      font: var(--mat-sys-label-small);
    }
    .actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-block: 16px 8px;
    }
    /* Away from Edit and Confirm, so a quick tap never lands on it by mistake. */
    .actions .delete {
      margin-inline-start: auto;
    }
    .error {
      color: var(--mat-sys-error);
    }
    .columns {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 8px 32px;
    }
    /* One column on a phone: the path (who introduces me) comes before the profile details. */
    @media (max-width: 719px) {
      .network {
        order: -1;
      }
    }
    .chips,
    .links,
    .connections,
    .alternatives {
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .chips {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }
    .chip {
      padding-block: 2px;
      padding-inline: 10px;
      border-radius: 8px;
      background: var(--mat-sys-secondary-container);
      color: var(--mat-sys-on-secondary-container);
      font: var(--mat-sys-label-large);
    }
    .links li,
    .connections li {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 4px 10px;
      padding-block: 4px;
    }
    .alternatives {
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .best-path {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 4px 16px;
    }
    .no-path,
    .is-you {
      font-weight: 600;
    }
    .notes {
      white-space: pre-wrap;
    }
    .connections-head {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-block-start: 16px;
    }
    .connections-head h2 {
      margin-block: 0;
    }
    .connections li {
      align-items: center;
    }
    .connection-strength {
      padding-block: 4px;
      padding-inline: 8px;
      border: 1px solid var(--mat-sys-outline-variant);
      border-radius: 8px;
      background: var(--mat-sys-secondary-container);
      color: var(--mat-sys-on-secondary-container);
      font: var(--mat-sys-label-large);
    }
    .connection-notice {
      margin-block: 4px;
      color: var(--mat-sys-on-surface-variant);
    }
  `,
})
export class PersonPage {
  private readonly api = inject(ApiClient);
  private readonly router = inject(Router);
  private readonly dialog = inject(MatDialog);
  private readonly auth = inject(AuthService);
  private readonly locale = inject(LocaleService);
  private readonly cardsService = inject(CardsService);
  /** "Scan card" leads to the assistant's card controls: offered only while they can be used. */
  protected readonly scanAvailable = signal(false);

  protected readonly id = signal('');
  protected readonly state = signal<LoadState>('loading');
  protected readonly person = signal<PersonOut | null>(null);
  protected readonly pathsState = signal<PathsState>('loading');
  protected readonly paths = signal<AlternativePath[]>([]);
  protected readonly showAlternatives = signal(false);
  protected readonly busy = signal<Busy | null>(null);
  protected readonly confirmed = signal(false);
  protected readonly actionError = signal<string | null>(null);
  /** What just happened to a connection (added, updated, removed), as an i18n key. */
  protected readonly connectionNotice = signal<string | null>(null);
  protected readonly strengths = STRENGTH_OPTIONS;

  protected readonly isSelf = computed(() => this.id() === this.auth.personId());
  protected readonly bestPath = computed(() => this.paths()[0] ?? null);
  protected readonly alternatives = computed(() => this.paths().slice(1));
  protected readonly confirmedAgo = computed(() => {
    const person = this.person();
    return person ? relativeTime(person.last_confirmed_at, this.locale.locale()) : '';
  });
  protected readonly summary = computed(() => {
    const person = this.person();
    if (!person) return '';
    return [
      person.headline,
      person.organization,
      person.profession,
      person.city,
      person.country,
    ]
      .filter(Boolean)
      .join(' · ');
  });

  protected readonly justAdded = signal(false);
  /** A quick add or an edit saved the person but could not attach a card it scanned: what to say. */
  protected readonly cardAttachFailedKey = signal<string | null>(null);
  /** The person's scanned cards, newest first; none until listed (or when listing fails). */
  protected readonly cards = signal<CardOut[]>([]);
  /** The newest card's thumbnail: a `data:` URL, null when it is gone, undefined while loading. */
  protected readonly thumb = signal<string | null | undefined>(undefined);

  constructor() {
    inject(AssistantService)
      .status()
      .pipe(
        catchError(() => of(null)),
        takeUntilDestroyed(),
      )
      .subscribe((status) => this.scanAvailable.set(status?.available === true));
    inject(ActivatedRoute)
      .paramMap.pipe(
        map((params) => params.get('id') ?? ''),
        distinctUntilChanged(),
        takeUntilDestroyed(),
      )
      .subscribe((id) => {
        this.id.set(id);
        // Arrived from a quick add: offer the next one (not after a reload, or opening it later).
        const state = this.router.currentNavigation()?.extras.state;
        this.justAdded.set(state?.['justAdded'] === true);
        this.cardAttachFailedKey.set(
          state?.['cardAttachFailedAfterEdit'] === true
            ? 'person.edit.attachFailed'
            : state?.['cardAttachFailed'] === true
              ? 'person.assistant.scan.attachFailed'
              : null,
        );
        this.load();
      });
  }

  protected load(): void {
    const id = this.id();
    // A response for a person the admin has already left is ignored.
    const current = () => this.id() === id;

    this.state.set('loading');
    this.person.set(null);
    this.paths.set([]);
    this.showAlternatives.set(false);
    this.confirmed.set(false);
    this.actionError.set(null);
    this.connectionNotice.set(null);
    this.cards.set([]);
    this.thumb.set(undefined);

    this.api.get<PersonOut>(this.path(id)).subscribe({
      next: (person) => {
        if (!current()) return;
        this.person.set(person);
        this.state.set('ready');
        this.loadCards(id);
      },
      error: (failure: unknown) => {
        if (!current()) return;
        // A malformed id (422) can never load either: say not found, not "try again".
        const code = toApiError(failure).code;
        this.state.set(code === 'not_found' || code.startsWith('validation.') ? 'notFound' : 'failed');
      },
    });
    this.pathsState.set('loading');
    this.fetchPaths(id);
  }

  /**
   * After a connection changed: the person (their connections) and the paths again, keeping the
   * page on screen. A failure leaves what is shown; the paths say so if they could not reload.
   */
  private refresh(): void {
    const id = this.id();
    this.api.get<PersonOut>(this.path(id)).subscribe({
      next: (person) => {
        if (this.id() === id) this.person.set(person);
      },
      error: () => undefined,
    });
    this.fetchPaths(id);
  }

  private fetchPaths(id: string): void {
    const current = () => this.id() === id;
    if (this.isSelf()) {
      // The path from you to you is just you; there is nothing to ask for.
      this.pathsState.set('ready');
      return;
    }
    this.api.get<AlternativePath[]>(`${this.path(id)}/paths`, { k: PATH_COUNT }).subscribe({
      next: (paths) => {
        if (!current()) return;
        this.paths.set(paths);
        this.pathsState.set('ready');
      },
      error: () => {
        if (current()) this.pathsState.set('failed');
      },
    });
  }

  /** The cards, then the newest one's thumbnail. A failure only leaves the card area out. */
  private loadCards(id: string): void {
    const current = () => this.id() === id;
    this.cardsService.list(id).subscribe({
      next: (cards) => {
        if (!current()) return;
        this.cards.set(cards);
        if (!cards.length) return;
        this.cardsService.image(id, cards[0].id, 'thumb').subscribe({
          next: (url) => {
            if (current()) this.thumb.set(url);
          },
          error: () => {
            if (current()) this.thumb.set(null);
          },
        });
      },
      error: () => undefined,
    });
  }

  protected openCards(): void {
    const cards = this.cards();
    if (!cards.length) return;
    const data: CardViewerDialogData = { personId: this.id(), cards };
    this.dialog.open(CardViewerDialog, { data, width: '720px', maxWidth: 'calc(100vw - 32px)' });
  }

  protected confirm(): void {
    const id = this.id();
    this.begin('confirm');
    this.api.post<PersonOut>(`${this.path(id)}/confirm`).subscribe({
      next: (person) => {
        this.busy.set(null);
        if (this.id() !== id) return;
        this.person.set(person);
        this.confirmed.set(true);
      },
      error: (failure: unknown) => this.fail(failure),
    });
  }

  protected addConnection(): void {
    const person = this.person();
    if (!person) return;
    const data: ConnectDialogData = { person: { id: person.id, name: person.display_name } };
    this.dialog
      .open(ConnectDialog, { data })
      .afterClosed()
      .subscribe((added: boolean | undefined) => {
        if (added !== true) return;
        this.actionError.set(null);
        this.connectionNotice.set('person.view.connectionAdded');
        this.refresh();
      });
  }

  protected changeStrength(connection: ConnectionOut, event: Event): void {
    const select = event.target as HTMLSelectElement;
    const strength = select.value as Strength;
    if (strength === connection.strength) return;
    const body: ConnectionPatch = { strength };
    this.beginConnection();
    this.api.patch(`/connections/${encodeURIComponent(connection.id)}`, body).subscribe({
      next: () => this.connectionChanged('person.view.connectionUpdated'),
      error: (failure: unknown) => {
        this.fail(failure);
        // Nothing changed: show the stored strength again, not the one that was chosen.
        select.value = connection.strength;
      },
    });
  }

  /** The admin's own connection to this person: shown as "You", as in the path line. */
  protected isMine(connection: ConnectionOut): boolean {
    return connection.person_id === this.auth.personId();
  }

  protected removeConnection(connection: ConnectionOut): void {
    // Your own connection is asked about in your words, naming the person on this page.
    const mine = this.isMine(connection);
    const data: ConfirmDialogData = {
      titleKey: mine ? 'person.view.removeOwnConnectionDialog.title' : 'person.view.removeConnectionDialog.title',
      bodyKey: mine ? 'person.view.removeOwnConnectionDialog.body' : 'person.view.removeConnectionDialog.body',
      confirmKey: 'person.view.removeConnectionDialog.confirm',
      params: { name: isolate(mine ? (this.person()?.display_name ?? '') : connection.display_name) },
      destructive: true,
    };
    this.dialog
      .open(ConfirmDialog, { data })
      .afterClosed()
      .subscribe((confirmed: boolean | undefined) => {
        if (confirmed !== true) return;
        this.beginConnection();
        this.api.delete(`/connections/${encodeURIComponent(connection.id)}`).subscribe({
          next: () => this.connectionChanged('person.view.connectionRemoved'),
          error: (failure: unknown) => this.fail(failure),
        });
      });
  }

  protected remove(): void {
    const person = this.person();
    if (!person) return;
    this.dialog
      .open(DeletePersonDialog, { data: { name: person.display_name } })
      .afterClosed()
      .subscribe((confirmed: boolean | undefined) => {
        if (confirmed === true) this.deletePerson(person.id);
      });
  }

  protected availableKey(item: AvailableFor): string {
    return labelKeyOf(AVAILABLE_FOR_OPTIONS, item);
  }

  protected seniorityKey(seniority: Seniority): string {
    return labelKeyOf(SENIORITY_OPTIONS, seniority);
  }

  protected levelKey(skill: SkillOut): string | null {
    return skill.level ? labelKeyOf(SKILL_LEVEL_OPTIONS, skill.level) : null;
  }

  protected socialKey(link: SocialLinkOut): string {
    return labelKeyOf(SOCIAL_KIND_OPTIONS, link.kind);
  }

  /** A social link as a link to open: a URL without a scheme is a web address, never an app path. */
  protected href(link: SocialLinkOut): string | null {
    return webHref(link.url);
  }

  private beginConnection(): void {
    this.busy.set('connection');
    this.actionError.set(null);
    this.connectionNotice.set(null);
  }

  private connectionChanged(noticeKey: string): void {
    this.busy.set(null);
    this.connectionNotice.set(noticeKey);
    this.refresh();
  }

  private deletePerson(id: string): void {
    this.begin('delete');
    this.api.delete(this.path(id)).subscribe({
      next: () => {
        this.busy.set(null);
        void this.router.navigateByUrl('/search');
      },
      error: (failure: unknown) => this.fail(failure),
    });
  }

  private begin(action: Busy): void {
    this.busy.set(action);
    this.confirmed.set(false);
    this.actionError.set(null);
  }

  private fail(failure: unknown): void {
    this.busy.set(null);
    this.actionError.set(actionErrorKey(toApiError(failure)));
  }

  private path(id: string): string {
    return `/people/${encodeURIComponent(id)}`;
  }
}
