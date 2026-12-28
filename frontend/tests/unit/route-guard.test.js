import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModule } from './load-module.js';

async function guards(status, authenticated = true) {
	const calls = [];
	const state = { status, locationId: 'loc-1', activeReviewDraft: { name: 'Keep edits' } };
	const module = await loadModule('utils/routeGuard.ts', {
		STATUS_TO_ROUTE: (await loadModule('navigation/config.ts', {})).STATUS_TO_ROUTE,
		goto: (...args) => calls.push(args),
		authStore: { isAuthenticated: authenticated, phase: 'signed_out' },
		scanWorkflow: { state },
		resolve: (path) => `/companion${path}`,
	});
	return { ...module, calls, state };
}

test('Capture permits an existing review checkpoint without changing its state or redirecting', async () => {
	const h = await guards('reviewing');
	const before = structuredClone(h.state);
	assert.equal(h.routeGuards.capture(), true);
	assert.deepEqual(h.state, before);
	assert.deepEqual(h.calls, []);
});

test('corrective route and authentication redirects replace the invalid history entry', async () => {
	for (const [status, guard] of [
		['reviewing', 'location'],
		['capturing', 'review'],
		['reviewing', 'summary'],
	]) {
		const h = await guards(status);
		assert.equal(h.routeGuards[guard](), false);
		assert.equal(h.calls.length, 1);
		assert.equal(
			h.calls[0][0],
			status === 'reviewing' ? '/companion/review' : '/companion/capture'
		);
		assert.deepEqual(h.calls[0][1], { replaceState: true });
	}
	const h = await guards('reviewing', false);
	assert.equal(h.applyRouteGuard({}), false);
	assert.deepEqual(h.calls, [['/companion/', { replaceState: true }]]);
});

test('history cannot reopen capture after review', async () => {
	for (const status of ['confirming', 'submitting', 'complete']) {
		const h = await guards(status);
		assert.equal(h.routeGuards.capture(), false);
		assert.equal(
			h.calls[0][0],
			status === 'complete' ? '/companion/success' : '/companion/summary'
		);
	}
});
