import { Injectable, inject } from '@angular/core';
import type { Observable } from 'rxjs';

import { ApiClient } from '../../../core/api.client';
import type {
  AssistantStatus,
  CardDraftRequest,
  CardDraftResponse,
  PersonDraftRequest,
  PersonDraftResponse,
  TranscribeResponse,
} from './assistant.model';

/**
 * The voice-add assistant's API (`/assistant/*`). Nothing here keeps what is said or sent: the
 * caller holds the conversation and passes it back in each `draft` call.
 */
@Injectable({ providedIn: 'root' })
export class AssistantService {
  private readonly api = inject(ApiClient);

  /** Whether the assistant can be offered now, and how speech is captured. */
  status(): Observable<AssistantStatus> {
    return this.api.get<AssistantStatus>('/assistant/status');
  }

  /** One turn: the admin's words and the form so far in, the changes to make to the form out. */
  draft(request: PersonDraftRequest): Observable<PersonDraftResponse> {
    return this.api.post<PersonDraftResponse>('/assistant/person-draft', request);
  }

  /** Server speech mode: a recording in, its transcript out. */
  transcribe(audio: Blob): Observable<TranscribeResponse> {
    const body = new FormData();
    body.append('file', audio, 'recording');
    return this.api.post<TranscribeResponse>('/assistant/transcribe', body);
  }

  /**
   * A business card read into the form. The photos go as parts (`front`, optional `back`, `thumb`)
   * and the rest as the JSON `payload`; the answer carries `card_upload_id` for Save to attach.
   */
  scanCard(request: CardDraftRequest, front: Blob, back: Blob | null, thumb: Blob): Observable<CardDraftResponse> {
    const body = new FormData();
    body.append('front', front, 'front.jpg');
    if (back) body.append('back', back, 'back.jpg');
    body.append('thumb', thumb, 'thumb.jpg');
    body.append('payload', JSON.stringify(request));
    return this.api.post<CardDraftResponse>('/assistant/card-draft', body);
  }
}
