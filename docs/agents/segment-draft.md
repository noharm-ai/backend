# Segment Draft (`POST /public/segment-draft/load`, `/save`)

Deciding which department goes into which segment is part of a schema's initial configuration, and the hospital knows its departments better than the NoHarm staff. The admin project generates a link (page Segmentos → "Link para o hospital"); someone at the hospital opens it (public page `/configurar-segmentos#<token>` of the frontend, **no login** — the schema may not have a user yet), groups the departments into segments and **sends a draft** (one per link). Nothing in `segmento`/`segmentosetor` changes here: the NoHarm staff reviews the draft on the admin's Segmentos page and applies it (or discards it). `segment_draft_service` answers the page; it is deliberately undecorated (no `@has_permission`) and its routes use `@public_endpoint`: the token of the link, posted in the JSON body, is the credential.

## Contract with admin and frontend (⚠ change together with `noharm-ai/admin` and `noharm-ai/frontend`)

Every side meets in `public.schema_config_audit`, `tp_audit = 13` (`SchemaConfigAuditTypeEnum.SEGMENT_DRAFT`, same code in admin's enum). No table of its own, no secret shared between the two backends.

| row | written by | `extra` |
|---|---|---|
| link | admin (`POST /api/segments/draft-link`) | `action = create_segment_draft_link`, `token_hash` (sha256 hex of the secret), `expires_at` (ISO 8601 UTC) |
| revoked | admin (`POST /api/segments/draft-link/revoke`) | `action = revoke_segment_draft_link`, `link_id` |
| draft | backend, every save of the page | `action = segment_draft`, `link_id`, `version = 1`, `segments`, `assignments`, `note` (below) |
| applied | admin, when the staff applies a draft | `action = apply_segment_draft`, `draft_id`, `link_id`, and a summary (`created`, `renamed`, `moved`) |
| discarded | admin, when the staff discards a draft | `action = discard_segment_draft`, `draft_id`, `link_id` |

- **Token** = `<id of the link row>-<secret>`, `secret = secrets.token_hex(24)` (48 hex). Only the hash is stored; the id finds the row by primary key and the secret is compared in constant time. Same format as the getname validation link
- **One live link per schema**: a link is dead once any newer `create_segment_draft_link` or `revoke_segment_draft_link` row of its schema exists (`segment_draft_repository.is_superseded`). Generating a link revokes the previous one; the staff revokes the current one without a new one on the Segmentos page. A leaked link can always be cancelled
- **A link dies** when it expires (`LINK_VALIDITY_DAYS = 7`, set by admin), when it is superseded (above) or once it has sent its draft: **a link sends one draft** (`MAX_SAVES = 1`; admin's `LINK_MAX_SAVES` must match), so the page's save is a final send, and a change after it asks the NoHarm staff for a new link. A refused save (400, 409) spends nothing. Expired, revoked and spent are told apart (`reason`: `expired` / `revoked` / `exhausted`) only to who holds the right secret; anything else is `valid: false` with HTTP 200. The draft outlives its link: a new link continues it (pending draft, below)
- **Pending draft** of a schema = its newest `segment_draft` row whose id is greater than the id of its newest `apply_segment_draft` / `discard_segment_draft` row. Both backends compute it the same way: the page starts from it (whatever link saved it, so a new link continues the work of an expired one), admin shows it. No pending draft → the page starts from the current configuration
- **Draft body** (`version = 1`):
  - `segments: [{key, id, name}]` — every segment the draft keeps or creates. `key` is the page's handle (`^[a-z0-9_-]{1,24}$`, unique in the draft); `id` is the `segmento.idsegmento` of an existing segment, `null` for a new one; `name` is 1–250 chars (`segmento.nome` is `varchar(250)`), unique in the draft ignoring case and surrounding spaces. An existing segment left out of `segments` is one the hospital **removed**
  - **Names come from a catalog** (`segment_draft_service.SEGMENT_CATALOG`, sent to the page as `catalog: [{name, standard}]`): a new segment is named `Adulto` or `Pediátrico` (standard: where a schema with no segment starts) or `Quimioterápico`, `Ambulatorial`, `Adulto Crítico`, `Neonatologia` (optional: the page warns that they need departments with enough patients and prescription history for reliable scores). An existing segment keeps its current name or takes a catalog name. The page never types a name; the backend refuses any other (400), and a saved draft with one is served without it (`_draft_view`)
  - `assignments: [{idHospital, idDepartment, segment}]` — **every department the page showed**, each once, `segment` a key of `segments` or `null` (no segment). A department the page never saw (created after the draft was saved) is not in the list, and applying leaves it as it is
  - `note` — free text for the NoHarm staff, up to 2000 chars, or `null`
- **One segment per department**: `segmentosetor` has a unique index on `(fkhospital, fksetor)`; the draft maps each department to one key, never to two
- **The token never travels in a path**: the link admin hands out is `<app>/configurar-segmentos#<token>` (a fragment, which the browser sends nowhere — not to the static host, not to CloudWatch RUM), and the page posts it in the JSON body (`{"token": ...}`, read by `decorators/public_endpoint_decorator.link_request`): `POST /public/segment-draft/load` (`{token}`) and `POST /public/segment-draft/save` (`{token, baseDraftId, segments, assignments, note}`). A path or a query string is written to access logs and to the browser's telemetry, and anyone reading those could open the page. Not a custom header either: the API gateway of the environment does not let one through

## Applying (admin, documented here because it defines what a draft means)

In one transaction, for the pending draft only (`draft_id` must still be the pending one: 409 otherwise):

- a segment with `id = null` is created (`segmento`), with the type / CPOE flags / origin segment the staff chooses at apply time (the origin's drug attributes, outliers, conversions and exams are copied, as on "Novo Segmento"; mandatory when the schema already has a segment)
- an existing segment whose name changed is renamed
- **a removed segment is never deleted** (prescriptions, scores and attributes reference it): it only loses the departments the draft moved away from it
- each department of `assignments` ends up in exactly the segment the draft says (its `segmentosetor` row is deleted and, unless `segment` is `null`, inserted again); departments not in `assignments` are not touched
- an `id` in the draft that no longer exists in `segmento` fails the apply (409: the hospital worked on a configuration that changed); a department of the draft that no longer exists in `setor` is skipped and reported

## Rules (this backend)

- **The audit table is INSERT only** (the application's database user has no `UPDATE` on it): every save is a new row, the newest wins. Saves of one link queue on a transaction-scoped advisory lock (`segment_draft_repository.lock_link`), as the getname validation does, so the count against `MAX_SAVES` holds; then the saves of the whole schema queue on a second one (`lock_schema`, always taken after the link's), so the check of the pending draft and the insert of the new one are never interleaved, and the link is checked again for a revocation under it. Admin's apply, discard, new link and revoke take that same schema lock (same key, `segment-draft-schema:<schema>` with `hashtextextended(..., 0)`): a save never lands while an apply decides which draft is pending. Change the key on both sides or not at all
- **What the page receives** (`get_draft`): the schema's hospitals, departments (`setor`) and segments (`segmento`, with their departments from `segmentosetor`), plus the pending draft. Department and segment names only — never prescription or patient data: the page is anonymous
- **Schema of the queries**: the schema is known only after the link (a public table) was read; each query of the schema's tables is translated (`execution_options(schema_translate_map=...)`). Don't call `dbSession.setSchema` there
- **The draft is served against the schema as it is now** (`_draft_view`): a segment of the draft whose `id` no longer exists is left out and its departments come back with no segment, and a department that no longer exists is left out — otherwise every save would be refused and reloading would not help. The row itself is never changed
- **Receipt validation** (`save_draft`): everything comes from an anonymous browser. The request model bounds sizes (`MAX_SEGMENTS` 100, `MAX_ASSIGNMENTS` 10000) and formats; the service checks against the schema that every `id` is one of its segments, every department exists, no department appears twice, every `segment` key is in `segments`, keys and names are unique. A draft that fails any of these is refused with 400 and nothing is saved
- **A save carries a base** (`baseDraftId`, the pending draft the page started from, or `null`): when another save became the pending draft meanwhile (two people with links of the same schema), the save is refused with 409 and the page asks the person to reload, so nobody overwrites a draft they never saw
- Tests: `tests/integration/test_segment_draft.py`; the page: `tests/mocked/segmentDraft/` in the frontend
