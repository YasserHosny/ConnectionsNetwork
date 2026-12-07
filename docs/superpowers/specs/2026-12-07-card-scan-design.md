# Card scan and the "Just met" connection strength

Date: 2026-12-07. Status: design, approved approach A (Claude reads the card image).

Related: `docs/superpowers/specs/2026-11-27-voice-assistant-design.md` (voice add, the Assistant
Gateway), `docs/superpowers/assistant-gateway-followups.md` (decisions so far, section 4),
`docs/operations/assistant-gateway.md` (runbook).

## 1. Intent

The admin often meets people who hand over a card (a business card, a job or service card, or an
employee ID card) and nothing more. Typing the card in is slow, and the existing strengths do not
fit: "weak" means "met once, and they would know who I am", while someone who only gave a card may
not remember the admin at all.

So this design adds two things:

1. **A fourth connection strength, "Just met"** (Arabic "عابرة"): "I have their details, but they may
   not know who I am". It sits below weak.
2. **Card scan:** photograph a card (front, and optionally back) and the Add person form fills itself
   from it. The card photos stay attached to the person, privately, as a thumbnail on their page to
   check before contacting them. Scanning also works from an existing person's page, to attach a
   newer card and update their details.

Success: adding a card-only contact takes a photo and a glance, the form is right without retyping,
and later the admin can look at the card itself.

## 2. Goals, non-goals, anti-goals

Goals:

- "Just met" works everywhere strength works today.
- Scan a card from Add person (new person) and from a person's page (existing person).
- Extract everything on the card that may have value later: fields that exist go into fields, the
  rest into a dated "From the card" block in the private admin notes.
- Keep every scanned card (front and back) attached to the person, newest first, visible only to
  the network's admins.

Non-goals (for now):

- Scanning many cards in a batch, or a card from the contributor link page.
- A structured field for each extra card item (department, employee number, fax...): they go into
  admin notes.
- Using `person.photo_path` (it stays reserved for the person's own photo).
- Search over card contents.
- Editing an existing person by voice or text (the edit page's panel is scan-only).
- Backing up card images.

Anti-goals (a failure even if it works):

- Card images visible to anyone but the network's admins: not to members (not even the person, once
  they claim their profile), not to contributors or through contributor links, not in exports, never
  by public URL.
- The assistant filling a value the card does not show (the "never invent" rule holds; unclear text
  is left out and mentioned in the reply).
- A scan that silently overwrites the existing person: every change is shown, marked, and saved only
  when the admin presses Save.
- Lowering an existing person's strength because a card was scanned.

## 3. Part 1: the "Just met" strength

Ship first; it is independent of scanning.

- **Data:** add `just_met` to the `connection_strength` enum **after** `weak` (`alter type ... add
  value 'just_met' after 'weak'`). The enum order is "strongest first", and `merge_persons` keeps
  `least(k.strength, d.strength)`, so merging keeps the stronger link with no change to that SQL.
- **API:** `Strength` in `people/schemas.py` gains `just_met`; every place that validates strength
  (people, links/contributor payload, the review connect dialog's route) accepts it through the enum.
- **Routes for reaching people:** `graph/paths.py` `WEIGHTS` gains `just_met: 4` (strong 1, normal 2,
  weak 3). A "just met" link is a valid route, the most expensive one.
- **Web:** the strength radio group (Add, Edit, connect dialog, contributor flow) shows a fourth
  option. i18n: en "Just met", ar "عابرة". The help line under strength gains a sentence: "Someone who
  only gave you a card, and may not know who you are: Just met." (Arabic to match.)
- **Ordering/sorting:** lists sorted by strength (`order by c.strength`) put it last automatically.
- **Export:** exports the new value like the others.
- **Voice assistant:** the prompt's strength definition gains `just_met` ("the admin says they only
  got the person's card, or just met them and the person may not know who the admin is"), and the
  ask offers four choices. This is a SYSTEM_PROMPT change, so the voice-add trial runs again before
  shipping (two Sonnet medium runs on the written cases; no regression against 98%). Trial cases
  gain one "just met" sentence. Never mention exceptions in rule 2 (see the project memory note on
  prompt side effects).
- **Existing data:** unchanged. No existing link becomes "just met".

## 4. Part 2: card scan

### 4.1 What the admin sees

**On Add person** (the assistant panel):

```
┌ Tell the assistant about this person ───────────────┐
│ [ text box                                        ] │
│ (عربي|English)  🎤  📷 Scan card            [Send]  │
└─────────────────────────────────────────────────────┘
```

- **Scan card** opens the phone camera (`<input type="file" accept="image/*" capture="environment">`;
  on a desktop it opens a file picker). After the front, the panel offers "Add the back" or "Read
  card". Each photo shows as a small preview with a remove (×).
- **Read card** sends the photo(s); the reply shows under the box like a voice turn, and the form
  fills with the usual "Changed by the assistant" marks. Strength is preselected as **Just met** on
  a new person; the assistant does not ask about strength after a scan unless the admin says how
  they know the person. The admin can keep talking ("قابلته في معرض القاهرة") to add more; the scan
  is one turn of the same conversation.
- On Save, the person is created and the card photos are attached to them.

**On a person's page:**

```
Contact details                     ┌──────────┐
 📞 0100 123 4567                   │  [card]  │  ← newest card thumbnail
 ✉  sara@example.com                │ thumbnail│     tap: full size, front/back,
                                    └──────────┘     older cards
                                    [📷 Scan card]
```

- A thumbnail of the newest card next to the contact details; tapping it opens the full image (front
  and back) and the older cards, newest first, each with its scan date.
- **Scan card** opens the edit form with the assistant panel in **scan-only** mode (the builder
  check's question; the owner took the recommendation by not objecting): a photo in, marked changes
  out. Editing an existing person by voice or text ("change his job to…") is out of scope; on the
  edit page the panel has no text box or mic, only the card controls and the reply. The changes read
  from the card are applied as marked edits:
  - an empty field is filled;
  - a field with a different value is replaced (marked, so it can be undone before saving);
  - new phones, WhatsApp numbers, emails and links are **added**; existing ones are kept;
  - strength is never changed by a scan of an existing person;
  - a new dated "From the card" block is appended to admin notes.
- On Save, the person is updated and the new card attached.

### 4.2 What gets extracted

Into fields: nameAr / nameLatin (as printed, both if the card has both scripts), headline or
profession (the job title), organization, seniority (only when the title states it, as the voice
rules say), contacts (phone, whatsapp when marked, email), socialLinks (website, LinkedIn...), city,
country (only when printed).

Into admin notes, as one block: **everything else printed on the card** (the owner's decision),
including personal identifiers on ID cards:

```
From the card (2026-12-07):
Department: Procurement · Employee no.: 48213 · National ID: 2xxxxxxxxxxxxx · Date of birth:
1988-03-14 · Blood type: O+ · Valid until: 06/2028 · Office: 12 Tahrir St, Dokki · Fax: 02 3333 4444
```

A photo of the person on the card stays in the image (it is not copied to `photo_path`). Note for the
v0.3 members work: a member who claims their own profile can read its admin notes
(`20261119000005_member_visibility.sql`), so they would see what was copied from their own card. The
owner accepted this; it is their own data.

Anything unreadable or ambiguous is left out, and the reply says so ("The second phone number isn't
clear on the card"). The admin can always read the stored image.

### 4.3 The pieces

**Assistant Gateway (images).** The gateway learns image input, for any app, not only Connections:

- `/v1/llm/messages` accepts a user message whose `content` is a list of blocks: text blocks and image
  blocks (`{type: image, media_type: image/jpeg|image/png|image/webp, data: base64}`); plain string
  content keeps working. Images only in the latest user message.
- A use case declares `max_images` (0 by default, so text-only use cases refuse images) and
  `max_image_bytes`.
- Cost: an image's tokens are estimated from its pixel size (`ceil(width × height / 750)`, Anthropic's
  published rule, capped at the provider's resize limit) and added to the input estimate, so reserve,
  caps and the ledger keep working. The gateway reads dimensions from the image header (no full
  decode; reject what it cannot read, like the audio allow-list).
- The body limit for `/v1/llm/messages` grows with the use case's image allowance (base64 is about
  4/3 of the bytes).
- A new use case in `config/*.yaml`: `person_scan` (model and effort from the card trial, starting at
  Sonnet 5.5 medium; `max_images: 2`; `max_image_bytes: 1500000`; `max_output_tokens: 2000`;
  `max_input_chars: 60000`). It shares the app's monthly and per-user caps.
- Logs never contain image data, as they never contain text.

**Connections API.**

- `POST /api/v1/assistant/card-draft` (admin only, rate limited like person-draft): multipart with
  1–2 images plus the same JSON as person-draft (form, history, declined, and `mode: add|update`).
  It sends the images and the shared prompt contract to the gateway with `use_case: person_scan`,
  parses with `parse_draft`, and returns the draft **plus** a `card_upload_id`: the images are held
  server-side (in the bucket, under a pending prefix) so Save can attach them without uploading
  twice.
- On save (`POST /people` and the person update route) an optional `card_upload_ids` list attaches
  pending cards to the person (moves them out of the pending prefix, inserts `person_card` rows).
  Pending uploads not attached within 24 hours are deleted (a cleanup on the next upload or a
  scheduled job; builder's choice).
- `GET /api/v1/people/{id}/cards` lists cards (id, scanned_at, has_back); `GET
  /api/v1/people/{id}/cards/{card_id}/{side}` streams the image (and a `?size=thumb` variant). The
  images are served **through the API**, same origin, so the CSP (`img-src 'self' data:`) does not
  change and no storage URL ever reaches the browser.
- Prompt: the shared contract gains a card section (what to extract, the "From the card" admin-notes
  block, add vs update rules from 4.1, strength `just_met` on add only). The output schema does not
  change. The parse/apply path is the same as voice add.
- Body limits: nginx and `BodySizeLimit` get an exact-location rule for `card-draft` sized for two
  images (about 4 MB; the web resizes first, see below).

**Storage.**

- A private Supabase Storage bucket `person-cards`. Objects are keyed
  `{network_id}/{person_id}/{card_id}/{front|back}.jpg` (pending: `{network_id}/pending/{upload_id}/...`).
- Only the API reads and writes it. How the API authenticates to Storage (a service-role key held
  only by the API, or the admin's own token with storage policies) is the builder's call, under one
  constraint: no key that can read the bucket ever reaches the browser.
- `supabase/config.toml` enables storage locally.
- Table `person_card` (id, network_id, person_id → person on delete cascade, scanned_at, has_back,
  created_by_person_id), with RLS: readable and writable only by the network's admins (not by members,
  including the person themselves after claiming; never through contributor links). The card list
  and image routes are admin-only, like `card-draft`. Not included in exports.
- **Backups:** card images are not backed up for now (the nightly backup dumps the database only, and
  the Supabase Free plan keeps no file backups). After a restore, a `person_card` row may point at a
  missing object: the viewer shows "Image unavailable" and the row's text details are unaffected. The
  runbook gains a note. (Recommendation taken; the owner can ask for bucket backups later.)
- Deleting a person deletes their card objects (the API deletes the objects; the row cascade alone
  would leave files behind). `merge_persons` moves the dropped person's cards to the kept person
  (rows re-pointed; object keys may stay as they are, the row holds the path).

**Web app.**

- Photo capture with resize on the device: draw onto a canvas, longest side ≤ 1600 px, JPEG quality
  about 0.85 (about 200–400 KB). Previews use `data:` URLs (allowed by the CSP).
- The assistant panel gains the Scan card control (Add person, and edit mode when opened from a
  person's page) and sends `card-draft`.
- The person page gains the card thumbnail, the viewer (front/back, older cards) and the Scan card
  button.
- The form's existing `applyAssistantChanges` and marks are reused; the add-to-lists rule for update
  mode lives in the prompt and is re-checked client-side (a scan in update mode never removes an
  existing contact).

### 4.4 Measuring it (the card trial)

Before choosing the model for `person_scan`: 8–12 real cards from the owner (front/back photos,
business, job/service and employee ID cards, Arabic, English and mixed), kept local only like the
voice recordings. Each has expected field values written by hand. The trial runs Haiku 4.5, Sonnet
5.5 (low, medium) and picks the cheapest with 0 invented values and ≥ 90% field accuracy; image cost
per card is reported. The existing trial harness is extended (image cases), not copied.

## 5. Approaches considered

- **A. Claude reads the card image through the gateway (chosen).** Best accuracy on Arabic, mixed
  scripts and layouts (it tells a mobile from an office number and a name from a title), one step,
  and it reuses the prompt contract, caps, ledger and the form's marks. Costs gateway work (image
  input and image cost accounting) and about 2–3 US cents a card.
- **B. OCR in the browser, then text to Claude.** No gateway change, but weak Arabic and decorative
  font accuracy, the layout is lost, about 10 MB of OCR engine in the app, and CSP changes; the photo
  is uploaded for storage anyway, so it gains no privacy. Rejected.
- **C. A dedicated OCR service (Google Vision, Azure), then Claude.** A new vendor, key, account and
  cost, and two steps where A has one; better than B, worse than A. Rejected.

The owner chose A.

## 6. Decided by the owner

- "Just met" is a fourth strength below weak, and it counts as a route for reaching people, the most
  expensive one.
- Card photos are kept, attached to the person (not read-and-discard).
- Extract everything with later value; what has no field goes into admin notes.
- A thumbnail on the person's page, to check details before contacting them.
- Scanning works from an existing person's page too, to attach a card and update details.
- Extract **everything** on the card, including national ID number, date of birth and blood type on
  ID cards, into the admin notes block.
- Approach A.

## 7. Proposals made in the conversation (the owner saw them; open to change)

- Name "Just met" / "عابرة"; cost 4 in routes.
- A scanned new person is preselected as Just met; a scan never lowers an existing strength.
- Up to two photos per card (front and back).
- Images visible to the network's admins only; never members (not even the person), contributors,
  links or exports. (Settled from "only you see them" in the conversation, after the builder check
  asked who "whoever may edit" means once members arrive in v0.3.)
- Every card kept, newest first; the page shows the newest.
- Update rules: fill empty, replace different (marked), add new contacts and links, keep old ones;
  append a dated "From the card" block.
- `photo_path` stays reserved for the person's own photo.
- The edit page's panel is scan-only (no voice/text editing of an existing person).
- No backup of card images for now; a missing image shows "Image unavailable".

## 8. Left to the builder

- How the API authenticates to Storage (under the constraint in 4.3).
- The pending-upload cleanup mechanism.
- Thumbnail generation (on upload, or on request with caching).
- Exact i18n wording beyond the strength labels, and the viewer's layout details.
- How the trial harness carries image cases.
