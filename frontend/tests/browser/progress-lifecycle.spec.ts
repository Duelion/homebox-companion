import type { Page } from '@playwright/test';
import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';
import { detectedItems } from './fixtures/data';
import { selectLocation, uploadPhoto } from './helpers/scan';

async function installProgressClock(page: Page) {
	await page.clock.install({ time: new Date('2026-01-01T12:00:00Z') });
	await page.clock.pauseAt(new Date('2026-01-01T12:00:10Z'));
	await page.addInitScript(() => {
		// Keep native view-transition scheduling out of these controlled timer tests.
		Object.defineProperty(document, 'startViewTransition', {
			configurable: true,
			value: undefined,
		});
	});
}

async function beginAnalysis(page: Page) {
	await selectLocation(page);
	await uploadPhoto(page);
	const detection = page.waitForResponse(
		(response) => new URL(response.url()).pathname === '/api/tools/vision/detect' && response.ok()
	);
	await page.getByRole('button', { name: /Analyze with AI/ }).click();
	await detection;
}

for (const suffix of ['', ' @mobile']) {
	test(`progress completion navigates to review exactly once${suffix}`, async ({ page, api }) => {
		await installProgressClock(page);
		api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Desk lamp'])));

		await beginAnalysis(page);
		await expect(page.getByText('Analysis complete!')).toBeVisible();
		const captureHistoryLength = await page.evaluate(() => history.length);
		await page.clock.runFor(1_500);
		await expect(page).toHaveURL(/\/review$/);
		await page.clock.runFor(2_000);
		// WebKit can emit two frame events for a single same-document navigation.
		await expect(page).toHaveURL(/\/review$/);
		expect(await page.evaluate(() => history.length)).toBe(captureHistoryLength + 1);
		await page.goBack();
		await expect(page).toHaveURL(/\/capture$/);
	});

	test(`leaving capture during completion delay keeps Settings active${suffix}`, async ({
		page,
		api,
	}) => {
		await installProgressClock(page);
		api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Desk lamp'])));

		await beginAnalysis(page);
		await expect(page.getByText('Analysis complete!')).toBeVisible();
		// Enter the success animation and start its completion hold before navigating away.
		await page.clock.runFor(100);
		// Use client-side navigation: a full document load would discard leaked timers too.
		await page.locator('nav a[href="/settings"]:visible').click();
		// Let SvelteKit's click-navigation frame run, before the completion hold expires.
		await page.clock.runFor(50);
		await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible();
		await page.clock.runFor(1_000);
		await expect(page).toHaveURL(/\/settings$/);
	});
}

test('AI analysis reaches Review when crypto.randomUUID is unavailable on HTTP LAN', async ({
	page,
	api,
}) => {
	// Secure localhost hides the real LAN-HTTP browser restriction. Simulate the
	// missing secure-context-only API before the frontend modules initialise.
	await page.addInitScript(() => {
		Object.defineProperty(Crypto.prototype, 'randomUUID', {
			configurable: true,
			value: undefined,
		});
	});
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Storage box'])));
	await selectLocation(page);
	await uploadPhoto(page);
	await page.getByRole('button', { name: /Analyze with AI/ }).click();
	await expect(page).toHaveURL(/\/review$/);
	await expect(page.getByLabel('Name')).toHaveValue('Storage box');
});

test('full image progress waits for tag processing before completion is ready', async ({
	page,
	api,
}) => {
	await installProgressClock(page);
	const tagGate = api.gate();
	api.on('GET', '/api/tags', async () => {
		await tagGate.promise;
		return json([]);
	});
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Desk lamp'])));

	await beginAnalysis(page);
	await expect(page.getByText('1 / 1', { exact: true })).toBeVisible();
	await page.clock.runFor(1_500);
	await expect(page).toHaveURL(/\/capture$/);
	await expect(page.getByText('Analysis complete!')).toHaveCount(0);

	tagGate.release();
	await expect(page.getByText('Analysis complete!')).toBeVisible();
	await page.clock.runFor(1_500);
	await expect(page).toHaveURL(/\/review$/);
});
