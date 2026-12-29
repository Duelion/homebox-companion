# Frontend architecture

The frontend is a SvelteKit 3 app using Svelte 5 runes and Tailwind CSS 4. Pages
coordinate user interaction and delegate durable workflow state and operations
to services. This guide records conventions visible in the current code; it is
intended for contributors changing the frontend.

## Build and imports

`frontend/vite.config.ts` configures SvelteKit and the static adapter. The
production build writes an `index.html` fallback for routes served by Companion.
Use `#lib/...` for imports from `src/lib`. Keep the import mapping in
`package.json` aligned with the TypeScript paths in `tsconfig.json`.
Read the current page from `$app/state` and browser flags from `$app/env`.

## Workflow state and ownership

`scanWorkflow` coordinates capture, analysis, review, submission, and
persistence. Its `state` getter exposes a stable frozen view with recursively
readonly types. Components should derive values from that view and make changes
through workflow methods, rather than mutating values from the view. Phase
services own their respective state and operations; for example,
`CaptureService` manages captured images and `ReviewService` manages detected
and confirmed items.

Only the capture phase can start a new analysis. A history visit to Capture
during review shows a read-only preview. Confirmation and submission return
to Summary. Changing the location of a live scan keeps its photos and skips
the recovery prompt. Each analysis reads the current default tag. Cards
without detections remain available for retry.

`ScanWorkflow` persists state to IndexedDB through `ScanPersistence`.
Methods that change capture options or review drafts schedule a debounced
save. Phase transitions await a checkpoint. When adding a mutation, choose
the appropriate save at the point of change. The page unload flush is best
effort. A stale tab cannot replace or discard a newer saved revision.

Review rows reference captured originals by photo ID and store additional
review-only files inline. Recovery also accepts older drafts with inline
originals or compressed images. An empty photo list records an explicit
removal. Recovery only transfers preview URLs to the workflow once the full
draft is valid and the context is current.

Submission saves a row key before each create and the Homebox ID before
uploading photos. After the first full save, checkpoints update only the
submission progress. Recovery checks receipts for interrupted creates.
Incomplete items keep their warnings and draft photos available for download.
Resuming that draft lets the user inspect results without recreating saved
items. The usual seven-day draft expiry applies.

`CaptureService` revokes previews on removal, promotion and reset. Components
clean up their own temporary URLs on destroy. `locationNavigator.saveLocation`
refreshes the location cache and calls `scanWorkflow.setLocation` when
the selected location changes.

The review page edits a draft owned by `ReviewService`.
Its effect resets the draft when the current item changes, and invalidates
pending `ReviewEditor` work at that boundary. The editor also invalidates work
when the page is destroyed. Async editor results must be guarded by the
editor's current-operation state so an older response cannot overwrite a newer
draft.

## Svelte state and effects

Use `$derived` for values that stay coupled to props or shared state, such as
page values derived from `workflow.state`. If a prop-backed value needs a
local override, use a writable derived value so it follows new props until the
user changes it; after reassignment, it keeps that override until a dependency
changes, at which point it derives again. Use independent `$state` for genuine
drafts or UI state with its own lifecycle. When reopening an editor or changing
the identity that defines a draft, reset it explicitly in an effect or handler,
as the review page does.

Effects that allocate resources return synchronous cleanup for timers,
animation frames, event listeners, requests, and observers. Clear timers
started by handlers on component teardown. Async mount work must check that
the component is still active before creating resources after an await.

## Authentication transport

`api/client.ts` owns request handling and automatic one-time retry after a
401. The token refresh service does not import the API client: the client
registers a refresh transport, while the service owns refresh scheduling,
visibility handling, and lifecycle integration with `authStore`. Keep this
dependency direction so refresh scheduling does not create an API-client
import cycle.

## Styling and design tokens

`frontend/src/app.css` is the Tailwind 4 theme and reusable utility source.
Prefer its semantic color, typography, spacing, touch-target, radius, and
shadow tokens to raw values. Component style blocks that use Tailwind
directives include a relative `@reference` to `app.css`; ordinary CSS can
refer to theme variables such as `var(--color-primary-500)`.

Define literal colors only in the central `@theme` color tokens. Derive alpha
colors and glows with `color-mix(in srgb, var(--color-…) …%, transparent)` so
palette changes propagate. `npm run lint:css` checks stylesheet and component
style declarations; inline runtime values and canvas colors have separate checks.

Use `@utility` for reusable helpers that need Tailwind variants. Keep component
recipes in `@layer components` and component-specific selectors scoped locally.
Cards share `card-surface`; `.card` adds compact section spacing and radius,
while `Card.svelte` explicitly selects its larger radius and padding variant.

Use `duration-fast` for the shared 150ms interaction timing. Other durations may
remain explicit when an animation or transition has distinct timing. Use semantic
typography for body copy and headings; standard scale sizes are permitted for
deliberate display elements such as numeric statistics and the brand wordmark.
Dynamic dimensions, progress, and per-item animation timing belong in inline
styles; static reusable styling belongs in a class.

Custom utilities such as `input`, `card`, `min-h-touch`, and `duration-fast`
are registered with `@utility`. Animation delay utilities such as
`animation-delay-100` set animation timing only; they do not set transition
delay. Radius utilities follow the theme values: for example `rounded-xs` is
2px, `rounded-sm` is 4px, and `rounded-pill` is 14px (the `--radius-pill`
token is 0.875rem).

Canvas drawing colors live in `frontend/src/lib/utils/canvas-colors.ts` and
mirror the CSS values used by canvas operations. The unit test
`canvas-colors.test.js` checks that the palette stays in sync with `app.css`.

## Checks

`npm run lint` includes a local ESLint rule that flags discouraged utility
classes in Svelte markup and class-building expressions. Its rule behavior is
covered by `npm run test:unit`. The browser `styling-contracts.spec.ts` checks
compiled animation timing. Review flows check for horizontal overflow. See
[tests/README.md](../tests/README.md) for commands and canonical Linux Chromium
visual snapshot guidance.
