import { Injectable, inject } from '@angular/core';
import type { CardOut, CardSide } from '@connections/domain-types';
import { Observable, from } from 'rxjs';

import { ApiClient, ApiError } from '../../../core/api.client';
import { toDataUrl } from './card-image';

/** The two 404 codes of a card picture that is not there. */
const GONE_CODES: ReadonlySet<string> = new Set(['card_image_missing', 'not_found']);

/**
 * A person's scanned business cards (`/people/{id}/cards`), admin only. The pictures are fetched
 * through the API with the bearer token (an `<img src>` cannot send it) and handed back as
 * `data:` URLs, the only image source the CSP allows besides our own origin.
 */
@Injectable({ providedIn: 'root' })
export class CardsService {
  private readonly api = inject(ApiClient);

  /** Keeps a scanned upload (from `card_upload_id`) as a card of the person. Repeating it is safe. */
  attach(personId: string, uploadId: string): Observable<CardOut> {
    return this.api.post<CardOut>(`/people/${personId}/cards`, { upload_id: uploadId });
  }

  /** The person's cards, newest first. */
  list(personId: string): Observable<CardOut[]> {
    return this.api.get<CardOut[]>(`/people/${personId}/cards`);
  }

  /** One picture of a card as a `data:` URL, or null when it is gone (404, either code). */
  image(personId: string, cardId: string, side: CardSide): Observable<string | null> {
    return from(this.fetchImage(personId, cardId, side));
  }

  private async fetchImage(personId: string, cardId: string, side: CardSide): Promise<string | null> {
    try {
      const { blob } = await this.api.download(`/people/${personId}/cards/${cardId}/${side}`);
      return await toDataUrl(new Blob([blob], { type: 'image/jpeg' }));
    } catch (error) {
      if (error instanceof ApiError && error.status === 404 && GONE_CODES.has(error.code)) return null;
      throw error;
    }
  }
}
