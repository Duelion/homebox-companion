# Homebox and Companion tests

The default pytest command runs fast unit and integration tests and excludes tests
marked `live`:

```powershell
uv sync --locked
uv run --no-sync pytest
```

The development dependencies include HTTPX2, which Starlette automatically uses
as its `TestClient` backend. Install them with `uv sync --locked` before testing.

## Full-stack browser tests

Before a release or after a substantial integration change, run the
browser → Companion → disposable Homebox journey. It groups two photos, runs a correction, edits the
name and manufacturer, saves the item, and independently verifies the stored
fields, location, and two distinct downloadable images in Homebox. It also sends a chat message
through the real LiteLLM SDK, executes a location-listing tool against Homebox,
and displays the assistant's response. Vision completions are deterministic;
chat replaces only the provider HTTP endpoint with a local streaming fixture.
No provider credentials or paid calls are needed. The test uses API-key mode and
Chromium, with no screenshots to maintain.

A second test edits model settings in the browser. Local HTTP servers capture
Chat Completions and Responses requests, including the reasoning and verbosity
settings. They verify Cancel, Continue, clearing the key, refusing an untrusted
destination and falling back to a different model with its own dummy key
after a simulated outage.

With Docker running and Node available on `PATH`, from the repository root:

```powershell
uv sync --locked
cd frontend
npm ci
npm run build
npx playwright install chromium webkit
cd ..
uv run --no-sync pytest -m live tests/test_fullstack_smoke.py
```

Use Node 26.15.1 to match the frontend build environment. The runner reuses the
existing isolated Homebox fixtures, starts Companion in a temporary working
directory, and serves `frontend/build` through FastAPI. It cleans up its server,
Homebox container, and volume. Diagnostics are in `frontend/test-results/`,
including a server log and browser traces/screenshots on failure. Docker
unavailability skips locally and fails in CI, matching the other live tests.

Full CI runs the local-provider tests, including advanced profile validation
in Chromium and mobile WebKit against the real Companion API. Quick checks,
default pytest and the mocked browser suite skip these tests. Both vision passes must receive the same two
distinct views in order, and the corrected name must appear in the review form.
Focused tests exercise retries and failure recovery.

### Optional live AI browser tests

Use the same build and Docker setup with Homebox 0.27.1. Set
`TEST_OPENAI_API_KEY` in the shell using a secret manager. The following
PowerShell command opts into real OpenAI API charges for this run.

```powershell
$env:TEST_LIVE_CHAT = '1'
try {
    uv run --no-sync pytest -m live tests/test_fullstack_smoke.py -k live_ai_chat -rs
} finally {
    Remove-Item Env:TEST_LIVE_CHAT
}
```

This sends synthetic inventory and three messages to `gpt-5.6-luna` at
OpenAI. Tool calls can require several model requests per message. The first
conversation counts unpriced records and asks for their names. The second
checks a proposed physical move against Homebox before and after approval.
The OpenAI key stays in the Companion process. Playwright receives a disposable
Homebox credential for independent reads. Browser traces are off for this run
and the server log stays in pytest's temporary directory. Review failed runs
before retrying because model choices can vary and retries incur charges.

## Live Homebox tests

The shared Homebox business and authentication suites use disposable Docker
servers and isolated accounts. No operator-provided Homebox credentials or paid
LLM account is required:

```powershell
uv run pytest -m live `
  tests/test_homebox_client.py `
  tests/test_homebox_auth_live.py `
  tests/test_homebox_upstream_live.py `
  tests/test_companion_auth_live.py `
  tests/test_label_print_live.py `
  tests/test_mcp_reader.py `
  tests/test_mcp_tools.py `
  tests/test_item_relationships_live.py
```

The default is digest-pinned Homebox 0.27.1. CI runs this same allowlist against
both 0.27.1 and 0.26.2. To reproduce the compatibility job locally, set
`TEST_HOMEBOX_VERSION=0.26.2`; unsupported versions fail before Docker starts,
and each container's reported build version must match the selected version.
The isolated server disables Homebox's authentication rate limits so per-test
account registration is not throttled. As a fallback, the fixture retries only
HTTP 429 responses, honors `Retry-After`, and makes at most four attempts within
a three-minute retry budget. Demo-backed tests wait for the sample-data import
to finish before authenticating.

The Companion live tests use a sentinel LLM key and exercise the Homebox boundary
without making an LLM request. Docker must be available on `PATH` with its daemon
running. A local run skips when Docker is unavailable; CI treats that as a failure.
Failures after Docker starts, including bootstrap or API-key provisioning failures,
fail the run.

The Homebox fixtures provide one authentication matrix:

- `homebox_auth_mode` runs shared business tests as `credentials` and `api_key`,
  with readable pytest IDs.
- `homebox_auth` provisions the selected credential through a setup-only client.
  API-key setup creates a real two-hour Homebox key and revokes it during teardown;
  secrets are excluded from fixture representations.
- `homebox_client` creates a fresh async transport per test. Its request hook
  requires bearer authentication and rejects cookies, so a login cookie cannot mask
  the credential under test. Do not call `login()` on it.
- `cleanup_items` and `cleanup_locations` accept IDs with `.append(id)` and remove
  them before authentication teardown. A test that deliberately revokes its
  credential must clean up first or use independent control credentials.

Use `-k api_key` or `-k credentials` for a focused matrix run. Legacy login,
refresh, and logout tests use `homebox_api_url` and `homebox_credentials` directly.
API-key-only classes can override `homebox_auth_mode`; see `TestAPIKeyLifecycle` in
`test_homebox_auth_live.py`.

The browser suite uses mocked API responses and a local SvelteKit preview; it
does not call Homebox or an LLM. Use Node 26.15.1 to match frontend CI and the
Docker frontend builder. From `frontend/`, install dependencies, build
once, and run Playwright against that build:

```powershell
npm ci
npx playwright install --with-deps chromium webkit
npm run build
npm run test:browser:run
```

The focused Node unit suite, including the local design-token ESLint rule
contracts, runs without a browser or build:

```powershell
npm run test:unit
```

Unit tests check canvas palette synchronization and photo cache invalidation.
Playwright checks compiled animation timing and review overflow on desktop and
mobile. Visual snapshots use Linux Chromium. Update those baselines only on
that platform after reviewing the rendered change.

`frontend/playwright.config.ts` starts the preview server on
`127.0.0.1:4173` with a strict port and does not build. Its `browser-test` mode
disables Vite's backend proxy so late teardown requests cannot reach a real API.
`npm run test:browser`
is the convenience command that builds once and then runs the suite. The normal
project is bundled Chromium. Linux runs include `@visual` tests; the short
`@mobile` selection runs in mobile WebKit. `PLAYWRIGHT_SYSTEM_CHROME=1` opts into
an additional installed Chrome project for local debugging. CI installs both
browser engines, runs the build, then runs `test:browser:run`.

For the canonical screenshot platform on Windows or macOS, Docker can run the
same Linux/browser version used to create the baselines. From the repository
root in PowerShell, run this in one session (the named volume retains Linux
dependencies; source and build output remain in the checkout):

```powershell
$repo = (Get-Location).Path
docker run --rm --init --ipc=host `
  -v "${repo}:/work" `
  -v homebox-browser-node-modules:/work/frontend/node_modules `
  -w /work/frontend mcr.microsoft.com/playwright:v1.66.1-noble `
  bash -lc "npm ci && npm run build && npm run test:browser:run"
```

Run `npm run build` only once before `npm run test:browser:run`; the Playwright
web server serves that build. The container writes build output into the
checkout, so avoid a simultaneous host build. The named `node_modules` volume
keeps Linux dependencies separate from host dependencies. For subsequent runs
using the same volume, omit `npm ci` unless dependencies changed, and rebuild
only after frontend source changes.

The Playwright image supplies its own Node runtime. For a Node migration,
install the selected runtime into that environment and verify `node --version`
before running the checks; the canonical browser image alone does not validate
the application's selected Node version.

To debug a test, narrow by file/title and use the HTML report or retained trace:

```powershell
npx playwright test tests/browser/scan.spec.ts --grep "submits a corrected item"
npx playwright show-report
$trace = Get-ChildItem test-results -Recurse -Filter trace.zip | Select-Object -First 1
npx playwright show-trace $trace.FullName
```

Reports are written to `playwright-report/`; traces and failure screenshots go
under `test-results/`. The shared fixture releases request gates and reports
undeclared `/api/` calls, unexpected external requests, mock-handler errors, and
unhandled page errors at teardown. Allow a page error only inside the specific
test that deliberately exercises it (`api.allowPageError(...)`); investigate
unknown API calls by adding an explicit method/path handler or correcting the
request under test. Do not silence fixture diagnostics globally.

Shared setup lives in `tests/browser/fixtures/`. Extend `fixtures/api.ts` with
an explicit baseline only for stable startup behavior needed across workflows;
otherwise, add a test-specific `api.on(method, path, handler)` in the test or a
focused helper. Handlers are matched by HTTP method and path, with the latest
registration taking precedence, so an override stays local and explicit. Put
typed scenario builders in `fixtures/data.ts`; put reusable user actions in
`helpers/` while leaving the main action and outcome assertion readable in each
test. Add `@mobile` only to a small interaction case intended for the mobile
WebKit project. Add `@visual` only for an intentional Linux screenshot baseline.

The screenshot set has two visual tests and five PNG baselines. Update them only
on the canonical Linux Chromium project after reviewing the rendered change:

```powershell
npx playwright test presentation.spec.ts --project chromium --grep '@visual' --update-snapshots
git diff -- tests/browser
```

Do not update snapshots in a full-suite command or CI. Locally served font bytes
are pinned under `tests/browser/assets/fonts/`; their adjacent files preserve
the SIL Open Font License notices. Keep these files and source/version notes
together when refreshing typography so screenshots do not depend on network font
responses.

These browser tests establish UI behavior against declared mock responses. They
do not establish agreement with a running FastAPI/Homebox deployment or a real
LLM/provider, nor do mobile emulation and screenshot comparisons replace
real-device checks. Backend contract and live behavior remain covered by the
appropriate Python suites.

## GitHub Actions

| Trigger | Checks |
| --- | --- |
| Push to `dev` or any pull request | Python quality checks and default pytest, plus frontend type checks, lint, formatting and unit tests |
| Push to `main` or manual **Validate** run | Quick checks plus the frontend build, browser and visual tests, full-stack smoke test, both Homebox versions and production container storage |
| Release or prerelease | Reuse or wait for full validation of the exact release commit. Run it inline if absent. |
| Manual Docker build | Fresh full validation before building |

For changes to capture, storage, or Homebox integration, run **Actions → Validate →
Run workflow** on the working branch for early integration feedback. This workflow
does not publish images. The Docker workflow runs after GitHub publishes a release,
so check the `main` run or manually validate the intended commit before tagging.

Only a **Validate** run from a push to `main` or a manual dispatch qualifies.
The newest matching run takes precedence. The release job waits up to 45 minutes
for a queued or running check. Failure, cancellation, timeout or a lookup error
blocks Docker publishing. After validation succeeds, rerun the Docker workflow
from the release event. A manual Docker build publishes a different test tag.

The separate **Dependency audit** runs weekly, on dependency pull requests and
on manual dispatch. To see all findings locally, run `uv run pip-audit --local --skip-editable`
and `npm --prefix frontend audit --package-lock-only`. The [audit workflow](../.github/workflows/audit.yml)
documents any temporary exceptions and their expiry dates.

Python checks use the committed `uv.lock` and frontend checks use `npm ci`.
The Homebox matrix uses a sentinel key and the seven-file allowlist above.
Paid AI tests stay opt-in.

CI runs `ty check --error-on-warning` so both type errors and warnings fail the
job. Keep the type-check baseline free of diagnostics; validate dynamic inputs
at model boundaries and preserve each tool's parameter type in its interface.

## Keeping tests useful

Prefer observable outcomes over implementation details. Parametrize repeated
input/output cases with readable IDs. Combine assertions about one expensive
operation (for example, a delivered print's acknowledgment, path, and image)
rather than repeating its setup. Keep distinct failure and security scenarios
separate.

Rate-limiter tests cover our estimates and RPM/TPM wiring with deterministic
fakes; they do not benchmark the scheduler or retest the dependency's token
bucket. Client ownership tests check transport closure without starting Docker.
Preference tests own temporary files and clear cached defaults before and after
each case. Browser recovery tests share the IndexedDB reader.

For focused development, use `uv run pytest --lf`, `uv run pytest -k <name>`,
or `uv run pytest --durations=15`. Keep provider/AI tests and their explicit
live-test selection separate from this maintenance workflow.


### Production-image storage regression

This targeted live check uses the actual production Dockerfile, a fresh named
volume, an isolated official Homebox account and a sentinel provider key. It makes
no paid AI requests. Build once, then run (PowerShell: use `$env:TEST_COMPANION_IMAGE`
for the optional image override):

```bash
docker build -t homebox-companion:storage-test .
uv run pytest -m live tests/test_companion_container_live.py
```

`TEST_COMPANION_IMAGE` selects an already-built image (default:
`homebox-companion:storage-test`). The tests verify non-root execution, settings
read/save/restart and container replacement persistence (profiles, custom fields,
default tag, language and instructions), compatibility with existing config-directory
mounts, and failure before readiness on an unwritable mount,
without changing existing user volumes. Log checks cover viewing and downloading
unchanged historical files through both Homebox authentication modes, including
denial after credentials are invalidated. `TEST_HOMEBOX_VERSION` selects the supported
upstream version through the existing isolated-server fixture. CI builds the image
once in the production-container job and runs these tests against Homebox 0.27.1.


Settings unit coverage is in `test_unified_settings.py` and
`test_field_preferences.py`. It checks separate JSON preferences and YAML settings,
safe corruption failures, sparse defaults, reset, atomic-write failure retention,
effective prompt values, file-link preservation, and serialization of concurrent
updates. The locks protect one server process; deployments should continue using
a single worker.

## MCP file interoperability

Set HBC_TEST_CADDY to the absolute path of a trusted Caddy 2.10.2 executable.
Run the following test with each supported TEST_HOMEBOX_VERSION. It starts a
loopback-only proxy with the admin API off, a real Companion server in a test
thread and disposable Homebox. Companion File Host uploads and downloads a JPEG
and a PDF, verifies the bytes and replays both upload keys. This test skips if
HBC_TEST_CADDY is unset. It uses no external provider.

    uv run pytest -m live tests/test_mcp_reader.py
