import { readFile } from 'node:fs/promises';
import { test, expect } from './fixtures/test';
import type { Page } from '@playwright/test';
import { json } from './fixtures/api';
import { createdItem, detectedItems } from './fixtures/data';
import {
	selectLocation,
	uploadPhoto,
	analyzePhotos,
	confirmItems,
	submitItems,
} from './helpers/scan';
import { fileURLToPath } from 'node:url';

const photos = [1, 2].map((n) =>
	fileURLToPath(
		new URL('../../../tests/assets/single_item_multi_image_' + n + '.jpg', import.meta.url)
	)
);

async function choose(page: Page, name: string) {
	const pending = page.waitForEvent('filechooser');
	await page.getByRole('button', { name, exact: true }).click();
	await (await pending).setFiles(photos);
	await expect(page.getByRole('button', { name: 'Analyze with AI' })).toBeEnabled();
}

test('two angles go to one detection and one item with two attachments', async ({ page, api }) => {
	const bodies: string[] = [];
	let items = 0;
	let attachments = 0;
	api.on('POST', '/api/tools/vision/detect', (req) => {
		bodies.push(req.postDataBuffer()!.toString('latin1'));
		return json(detectedItems(['Lamp']));
	});
	api.on('POST', '/api/items', () => {
		items++;
		return json(createdItem('lamp-1', 'Lamp'));
	});
	api.on('POST', '/api/items/lamp-1/attachments', () => {
		attachments++;
		return json({});
	});
	await selectLocation(page);
	await choose(page, 'Upload');
	await expect(page.getByText('2 photos', { exact: true })).toBeVisible();
	await analyzePhotos(page);
	expect(bodies).toHaveLength(1);
	expect(bodies[0]).toContain('name="single_item"\r\n\r\ntrue');
	expect(bodies[0]).toContain('name="image"; filename="single_item_multi_image_1.jpg"');
	expect(bodies[0]).toContain('name="additional_images"; filename="single_item_multi_image_2.jpg"');
	await confirmItems(page, 1);
	await submitItems(page);
	await expect(page).toHaveURL(/\/success$/);
	expect([items, attachments]).toEqual([1, 2]);
});

test('each selection is independent on narrow screens', async ({ page }) => {
	await page.setViewportSize({ width: 360, height: 800 });
	await selectLocation(page);
	await choose(page, 'Upload');
	await expect(page.getByText('2 photos', { exact: true })).toHaveCount(1);
	await page.getByRole('button', { name: 'Add Item' }).click();
	await expect(page.getByRole('button', { name: 'Add Item' })).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Upload', exact: true })).toHaveCount(1);
	await choose(page, 'Upload');
	await expect(page.getByText('2 photos', { exact: true })).toHaveCount(2);
	expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test('One item skips a bad first file and groups the remaining photos', async ({ page }) => {
	await selectLocation(page);
	const pending = page.waitForEvent('filechooser');
	await page.getByRole('button', { name: 'Upload', exact: true }).click();
	const valid = await Promise.all(
		photos.map(async (path, i) => ({
			name: i + '.jpg',
			mimeType: 'image/jpeg',
			buffer: await readFile(path),
		}))
	);
	await (
		await pending
	).setFiles([{ name: 'bad.jpg', mimeType: 'image/jpeg', buffer: Buffer.from('bad') }, ...valid]);
	await expect(page.getByText('2 photos', { exact: true })).toBeVisible();
	await expect(page.getByAltText('Captured 2', { exact: true })).toHaveCount(0);
});

test(
	'separate mode retries just the failed view and keeps the description',
	{ tag: '@cross-browser' },
	async ({ page, api }) => {
		const names: string[] = [];
		const bodies: string[] = [];
		api.on('POST', '/api/tools/vision/detect', (r) => {
			const body = r.postDataBuffer()!.toString('latin1');
			bodies.push(body);
			const name = body.match(/name="image"; filename="([^"]+)"/)?.[1] ?? '';
			names.push(name);
			if (name.endsWith('2.jpg') && names.filter((n) => n === name).length === 1)
				return json({ detail: 'failed' }, 400);
			return json(detectedItems([name]));
		});
		await selectLocation(page);
		await choose(page, 'Upload');
		await page.getByRole('button', { name: 'Expand options' }).click();
		await page.getByText('Separate into multiple items', { exact: true }).click();
		await page.getByPlaceholder(/Optional: describe/).fill('garage tools');
		await page.getByRole('button', { name: 'Analyze with AI' }).click();
		await expect(page.getByRole('button', { name: 'Analyze with AI' })).toBeDisabled();
		await page.getByRole('button', { name: 'Retry Failed Images' }).click();
		await expect(page).toHaveURL(/\/review$/);
		expect(names.filter((n) => n.endsWith('1.jpg'))).toHaveLength(1);
		expect(names.filter((n) => n.endsWith('2.jpg'))).toHaveLength(2);
		for (const body of bodies) {
			expect(body).not.toContain('additional_images');
			expect(body).toContain('garage tools');
			expect(body).toContain('name="single_item"\r\n\r\nfalse');
		}
	}
);

test('correcting a grouped result sends its retained views and preserves a split', async ({
	page,
	api,
}) => {
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Set'])));
	let body = '';
	api.on('POST', '/api/tools/vision/correct', (r) => {
		body = r.postDataBuffer()!.toString('latin1');
		const result = detectedItems(['Brush', 'Stand']);
		result.items[0].custom_fields = { Warranty: 'Two years' };
		result.items[1].custom_fields = null;
		return json(result);
	});
	const submitted = new Map<string, unknown>();
	api.on('POST', '/api/items', (request) => {
		const [item] = request.postDataJSON().items;
		submitted.set(item.name, item.custom_fields);
		return json(createdItem(item.name));
	});
	api.on('POST', /^\/api\/items\/[^/]+\/attachments$/, () => {
		return json({});
	});
	await selectLocation(page);
	await choose(page, 'Upload');
	await analyzePhotos(page);
	await page.getByRole('button', { name: 'AI Correction', exact: true }).click();
	await page.getByPlaceholder(/The brand is Sony/).fill('Split the set');
	await page.getByRole('button', { name: 'Correct with AI', exact: true }).click();
	await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Brush');
	expect(body).toContain('name="additional_images"; filename="single_item_multi_image_2.jpg"');
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Stand');
	await confirmItems(page, 1);
	await submitItems(page);
	await expect(page).toHaveURL(/\/success$/);
	expect(submitted.get('Brush')).toEqual({ Warranty: 'Two years' });
	expect(submitted.get('Stand')).toBeNull();
});

test('independent source after removing the middle failure and reloading', async ({
	page,
	api,
}) => {
	api.allowPageError(/navigation aborted/);
	const buffer = await readFile(
		new URL('../../../tests/assets/single_item_multi_image_1.jpg', import.meta.url)
	);
	api.on('POST', '/api/tools/vision/detect', (r) => {
		const name = r
			.postDataBuffer()!
			.toString('latin1')
			.match(/filename="([abc]).jpg"/)?.[1];
		return name === 'b' ? json({ detail: 'bad' }, 400) : json(detectedItems([name!]));
	});
	let corrected = '';
	api.on('POST', '/api/tools/vision/correct', (r) => {
		corrected = r.postDataBuffer()!.toString('latin1');
		return json(detectedItems(['Corrected']));
	});
	await selectLocation(page);
	await page
		.locator('input[type=file]')
		.first()
		.setInputFiles(
			await Promise.all(
				['a', 'b', 'c'].map(async (name) => ({
					name: name + '.jpg',
					mimeType: 'image/jpeg',
					buffer: name === 'c' ? await readFile(photos[1]) : buffer,
				}))
			)
		);
	await expect(page.getByText('3 photos', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Expand options' }).click();
	await page.getByText('Separate into multiple items', { exact: true }).click();
	await page.getByRole('button', { name: 'Analyze with AI' }).click();
	await page.getByRole('button', { name: 'Remove Failed', exact: true }).click();
	await page.getByRole('button', { name: 'Confirm', exact: true }).click();
	const item = page.getByLabel('Name', { exact: true });
	const expected = 'c';
	await expect(item).toHaveValue(expected);
	await item.fill('Edited');
	await expect(page.getByRole('status').filter({ hasText: /^Draft saved$/ })).toBeVisible();
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(item).toHaveValue('Edited');
	await page.getByRole('button', { name: 'AI Correction', exact: true }).click();
	await page.getByPlaceholder(/The brand is Sony/).fill('check');
	await page.getByRole('button', { name: 'Correct with AI', exact: true }).click();
	await expect(item).toHaveValue('Corrected');
	expect(corrected).toContain('filename="' + expected + '.jpg"');
	expect(corrected).not.toContain('additional_images');
});

test('Back to Capture regroups independent views before editing and reanalysis', async ({
	page,
	api,
}) => {
	api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Desk'])));
	await selectLocation(page);
	await choose(page, 'Upload');
	await page.getByRole('button', { name: 'Expand options' }).click();
	await page.getByLabel('Asset ID', { exact: true }).fill('032-001');
	await page.getByText('Separate into multiple items', { exact: true }).click();
	await analyzePhotos(page);
	await expect(page.getByLabel('Asset ID', { exact: true })).toHaveValue('');
	await page.getByRole('link', { name: 'Back to Capture' }).click();
	await expect(page.getByText('2 photos', { exact: true })).toBeVisible();
	await expect(page.getByAltText('Captured 2', { exact: true })).toHaveCount(0);
	await page.reload();
	await page.getByRole('button', { name: 'Resume Session' }).click();
	await expect(page.getByText('2 photos', { exact: true })).toBeVisible();
	await page.getByRole('button', { name: 'Expand options' }).click();
	await page.getByText('Separate into multiple items', { exact: true }).click();
	await expect(page.getByLabel('Asset ID', { exact: true })).toHaveValue('032-001');
	await analyzePhotos(page);
	await expect(page.getByLabel('Asset ID', { exact: true })).toHaveValue('032-001');
});

test(
	'thumbnail selection survives recovery through correction and final attachments',
	{ tag: '@cross-browser' },
	async ({ page, api }) => {
		api.allowPageError(/navigation aborted/);
		api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Desk'])));
		let correction = '';
		const attachments: string[] = [];
		api.on('POST', '/api/tools/vision/correct', (r) => {
			correction = r.postDataBuffer()!.toString('latin1');
			return json(detectedItems(['Lamp']));
		});
		api.on('POST', '/api/items', () => json(createdItem('lamp', 'Lamp')));
		api.on('POST', '/api/items/lamp/attachments', (r) => {
			attachments.push(
				r
					.postDataBuffer()!
					.toString('latin1')
					.match(/filename="([^"]+)"/)?.[1] ?? ''
			);
			return json({});
		});
		await selectLocation(page);
		await choose(page, 'Upload');
		await analyzePhotos(page);
		await page.getByRole('button', { name: 'Edit thumbnail image' }).click();
		await page
			.getByRole('dialog')
			.getByRole('button', { name: /Image 2/ })
			.click();
		await page.getByRole('button', { name: 'Save Thumbnail' }).click();
		await expect(page.getByRole('status').filter({ hasText: /^Draft saved$/ })).toBeVisible();
		await page.reload();
		await page.getByRole('button', { name: 'Resume Session' }).click();
		await page.getByRole('button', { name: 'AI Correction', exact: true }).click();
		await page.getByPlaceholder(/The brand is Sony/).fill('Update name');
		await page.getByRole('button', { name: 'Correct with AI' }).click();
		await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Lamp');
		expect(correction).toContain('name="image"; filename="single_item_multi_image_2.jpg"');
		expect(correction).toContain(
			'name="additional_images"; filename="single_item_multi_image_1.jpg"'
		);
		await confirmItems(page, 1);
		await submitItems(page);
		await expect(page).toHaveURL(/\/success$/);
		expect(attachments).toEqual(['thumbnail_Lamp.jpg', 'single_item_multi_image_1.jpg']);
	}
);

test(
	'review converts a HEIC view before sending both photos for correction',
	{ tag: '@cross-browser' },
	async ({ page, api }) => {
		api.on('POST', '/api/tools/vision/detect', () => json(detectedItems(['Lamp'])));
		let body = '';
		api.on('POST', '/api/tools/vision/correct', (request) => {
			body = request.postDataBuffer()!.toString('latin1');
			return json(detectedItems(['Desk lamp']));
		});
		await selectLocation(page);
		await uploadPhoto(page);
		await analyzePhotos(page);
		await page.getByRole('button', { name: /Attached Photos/ }).click();
		const picker = page.waitForEvent('filechooser');
		await page.getByRole('button', { name: 'Upload', exact: true }).click();
		await (
			await picker
		).setFiles(fileURLToPath(new URL('../../../tests/assets/review-view.heic', import.meta.url)));
		await expect(page.getByText('2 photos', { exact: true })).toBeVisible({ timeout: 10000 });
		await page.getByRole('button', { name: 'AI Correction', exact: true }).click();
		await page.getByPlaceholder(/The brand is Sony/).fill('Refine the name');
		await page.getByRole('button', { name: 'Correct with AI', exact: true }).click();
		await expect(page.getByLabel('Name', { exact: true })).toHaveValue('Desk lamp');
		expect(body).toContain('name="image"; filename="multi_item_single_image.jpg"');
		expect(body).toContain('name="additional_images"; filename="review-view.jpg"');
		expect(body).not.toContain('review-view.heic');
	}
);
