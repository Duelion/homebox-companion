import { readFileSync } from 'node:fs';
import { test, expect } from './fixtures/test';
import { json } from './fixtures/api';
import { detectedItems, config } from './fixtures/data';
import { selectLocation, analyzePhotos } from './helpers/scan';
import type { Page } from '@playwright/test';

const samplePhoto = readFileSync(
	new URL('../../../tests/assets/multi_item_single_image.jpg', import.meta.url)
);
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true });

async function uploadViews(page: Page, names: string[], index = 0) {
	const pending = page.waitForEvent('filechooser');
	await button(page, 'Upload').nth(index).click();
	const chooser = await pending;
	await chooser.setFiles(
		names.map((name) => ({ name: name + '.jpg', mimeType: 'image/jpeg', buffer: samplePhoto }))
	);
	await expect(button(page, 'Analyze with AI')).toBeEnabled();
}

for (const suffix of ['', ' @mobile']) {
	test(
		'only entered details appear alongside up to three photo previews' + suffix,
		async ({ page }) => {
			await page.setViewportSize({ width: 320, height: 680 });
			await selectLocation(page);
			const empty = page.getByRole('group', { name: 'New item' });
			const controlsFit = await empty.evaluate((el) => {
				const card = el.getBoundingClientRect();
				return [...el.querySelectorAll('button')].every((button) => {
					const rect = button.getBoundingClientRect();
					return (
						rect.left >= card.left &&
						rect.right <= card.right &&
						button.scrollWidth <= button.clientWidth
					);
				});
			});
			expect(controlsFit).toBe(true);
			await uploadViews(page, ['a', 'b', 'c', 'd', 'e']);
			const card = page.getByRole('group', { name: 'Photo group 1' });
			await expect(card.locator('img')).toHaveCount(3);
			await expect(card.getByText('+2', { exact: true })).toBeVisible();
			await expect(card.getByText('5 photos', { exact: true })).toBeVisible();
			await expect(
				card.getByText(/Item #|Total Size|Image Count|Separate items|\.jpg/)
			).toHaveCount(0);
			await expect(page.getByText('5 / 10 photos', { exact: true })).toBeVisible();
			await button(page, 'Expand options').click();
			const description = 'Small hinges in a bag with extra mounting screws';
			await page.getByPlaceholder(/Optional: describe/).fill(description);
			await page.getByLabel('Asset ID', { exact: true }).fill('032-001');
			await button(page, 'Collapse options').click();
			await expect(card.getByText(description, { exact: true })).toBeVisible();
			await expect(card.getByText('ID 032-001', { exact: true })).toBeVisible();
			await button(page, 'Expand options').click();
			await page.getByText('Separate into multiple items', { exact: true }).click();
			await button(page, 'Collapse options').click();
			await expect(card.getByText('ID 032-001', { exact: true })).toHaveCount(0);
			await expect(card.getByText('Separate items', { exact: true })).toBeVisible();
			expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
				320
			);
		}
	);

	test(
		'Add Item becomes a single empty card and analysis skips it' + suffix,
		async ({ page, api }) => {
			let calls = 0;
			api.on('POST', '/api/tools/vision/detect', () => {
				calls++;
				return json(detectedItems(['Desk']));
			});
			await selectLocation(page);
			await expect(button(page, 'Expand options')).toHaveCount(0);
			await expect(button(page, 'Add Item')).toHaveCount(0);
			await expect(button(page, 'Camera')).toBeVisible();
			await expect(button(page, 'Upload')).toBeVisible();
			await expect(button(page, 'Analyze with AI')).toHaveCount(0);
			await button(page, 'Delete empty item').click();
			await expect(button(page, 'Upload')).toHaveCount(0);
			await expect(button(page, 'Analyze with AI')).toHaveCount(0);
			await button(page, 'Add Item').click();
			await expect(button(page, 'Add Item')).toHaveCount(0);
			await expect(button(page, 'Upload')).toHaveCount(1);
			await uploadViews(page, ['desk']);
			await expect(button(page, 'Delete empty item')).toHaveCount(0);
			await button(page, 'Add Item').click();
			await analyzePhotos(page);
			expect(calls).toBe(1);
		}
	);
	test(
		'remove first photo, retain description, delete additional and analyze promoted photo' + suffix,
		async ({ page, api }) => {
			let body = '';
			api.on('POST', '/api/tools/vision/detect', (r) => {
				body = r.postDataBuffer()!.toString('latin1');
				return json(detectedItems(['Desk']));
			});
			await selectLocation(page);
			await uploadViews(page, ['one', 'two', 'three']);
			await button(page, 'Expand options').click();
			await page.getByPlaceholder(/Optional: describe/).fill('desk123');
			await button(page, 'Remove first photo').click();
			await expect(page.getByText('2 photos', { exact: true })).toBeVisible();
			await button(page, 'Remove additional image').click();
			await expect(page.getByText('1 photo', { exact: true })).toBeVisible();
			await analyzePhotos(page);
			expect(body).toContain('name="image"; filename="two.jpg"');
			expect(body).toContain('desk123');
			expect(body).not.toContain('additional_images');
		}
	);
	test(
		'deleting the newest card keeps the remaining upload target separate from a blank card' +
			suffix,
		async ({ page, api }) => {
			const bodies: string[] = [];
			api.on('POST', '/api/tools/vision/detect', (r) => {
				bodies.push(r.postDataBuffer()!.toString('latin1'));
				return json(detectedItems(['Desk']));
			});
			await selectLocation(page);
			await uploadViews(page, ['kept']);
			await button(page, 'Add Item').click();
			await uploadViews(page, ['removed']);
			await button(page, 'Expand options').last().click();
			await page.getByPlaceholder(/Optional: describe/).fill('original card');
			await button(page, 'Remove capture card').first().click();
			await button(page, 'Add Item').click();
			await expect(button(page, 'Upload')).toHaveCount(2);
			await uploadViews(page, ['extra'], 1);
			await expect(page.getByText('2 photos', { exact: true })).toBeVisible();
			await uploadViews(page, ['new']);
			await analyzePhotos(page);
			expect(bodies).toHaveLength(2);
			const kept = bodies.find((b) => b.includes('name="image"; filename="kept.jpg"'));
			expect(kept).toContain('original card');
			expect(kept).toContain('name="additional_images"; filename="extra.jpg"');
			const fresh = bodies.find((b) => b.includes('name="image"; filename="new.jpg"'));
			expect(fresh).toBeDefined();
			expect(fresh).not.toContain('original card');
			expect(fresh).not.toContain('additional_images');
		}
	);
	test('remove only photo and refill at capacity' + suffix, async ({ page, api }) => {
		api.on('GET', '/api/config', () => json({ ...config(), capture_max_images: 1 }));
		await selectLocation(page);
		await uploadViews(page, ['only']);
		await expect(button(page, 'Add Item')).toHaveCount(0);
		await button(page, 'Expand options').click();
		await button(page, 'Remove first photo').click();
		await expect(button(page, 'Analyze with AI')).toHaveCount(0);
		await expect(button(page, 'Upload')).toHaveCount(1);
		await uploadViews(page, ['only']);
		await expect(page.getByAltText('Captured 1')).toBeVisible();
	});
	test(
		'mixed independent and grouped cards including cancellation' + suffix,
		async ({ page, api }) => {
			const gate = api.gate();
			let held = true;
			const bodies: string[] = [];
			api.on('POST', '/api/tools/vision/detect', async (r) => {
				bodies.push(r.postDataBuffer()!.toString('latin1'));
				if (held) await gate.promise;
				return json(detectedItems(['Desk']));
			});
			await selectLocation(page);
			await uploadViews(page, ['split1', 'split2']);
			await button(page, 'Expand options').click();
			await page.getByText('Separate into multiple items', { exact: true }).click();
			await page.getByPlaceholder(/Optional: describe/).fill('splitdescription');
			await button(page, 'Add Item').click();
			await uploadViews(page, ['group1', 'group2']);
			await expect(page.getByText('Separate items', { exact: true })).toHaveCount(1);
			await button(page, 'Analyze with AI').click();
			await expect.poll(() => bodies.length).toBeGreaterThan(0);
			await button(page, 'Cancel Analysis').click();
			await expect(button(page, 'Analyze with AI')).toBeEnabled();
			held = false;
			gate.release();
			await expect(page.getByText('2 photos', { exact: true })).toHaveCount(2);
			bodies.length = 0;
			await analyzePhotos(page);
			expect(bodies).toHaveLength(3);
			for (const name of ['split1', 'split2', 'group1']) {
				const b = bodies.find((b) => b.includes('name="image"; filename="' + name + '.jpg"'))!;
				expect(b).toBeDefined();
				expect(b.includes('splitdescription')).toBe(name !== 'group1');
				expect(b.includes('name="additional_images"; filename="group2.jpg"')).toBe(
					name === 'group1'
				);
			}
		}
	);
}

test('mobile capture groups two same-name camera shots with a library photo @mobile', async ({
	page,
	api,
}) => {
	let body = '';
	api.on('POST', '/api/tools/vision/detect', (r) => {
		body = r.postDataBuffer()!.toString('latin1');
		return json(detectedItems(['Desk']));
	});
	await selectLocation(page);
	for (const n of [1, 2]) {
		const pending = page.waitForEvent('filechooser');
		await button(page, 'Camera').click();
		const chooser = await pending;
		expect(await chooser.element().getAttribute('capture')).toBe('environment');
		await chooser.setFiles({
			name: 'image.jpg',
			mimeType: 'image/jpeg',
			buffer: readFileSync(
				new URL('../../../tests/assets/single_item_multi_image_' + n + '.jpg', import.meta.url)
			),
		});
		await expect(page.getByText(n === 1 ? '1 photo' : '2 photos', { exact: true })).toBeVisible();
		if (n === 1) await button(page, 'Expand options').click();
	}
	await uploadViews(page, ['library']);
	await expect(page.getByText('3 photos', { exact: true })).toBeVisible();
	await analyzePhotos(page);
	expect(body.match(/filename="image.jpg"/g)).toHaveLength(2);
	expect(body).toContain('filename="library.jpg"');
});
