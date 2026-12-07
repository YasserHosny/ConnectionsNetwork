-- A fourth connection strength, `just_met`, ranked below `weak`.
--
-- Why: a contact added from a scanned business card is someone the owner has only just met, so
-- "weak" overstates the tie. The path weight (4, set in the API) keeps such links the least
-- preferred route. See docs/superpowers/specs for the card scan design.
--
-- This file holds nothing else: Postgres cannot use a new enum value in the transaction that
-- adds it, so anything that references 'just_met' must go in a later migration.
alter type public.connection_strength add value 'just_met' after 'weak';
