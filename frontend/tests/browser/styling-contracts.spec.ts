import { test, expect } from './fixtures/test';
test('compiled animation delay leaves transitions untouched', async ({ page }) => {
	await page.goto('/location');
	const timing = await page.evaluate(() => {
		const probe = document.createElement('div');
		probe.className = 'animation-delay-100';
		document.body.append(probe);
		const { animationDelay, transitionDelay } = getComputedStyle(probe);
		probe.remove();
		return { animationDelay, transitionDelay };
	});
	expect(timing).toEqual({ animationDelay: '0.1s', transitionDelay: '0s' });
});
